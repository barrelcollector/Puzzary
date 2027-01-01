from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import uuid
import hashlib
import hmac
import math
import secrets
import smtplib
import ssl
import time
import threading
import tempfile
import unicodedata
from collections import deque
from copy import deepcopy
from email.message import EmailMessage
from functools import partial
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlencode, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from types import SimpleNamespace

import qrcode
from qrcode.image.pure import PyPNGImage
from qrcode.image.svg import SvgPathImage
from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader, TemplateNotFound
from itsdangerous import URLSafeTimedSerializer, BadSignature
from playwright.sync_api import Error as PlaywrightError
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from sqlalchemy import cast, delete, desc, func, or_, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB, insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, joinedload, load_only, selectinload, with_expression

from app import backup_admin
from app.content import THEMES
from app.transport import load_transport_config
from app.clues import properties_with_clues, stored_definition_clues
from app.activity_events import event_summary, record_progress_transition, record_puzzle_event
from app.database import SessionLocal, engine, get_db
from app import puzzle_revisions as revisions
from app.dictionary_imports import ImportedWord, fetch_dictionary_source, parse_imported_words
from app.dictionary_queries import (
    admin_bank_entry_page, dashboard_dictionary_review, dictionary_statement, tag_relationship_page, tag_usage_counts,
    unused_tag_count, word_bank_entry_counts,
)
from app.print_pdf import render_pdf, render_png
from app.models import (
    AppSetting,
    DELETED_USER_SOURCE,
    AppearanceTheme,
    DictionaryDefinition,
    DictionaryImportSource,
    DictionaryWord,
    PasswordRecoveryToken,
    Puzzle,
    PuzzleActivityEvent,
    PuzzleAttempt,
    PuzzleCategory,
    PuzzleCollection,
    PuzzleDictionary,
    PuzzleHint,
    PuzzleGuestActivity,
    PuzzleGuestLink,
    PuzzleGuestSession,
    PuzzleSeries,
    PuzzleSeriesEntry,
    PuzzleThumbnail,
    PuzzlePhoto,
    PuzzleProgress,
    PuzzleRevision,
    PublishedIssue,
    PuzzleTag,
    PuzzleFeedToken,
    PushSubscription,
    AccountGroup,
    OIDCAuthAttempt,
    OIDCAccessDecision,
    OIDCClaimMapping,
    OIDCIdentity,
    OIDCLifecycleEvent,
    OIDCManagedGroupGrant,
    OIDCManagedRoleGrant,
    OIDCProvider,
    PermissionRole,
    User,
    WordBank,
    WordBankWord,
)
from app.appearance import (
    BUILTIN_SLUGS,
    available as appearance_options,
    decode_package,
    default_slug as appearance_default_slug,
    package_style as appearance_package_style,
    template_context as appearance_template_context,
)
from app.puzzles import fallback_preview, get_puzzle_type, list_puzzle_types
from app.plugin_packages import (
    LOADED_PACKAGES,
    official_plugin_catalog,
    package_status,
    plugin_root,
    plugin_static_directories,
    plugin_template_directories,
    read_manifest,
)
from app.plugin_installer import (
    MAX_ARCHIVE_BYTES,
    install_plugin_archive,
    install_plugin_release,
    restore_plugin_rollback,
    test_github_access,
    uninstall_plugin_package,
)
from app.plugin_settings import (
    plugin_settings_for_package,
    plugin_settings_view,
    save_plugin_settings,
    validate_plugin_settings,
)
from app import demo_mode, puzzle_collections as collections, server_demo
from app.user_activity import account_activity, progress_states
from app.library_thumbnails import MAX_ARTWORK_BYTES, embedded_artwork, thumbnail, thumbnail_version
from app.permissions import (
    authorize_request, initialize_permissions, require as require_permission,
    can_view, can_discover, puzzle_is_unlisted, puzzle_is_published,
    puzzle_is_scheduled, puzzle_publication_state, require_owned, can_owned,
    audit, lock_permissions, protect_last_admin,
    register_route_permission, utc_datetime, PLAYER, DANGEROUS, ADMIN_CORE, effective_permissions,
)
from app.schemas import (
    DictionaryDefinitionPatch,
    DictionaryDefinitionWrite,
    DictionaryImportRequest,
    DictionaryImportSourceWrite,
    DictionaryWordPatch,
    DictionaryWordWrite,
    PuzzleTagPatch,
    PuzzleTagWrite,
    PuzzleAttemptCreate,
    PuzzleActivityCreate,
    PuzzleAttemptResponse,
    PuzzleGenerateRequest,
    PuzzleRevisionRestore,
    PuzzleProgressResponse,
    PuzzleProgressUpdate,
    OfflineProgressSync,
    PuzzlePlayAction,
    PuzzleImportRequest,
    PluginInstallRequest,
    OfficialPluginInstallRequest,
    PluginEnabledRequest,
    PluginGitHubAccessWrite,
    PluginSettingsWrite,
    PuzzleManualWrite,
    PuzzlePrintPreview,
    PrintManifestRequest,
    PuzzleSummary,
    AccountGroupWrite,
    OIDCClaimMappingWrite,
    OIDCClaimsPreviewWrite,
    OIDCLoginSettingsWrite,
    OIDCLifecycleEventWrite,
    OIDCProviderPatch,
    OIDCProviderWrite,
    PublicRegistrationCreate,
    PublicRegistrationResend,
    PasswordRecoveryConfirm,
    PasswordRecoveryRequest,
    UserCreate,
    WordBankEntryWrite,
    WordBankPatch,
    WordBankWrite,
)
from app.oidc import (
    OIDCError,
    claim_values,
    complete_authorization,
    decrypt_secret,
    encrypt_secret,
    new_authorization_request,
    normalize_issuer,
    normalize_scopes,
    provider_metadata,
    provider_summary,
    validate_backchannel_logout,
)
from app.puzzle_preview_diagrams import DIAGRAM_TYPES, diagram, extra_preview
from app.social_previews import PREVIEW_HEADERS, SocialPreview, puzzle_artwork, render_card
from app import native_auth
from app import core_updates
from app.version import __version__
from app.web_errors import (
    WebFormError, enhanced_form, form_redirect, handle_http_error,
    handle_validation_error, unexpected_error,
)


DEFAULT_APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8790").rstrip("/")
TRANSPORT_CONFIG = load_transport_config()
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))
PHOTO_UPLOAD_MAX_BYTES = 10 * 1024 * 1024
PHOTO_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
SESSION_SECRET = os.getenv("SESSION_SECRET", "change-me-local-session-secret")
PUZZARY_TIMEZONE = os.getenv("PUZZARY_TIMEZONE", "America/New_York")
BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Puzzary",
    description="An extensible puzzle and game library with a flexible API and plugin-based game system.",
    version=__version__,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    max_age=60 * 60 * 24 * 7,
    https_only=TRANSPORT_CONFIG.secure_cookies,
)
if TRANSPORT_CONFIG.https_redirect:
    app.add_middleware(HTTPSRedirectMiddleware)
app.add_exception_handler(StarletteHTTPException, handle_http_error)
app.add_exception_handler(RequestValidationError, handle_validation_error)


@app.middleware("http")
async def redact_legacy_password_setup_query(request: Request, call_next):
    path = request.scope.get("path", "")
    original_query = request.scope.get("query_string", b"")
    try:
        return form_redirect(request, await call_next(request))
    except Exception as error:
        return unexpected_error(request, error)
    finally:
        if path in {"/password/setup", "/password/recover/reset", "/register/verify"} and b"token=" in original_query:
            request.scope["query_string"] = b"token=REDACTED"


templates = Jinja2Templates(
    directory=str(BASE_DIR / "templates"),
    context_processors=[partial(appearance_template_context, default_base_url=DEFAULT_APP_BASE_URL)],
)
templates.env.loader = ChoiceLoader([
    FileSystemLoader(str(path)) for path in plugin_template_directories()
] + [templates.env.loader])
templates.env.globals['can_owned'] = can_owned
templates.env.globals['server_demo_enabled'] = server_demo.ENABLED
templates.env.globals['server_demo_csrf'] = demo_mode.csrf_token
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
for plugin_slug, static_dir in plugin_static_directories().items():
    app.mount(f"/plugins/{plugin_slug}/static", StaticFiles(directory=str(static_dir)), name=f"plugin-{plugin_slug}-static")

for endpoint_name in (
    "api_list_oidc_providers",
    "api_create_oidc_provider",
    "api_update_oidc_provider",
    "api_delete_oidc_provider",
    "api_update_oidc_settings",
    "api_test_oidc_provider",
    "api_create_oidc_mapping",
    "api_update_oidc_mapping",
    "api_delete_oidc_mapping",
    "api_preview_oidc_claims",
    "api_list_account_groups",
    "api_create_account_group",
    "api_update_account_group",
    "api_delete_account_group",
):
    register_route_permission(
        endpoint_name,
        "roles.manage" if endpoint_name.endswith("account_group") or endpoint_name.endswith("account_groups") else "settings.manage",
    )
from app.publishing import router as publishing_router
app.include_router(publishing_router)
from app.feeds import router as feeds_router
app.include_router(feeds_router)
from app import notifications as puzzle_notifications
app.include_router(puzzle_notifications.router)
from app.groups import router as groups_router
app.include_router(groups_router)
from app.permission_admin import router as permission_router
app.include_router(permission_router)
app.include_router(native_auth.router)
app.include_router(core_updates.router)
app.include_router(backup_admin.router)
from app import completion_rewards
app.include_router(completion_rewards.router)
from app import offline_downloads
app.include_router(offline_downloads.router)
app.include_router(demo_mode.router)
if server_demo.ENABLED:
    app.add_middleware(server_demo.VisitorBoundary)

    @app.get("/", include_in_schema=False)
    @app.get("/demo/tour", include_in_schema=False)
    def server_demo_tour(request: Request):
        return RedirectResponse("/login", status_code=303, headers=demo_mode.HEADERS)

    @app.post("/demo/sign-in", include_in_schema=False)
    def server_demo_sign_in(request: Request, role: str = Form(""), csrf: str = Form(""), db: Session = Depends(get_db)):
        return server_demo.sign_in(request, db, role, csrf)

    @app.post("/demo/groups", include_in_schema=False)
    def server_demo_create_group(request: Request, csrf: str = Form(""), puzzle_id: str = Form(""),
                                 db: Session = Depends(get_db)):
        from app.server_demo_groups import open_room

        return open_room(request, db, csrf, puzzle_id)

    @app.post("/groups/{group_id}", include_in_schema=False)
    def server_demo_join_group(group_id: str, request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
        from app.server_demo_groups import join_room

        if not server_demo.is_live_room(group_id):
            raise HTTPException(404, "Demo room not found.")
        return join_room(request, db, group_id, csrf)

    @app.get("/robots.txt", include_in_schema=False)
    def server_demo_robots():
        return Response("User-agent: *\nDisallow: /\n", media_type="text/plain")
templates.env.globals['reward_csrf'] = native_auth.csrf_token
from app.word_bank_admin import router as word_bank_router
app.include_router(word_bank_router)
for plugin in list_puzzle_types():
    if plugin.router is not None:
        app.include_router(plugin.router)

DICTIONARY_SYNC_CHECK_SECONDS = 15 * 60

PASSWORD_SCHEME = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 390000
RESET_TOKEN_TTL_HOURS = 24
PASSWORD_RECOVERY_MINUTES = 30
PASSWORD_RECOVERY_SENT = "If that email is eligible for password recovery, a reset link will arrive shortly."
PASSWORD_RECOVERY_INVALID = "This password reset link is invalid or expired. Request a new one."
PENDING_INVITE_SOURCE = "admin_invite"
OPEN_NAME_INVITE_SOURCE = "admin_invite_open"
PENDING_INVITE_SOURCES = (PENDING_INVITE_SOURCE, OPEN_NAME_INVITE_SOURCE)
LOGIN_RATE_LIMIT_WINDOW = 300
LOGIN_RATE_LIMIT_MAX = 8
LOGIN_ATTEMPTS: dict[str, list[float]] = {}
REGISTRATION_RATE_LIMIT_WINDOW = 15 * 60
REGISTRATION_RATE_LIMIT_MAX = 5
REGISTRATION_IP_RATE_LIMIT_MAX = 20
REGISTRATION_RESEND_WINDOW = 60 * 60
REGISTRATION_RESEND_MAX = 5
REGISTRATION_RESEND_MIN_SECONDS = 60
REGISTRATION_RETENTION_DAYS = 7
REGISTRATION_ATTEMPTS: dict[str, deque[float]] = {}
REGISTRATION_ATTEMPT_LOCK = threading.Lock()
PUZZLE_PASSWORD_ATTEMPT_LIMIT = 5
PUZZLE_PASSWORD_ATTEMPT_WINDOW = 60
PUZZLE_PASSWORD_ATTEMPTS: dict[tuple[str, str], deque[float]] = {}
PUZZLE_PASSWORD_ATTEMPT_LOCK = threading.Lock()


def tag_value(tags: list[PuzzleTag], tag_type: str) -> str:
    for tag in tags:
        if tag.tag_type == tag_type:
            return tag.name
    return ""


def tag_values(tags: list[PuzzleTag], tag_type: str) -> list[str]:
    return [tag.name for tag in tags if tag.tag_type == tag_type]


def tag_lines(tags: list[PuzzleTag], tag_type: str) -> str:
    return "\n".join(tag_values(tags, tag_type))


templates.env.globals["tag_value"] = tag_value
templates.env.globals["tag_values"] = tag_values
templates.env.globals["tag_lines"] = tag_lines
templates.env.globals["definition_clue_lines"] = lambda definition: "\n".join(stored_definition_clues(definition))


def app_timezone() -> ZoneInfo:
    try:
        return ZoneInfo(getattr(app.state, "timezone", PUZZARY_TIMEZONE))
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def local_datetime_value(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(app_timezone()).strftime("%Y-%m-%dT%H:%M")


def local_datetime_label(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(app_timezone()).strftime("%Y-%m-%d %I:%M %p %Z")


def default_auto_archive_at(publication_time: datetime | None = None) -> datetime:
    return (publication_time or utcnow()) + timedelta(hours=24)


def default_auto_archive_value() -> str:
    return local_datetime_value(default_auto_archive_at())


templates.env.globals["local_datetime_value"] = local_datetime_value
templates.env.globals["local_datetime_label"] = local_datetime_label
templates.env.globals["activity_datetime_label"] = lambda value: local_datetime_label(datetime.fromisoformat(value))
templates.env.globals["activity_event_summary"] = event_summary
templates.env.globals["default_auto_archive_value"] = default_auto_archive_value
templates.env.globals["puzzary_timezone"] = PUZZARY_TIMEZONE
templates.env.globals["puzzle_publication_state"] = puzzle_publication_state
templates.env.globals["puzzle_is_published"] = puzzle_is_published
templates.env.globals["puzzle_is_scheduled"] = puzzle_is_scheduled


def template_exists(template_name: str) -> bool:
    try:
        templates.env.get_template(template_name)
    except TemplateNotFound:
        return False
    return True


@app.on_event("startup")
async def startup() -> None:
    if server_demo.ENABLED:
        server_demo.start(app, engine, SessionLocal)
        return
    server_demo.check_storage(engine)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with SessionLocal() as db:
        ensure_admin_user(db)
        initialize_permissions(db)
        initialize_setup_state(db)
        apply_runtime_instance_settings(db)
        seed_word_banks(db)
        seed_word_definitions(db)
        apply_due_auto_archives(db)
        puzzle_notifications.ensure_vapid_keys(db)
        puzzle_notifications.apply_due_publication_notifications(db)
        run_due_dictionary_import_sources(db)
        effective_base_url = app_base_url(db)
        effective_https = effective_base_url.lower().startswith("https://")
        if effective_https and not TRANSPORT_CONFIG.secure_cookies:
            logging.getLogger("puzzary.transport").warning(
                "The effective public base URL is HTTPS but session cookies are not Secure. "
                "Set APP_BASE_URL to the HTTPS origin or PUZZARY_SECURE_COOKIES=true, then restart Puzzary."
            )
        if (TRANSPORT_CONFIG.native_tls or TRANSPORT_CONFIG.https_redirect) and not effective_https:
            logging.getLogger("puzzary.transport").warning(
                "TLS or HTTPS redirect is enabled while the saved public base URL is HTTP. "
                "Update Admin > Settings to prevent mixed-content links."
            )
        for warning in TRANSPORT_CONFIG.warnings:
            logging.getLogger("puzzary.transport").warning(warning)
    app.state.auto_archive_task = asyncio.create_task(auto_archive_loop())
    app.state.dictionary_sync_task = asyncio.create_task(dictionary_import_source_loop())
    app.state.notification_task = asyncio.create_task(puzzle_notifications.notification_loop())
    app.state.registration_cleanup_task = asyncio.create_task(registration_cleanup_loop())
    app.state.demo_cleanup_task = asyncio.create_task(demo_mode.cleanup_loop())
    app.state.core_update_task = asyncio.create_task(core_updates.check_loop())
    app.state.backup_task = asyncio.create_task(backup_admin.backup_loop())


@app.on_event("shutdown")
async def shutdown() -> None:
    backup_task = getattr(app.state, "backup_task", None)
    if backup_task is not None:
        backup_task.cancel()
    update_task = getattr(app.state, "core_update_task", None)
    if update_task is not None:
        update_task.cancel()
    task = getattr(app.state, "auto_archive_task", None)
    if task is not None:
        task.cancel()
    sync_task = getattr(app.state, "dictionary_sync_task", None)
    if sync_task is not None:
        sync_task.cancel()
    notification_task = getattr(app.state, "notification_task", None)
    if notification_task is not None:
        notification_task.cancel()
    registration_cleanup_task = getattr(app.state, "registration_cleanup_task", None)
    if registration_cleanup_task is not None:
        registration_cleanup_task.cancel()
    demo_cleanup_task = getattr(app.state, "demo_cleanup_task", None)
    if demo_cleanup_task is not None:
        demo_cleanup_task.cancel()


def normalize_base_url(value: str) -> str:
    text = value.strip().rstrip("/")
    if not text:
        return ""
    parsed = urlparse(text)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Base URL must be an HTTP or HTTPS origin without credentials, path, query, or fragment.")
    return text


def app_setting(db: Session, key: str, default: str = "") -> str:
    setting = db.get(AppSetting, key)
    if setting is None or not setting.value:
        return default
    return setting.value


def set_app_setting(db: Session, key: str, value: str) -> None:
    setting = db.get(AppSetting, key)
    if setting is None:
        setting = AppSetting(key=key, value=value)
        db.add(setting)
    else:
        setting.value = value


SETUP_STATUS_KEY = "setup_status"
SETUP_STEP_KEY = "setup_step"
SETUP_STEPS = ("welcome", "instance", "authentication", "registration", "modules", "review")


def initialize_setup_state(db: Session) -> None:
    """Classify an installation once; never infer fresh setup from a lost flag later."""
    if db.get(AppSetting, SETUP_STATUS_KEY) is not None:
        return
    users = list(db.scalars(select(User).where(User.registration_source.is_distinct_from(DELETED_USER_SOURCE)).order_by(User.id)))
    bootstrap = users[0] if len(users) == 1 else None
    fresh = bool(
        bootstrap
        and bootstrap.is_admin
        and bootstrap.registration_source == "bootstrap"
        and not bootstrap.password_hash
        and (db.scalar(select(func.count(Puzzle.id))) or 0) == 0
        and (db.scalar(select(func.count(OIDCProvider.id))) or 0) == 0
    )
    set_app_setting(db, SETUP_STATUS_KEY, "pending" if fresh else "complete")
    set_app_setting(db, SETUP_STEP_KEY, "welcome" if fresh else "complete")
    set_app_setting(db, "setup_classification", "fresh_install" if fresh else "existing_installation")
    if not fresh:
        set_app_setting(db, "setup_completed_at", datetime.now(timezone.utc).isoformat())
    db.commit()


def setup_pending(db: Session) -> bool:
    return app_setting(db, SETUP_STATUS_KEY) == "pending"


def setup_saved_step(db: Session) -> str:
    step = app_setting(db, SETUP_STEP_KEY, "welcome")
    return step if step in SETUP_STEPS else "welcome"


def advance_setup(db: Session, step: str) -> None:
    if setup_pending(db):
        set_app_setting(db, SETUP_STEP_KEY, step)


def apply_runtime_instance_settings(db: Session) -> None:
    timezone_name = app_setting(db, "instance_timezone", PUZZARY_TIMEZONE)
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone_name = PUZZARY_TIMEZONE
    app.state.timezone = timezone_name
    templates.env.globals["puzzary_timezone"] = timezone_name


def setup_csrf_token(request: Request) -> str:
    token = str(request.session.get("setup_csrf", ""))
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["setup_csrf"] = token
    return token


def require_setup_csrf(request: Request, token: str) -> None:
    expected = str(request.session.get("setup_csrf", ""))
    if not expected or not token or not hmac.compare_digest(expected, token):
        raise HTTPException(403, "Setup form expired. Reload the page and try again.")
    request.session["setup_csrf"] = secrets.token_urlsafe(32)


def setup_admin(request: Request, db: Session) -> User | RedirectResponse:
    user = current_user(request, db)
    if user is None:
        return RedirectResponse("/login?return_to=/setup", status_code=303)
    if not user.is_admin or not user.can("settings.manage"):
        raise HTTPException(403, "Server settings permission required")
    return user


def setup_return_url(revisit: bool, step: str, message: str = "") -> str:
    base = "/admin/setup" if revisit else "/setup"
    values = {"step": step}
    if message:
        values["message"] = message
    return f"{base}?{urlencode(values)}"


def setup_readiness(db: Session) -> list[dict]:
    public_url = app_base_url(db)
    parsed = urlparse(public_url)
    local_host = (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    modules = list_puzzle_types()
    upload_ready = UPLOAD_DIR.exists() and os.access(UPLOAD_DIR, os.W_OK)
    return [
        {"label": "Database", "ok": bool(db.scalar(select(func.count(User.id)))), "detail": "Connected and initial administrator present."},
        {"label": "Application storage", "ok": upload_ready, "detail": str(UPLOAD_DIR)},
        {"label": "Public URL", "ok": parsed.scheme == "https" or local_host, "detail": public_url},
        {"label": "Administrator password", "ok": not bootstrap_admin_pending(db), "detail": "One-time ownership proof completed." if not bootstrap_admin_pending(db) else "Complete the console-delivered setup link first."},
        {"label": "Puzzle modules", "ok": bool(modules), "detail": f"{len(modules)} module(s) currently loaded." if modules else "No puzzle module is loaded yet; install modules after setup."},
        {"label": "Email verification", "ok": not registration_verification_required(db) or registration_mail_ready(db), "detail": "Ready or not required." if not registration_verification_required(db) or registration_mail_ready(db) else "Verification is required but SMTP is incomplete."},
    ]


def boolean_setting(db: Session, key: str, default: bool = False) -> bool:
    value = app_setting(db, key, "true" if default else "false").strip().lower()
    return value in {"1", "true", "yes", "on"}


REGISTRATION_SETTING_KEYS = {
    "enabled": "public_registration_enabled",
    "verification_required": "public_registration_email_verification_required",
    "role": "public_registration_role_id",
    "expiry": "public_registration_verification_hours",
    "smtp_host": "registration_smtp_host",
    "smtp_port": "registration_smtp_port",
    "smtp_security": "registration_smtp_security",
    "smtp_username": "registration_smtp_username",
    "smtp_password": "registration_smtp_password_encrypted",
    "smtp_from": "registration_smtp_from",
}


def safe_registration_roles(db: Session) -> list[PermissionRole]:
    return [
        role
        for role in db.scalars(select(PermissionRole).order_by(PermissionRole.name, PermissionRole.id))
        if set(role.permissions or []) <= PLAYER
    ]


def registration_default_role(db: Session) -> PermissionRole:
    safe_roles = safe_registration_roles(db)
    selected = app_setting(db, REGISTRATION_SETTING_KEYS["role"])
    if selected.isdigit():
        role = next((item for item in safe_roles if item.id == int(selected)), None)
        if role is not None:
            return role
    player = next((item for item in safe_roles if item.name == "Player"), None)
    if player is None:
        initialize_permissions(db)
        safe_roles = safe_registration_roles(db)
        player = next((item for item in safe_roles if item.name == "Player"), None)
    if player is None:
        raise RuntimeError("The safe Player role is unavailable.")
    return player


def registration_verification_hours(db: Session) -> int:
    try:
        return max(1, min(168, int(app_setting(db, REGISTRATION_SETTING_KEYS["expiry"], "24"))))
    except ValueError:
        return 24


def registration_verification_required(db: Session) -> bool:
    return boolean_setting(db, REGISTRATION_SETTING_KEYS["verification_required"], False)


def registration_mail_settings(db: Session, include_password: bool = False) -> dict:
    password = ""
    encrypted = app_setting(db, REGISTRATION_SETTING_KEYS["smtp_password"])
    if include_password and encrypted:
        try:
            password = decrypt_secret(encrypted, SESSION_SECRET)
        except OIDCError as error:
            raise ValueError("The saved email password cannot be decrypted with this server key.") from error
    try:
        port = int(app_setting(db, REGISTRATION_SETTING_KEYS["smtp_port"], "587"))
    except ValueError:
        port = 587
    security = app_setting(db, REGISTRATION_SETTING_KEYS["smtp_security"], "starttls")
    if security not in {"starttls", "tls", "none"}:
        security = "starttls"
    return {
        "host": app_setting(db, REGISTRATION_SETTING_KEYS["smtp_host"]),
        "port": port,
        "security": security,
        "username": app_setting(db, REGISTRATION_SETTING_KEYS["smtp_username"]),
        "password": password,
        "password_configured": bool(encrypted),
        "from_address": app_setting(db, REGISTRATION_SETTING_KEYS["smtp_from"]),
    }


def registration_mail_ready(db: Session) -> bool:
    settings = registration_mail_settings(db)
    return bool(settings["host"] and settings["from_address"] and 1 <= settings["port"] <= 65535)


def registration_public_url_safe(db: Session) -> bool:
    parsed = urlparse(app_base_url(db))
    hostname = (parsed.hostname or "").lower()
    return parsed.scheme == "https" or hostname in {"localhost", "127.0.0.1", "::1"}


def public_registration_enabled(db: Session) -> bool:
    return boolean_setting(db, REGISTRATION_SETTING_KEYS["enabled"], False)


def public_registration_available(db: Session) -> bool:
    return (
        public_registration_enabled(db)
        and oidc_login_mode(db) != "oidc"
        and (not registration_verification_required(db) or registration_mail_ready(db))
        and registration_public_url_safe(db)
    )


def registration_settings_view(db: Session) -> dict:
    mail = registration_mail_settings(db)
    selected_role = registration_default_role(db)
    return {
        "enabled": public_registration_enabled(db),
        "available": public_registration_available(db),
        "verification_required": registration_verification_required(db),
        "verification_hours": registration_verification_hours(db),
        "default_role_id": selected_role.id,
        "safe_roles": safe_registration_roles(db),
        "mail": mail,
    }


def save_registration_settings(
    db: Session,
    actor: User,
    *,
    enabled: bool,
    verification_required: bool,
    role_id: int,
    verification_hours: int,
    smtp_host: str,
    smtp_port: int,
    smtp_security: str,
    smtp_username: str,
    smtp_password: str,
    smtp_from: str,
    remove_smtp_password: bool,
    target_login_mode: str,
) -> None:
    safe_roles = safe_registration_roles(db)
    role = next((item for item in safe_roles if item.id == role_id), None)
    if role is None:
        raise ValueError("Choose a non-privileged default registration role.")
    if not 1 <= verification_hours <= 168:
        raise ValueError("Verification links must expire between 1 and 168 hours.")
    host = smtp_host.strip()
    if len(host) > 255 or any(character.isspace() for character in host) or any(character in host for character in "/@"):
        raise ValueError("SMTP host must be a hostname or IP address without a URL or credentials.")
    if not 1 <= smtp_port <= 65535:
        raise ValueError("SMTP port must be between 1 and 65535.")
    if smtp_security not in {"starttls", "tls", "none"}:
        raise ValueError("Unknown SMTP security mode.")
    username = smtp_username.strip()
    if len(username) > 255:
        raise ValueError("SMTP username is too long.")
    from_address = validate_mailbox(smtp_from, "From address") if smtp_from.strip() else ""
    if len(smtp_password) > 2000:
        raise ValueError("SMTP password is too long.")
    if smtp_password and remove_smtp_password:
        raise ValueError("Enter a new SMTP password or remove the saved one, not both.")
    password_configured = bool(app_setting(db, REGISTRATION_SETTING_KEYS["smtp_password"]))
    if remove_smtp_password:
        password_configured = False
    elif smtp_password:
        password_configured = True
    if username and not password_configured:
        raise ValueError("Save an SMTP password when an SMTP username is configured.")
    if enabled and target_login_mode == "oidc":
        raise ValueError("Public local-account registration cannot be enabled in single-sign-on-only mode.")
    if enabled and verification_required and (not host or not from_address):
        raise ValueError("Configure an SMTP host and From address before requiring email verification.")
    if enabled and not registration_public_url_safe(db):
        raise ValueError("Public registration requires an HTTPS Public Base URL (localhost is allowed for testing).")

    before = registration_settings_view(db)
    set_app_setting(db, REGISTRATION_SETTING_KEYS["enabled"], "true" if enabled else "false")
    set_app_setting(
        db,
        REGISTRATION_SETTING_KEYS["verification_required"],
        "true" if verification_required else "false",
    )
    set_app_setting(db, REGISTRATION_SETTING_KEYS["role"], str(role.id))
    set_app_setting(db, REGISTRATION_SETTING_KEYS["expiry"], str(verification_hours))
    set_app_setting(db, REGISTRATION_SETTING_KEYS["smtp_host"], host)
    set_app_setting(db, REGISTRATION_SETTING_KEYS["smtp_port"], str(smtp_port))
    set_app_setting(db, REGISTRATION_SETTING_KEYS["smtp_security"], smtp_security)
    set_app_setting(db, REGISTRATION_SETTING_KEYS["smtp_username"], username)
    set_app_setting(db, REGISTRATION_SETTING_KEYS["smtp_from"], from_address)
    if remove_smtp_password:
        setting = db.get(AppSetting, REGISTRATION_SETTING_KEYS["smtp_password"])
        if setting is not None:
            db.delete(setting)
    elif smtp_password:
        set_app_setting(
            db,
            REGISTRATION_SETTING_KEYS["smtp_password"],
            encrypt_secret(smtp_password, SESSION_SECRET),
        )
    audit(
        db,
        actor,
        "settings",
        "public_registration",
        "registration.settings_updated",
        {
            "enabled": before["enabled"],
            "verification_required": before["verification_required"],
            "role_id": before["default_role_id"],
            "verification_hours": before["verification_hours"],
            "mail_configured": bool(before["mail"]["host"] and before["mail"]["from_address"]),
        },
        {
            "enabled": enabled,
            "verification_required": verification_required,
            "role_id": role.id,
            "verification_hours": verification_hours,
            "mail_configured": bool(host and from_address),
        },
    )


def validate_mailbox(value: str, label: str = "Email address") -> str:
    address = unicodedata.normalize("NFKC", value.strip()).casefold()
    if (
        not address
        or len(address) > 255
        or address.count("@") != 1
        or any(character.isspace() for character in address)
    ):
        raise ValueError(f"{label} is not valid.")
    local, domain = address.rsplit("@", 1)
    if not local or not domain or domain.startswith(".") or domain.endswith(".") or "." not in domain:
        raise ValueError(f"{label} is not valid.")
    return address


def deliver_registration_message(settings: dict, message: EmailMessage) -> None:
    context = ssl.create_default_context()
    if settings["security"] == "tls":
        client = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=10, context=context)
    else:
        client = smtplib.SMTP(settings["host"], settings["port"], timeout=10)
    with client:
        client.ehlo()
        if settings["security"] == "starttls":
            client.starttls(context=context)
            client.ehlo()
        if settings["username"]:
            client.login(settings["username"], settings["password"])
        client.send_message(message)


def send_registration_verification(db: Session, user: User, token: str) -> None:
    settings = registration_mail_settings(db, include_password=True)
    if not settings["host"] or not settings["from_address"]:
        raise ValueError("Registration email delivery is not configured.")
    message = EmailMessage()
    message["Subject"] = "Verify your Puzzary account"
    message["From"] = settings["from_address"]
    message["To"] = user.email or ""
    verification_url = f"{app_base_url(db)}/register/verify?token={quote(token)}"
    message.set_content(
        f"Hello {user.display_name},\n\n"
        "Verify your Puzzary account by opening this one-time link:\n\n"
        f"{verification_url}\n\n"
        f"This link expires in {registration_verification_hours(db)} hours. "
        "If you did not request this account, ignore this message.\n"
    )
    deliver_registration_message(settings, message)


def send_registration_test_email(db: Session, recipient: str) -> None:
    settings = registration_mail_settings(db, include_password=True)
    if not settings["host"] or not settings["from_address"]:
        raise ValueError("Configure an SMTP host and From address before sending a test.")
    message = EmailMessage()
    message["Subject"] = "Puzzary email test"
    message["From"] = settings["from_address"]
    message["To"] = validate_mailbox(recipient, "Test recipient")
    message.set_content("Puzzary successfully connected to this email delivery configuration.\n")
    deliver_registration_message(settings, message)


def password_setup_invite_settings(db: Session, email: str, password: str = "") -> tuple[str, dict]:
    if password.strip():
        raise WebFormError("Leave the temporary password blank to email a setup link.", field="password")
    try:
        email = validate_mailbox(email, "Invitation email address")
    except ValueError as error:
        raise WebFormError("Enter a valid email address to send the invitation.", field="email") from error
    if not registration_mail_ready(db) or not registration_public_url_safe(db):
        raise WebFormError("Configure SMTP and a secure Public Base URL before emailing invitations.")
    try:
        settings = registration_mail_settings(db, include_password=True)
    except ValueError as error:
        raise WebFormError("The saved SMTP password cannot be read. Update it in Settings.") from error
    if settings["username"] and not settings["password"]:
        raise WebFormError("Save the SMTP password in Settings before emailing invitations.")
    return email, settings


def send_password_setup_invite(db: Session, user: User, token: str, settings: dict) -> bool:
    try:
        message = EmailMessage()
        message["Subject"] = f"Your {app_setting(db, 'instance_name', 'Puzzary')} invitation"
        message["From"] = settings["from_address"]
        message["To"] = user.email
        message.set_content(
            "An administrator invited you to create a Puzzary account. Open this link to complete registration:\n\n"
            f"{registration_invite_url(token, db)}\n\n"
            f"This one-time link expires in {RESET_TOKEN_TTL_HOURS} hours. "
            "If you were not expecting an invitation, you can ignore this email.\n"
        )
        deliver_registration_message(settings, message)
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning(
            "Setup invitation email failed for user %s (%s)", user.id, type(error).__name__,
        )
        return False
    return True


def cleanup_stale_registrations(db: Session) -> int:
    cutoff = utcnow() - timedelta(days=REGISTRATION_RETENTION_DAYS)
    users = list(
        db.scalars(
            select(User).where(
                User.registration_source == "self",
                User.is_active == False,  # noqa: E712
                User.email_verified_at.is_(None),
                User.registration_created_at.is_not(None),
                User.registration_created_at < cutoff,
            )
        )
    )
    for user in users:
        user.display_name = f"Expired registration {user.id}"
        user.display_name_normalized = f"expired-registration-{user.id}"
        user.email = None
        user.email_normalized = None
        user.password_hash = None
        user.email_verification_token_hash = None
        user.email_verification_expires_at = None
        user.email_verification_sent_at = None
        user.registration_source = "expired"
    if users:
        db.commit()
    return len(users)


async def registration_cleanup_loop() -> None:
    while True:
        with SessionLocal() as db:
            cleanup_stale_registrations(db)
        await asyncio.sleep(6 * 60 * 60)


PLUGIN_GITHUB_TOKEN_SETTING = "plugin_github_token_encrypted"


def stored_plugin_github_token(db: Session) -> str:
    encrypted = app_setting(db, PLUGIN_GITHUB_TOKEN_SETTING)
    if not encrypted:
        return ""
    try:
        return decrypt_secret(encrypted, SESSION_SECRET)
    except OIDCError as error:
        raise ValueError("The saved GitHub credential cannot be decrypted with this server key.") from error


def plugin_github_access(db: Session) -> dict:
    stored = bool(app_setting(db, PLUGIN_GITHUB_TOKEN_SETTING))
    environment = bool(os.getenv("PUZZARY_PLUGIN_GITHUB_TOKEN", "").strip())
    return {
        "configured": stored or environment,
        "source": "saved" if stored else "environment" if environment else "none",
        "stored": stored,
        "environment_fallback": environment,
    }


def plugin_github_token(db: Session) -> str:
    stored = stored_plugin_github_token(db)
    return stored or os.getenv("PUZZARY_PLUGIN_GITHUB_TOKEN", "").strip()


def validate_plugin_github_token(value: str) -> str:
    token = value.strip()
    if not token:
        raise ValueError("Enter a GitHub credential.")
    if len(token) > 2000 or any(character.isspace() for character in token):
        raise ValueError("The GitHub credential is not valid.")
    return token


def save_plugin_github_token(db: Session, user: User, value: str) -> None:
    token = validate_plugin_github_token(value)
    replacing = bool(app_setting(db, PLUGIN_GITHUB_TOKEN_SETTING))
    set_app_setting(db, PLUGIN_GITHUB_TOKEN_SETTING, encrypt_secret(token, SESSION_SECRET))
    audit(db, user, "plugin_github_access", "private", "plugin.github_access.saved", {"configured": replacing}, {"configured": True})
    db.commit()


def remove_plugin_github_token(db: Session, user: User) -> None:
    setting = db.get(AppSetting, PLUGIN_GITHUB_TOKEN_SETTING)
    existed = setting is not None
    if setting is not None:
        db.delete(setting)
    audit(db, user, "plugin_github_access", "private", "plugin.github_access.removed", {"configured": existed}, {"configured": False})
    db.commit()


def check_plugin_github_token(db: Session, user: User) -> dict:
    result = test_github_access(plugin_github_token(db))
    audit(db, user, "plugin_github_access", "private", "plugin.github_access.tested", {}, {
        "repository": result["repository"],
        "accessible": True,
    })
    db.commit()
    return result


def disabled_puzzle_type_slugs(db: Session) -> set[str]:
    raw_value = app_setting(db, "disabled_puzzle_types", "[]")
    try:
        values = json.loads(raw_value)
    except json.JSONDecodeError:
        values = []
    if not isinstance(values, list):
        return set()
    registered = {puzzle_type.slug for puzzle_type in list_puzzle_types()}
    return {str(value) for value in values if str(value) in registered}


def set_disabled_puzzle_type_slugs(db: Session, slugs: list[str]) -> None:
    registered = {puzzle_type.slug for puzzle_type in list_puzzle_types()}
    disabled = sorted({str(slug) for slug in slugs if str(slug) in registered})
    set_app_setting(db, "disabled_puzzle_types", json.dumps(disabled))


def is_puzzle_type_enabled(db: Session, slug: str) -> bool:
    return slug not in disabled_puzzle_type_slugs(db)


def list_enabled_puzzle_types(db: Session) -> list:
    disabled = disabled_puzzle_type_slugs(db)
    return [puzzle_type for puzzle_type in list_puzzle_types() if puzzle_type.slug not in disabled]


def app_base_url(db: Session | None = None) -> str:
    if db is None:
        return DEFAULT_APP_BASE_URL
    return app_setting(db, "public_base_url", DEFAULT_APP_BASE_URL).rstrip("/")


OIDC_LOGIN_MODES = {"local", "mixed", "oidc"}
OIDC_PROVISIONING_MODES = {"link_only", "jit"}
OIDC_ATTEMPT_TTL_MINUTES = 10


def oidc_login_mode(db: Session) -> str:
    mode = app_setting(db, "oidc_login_mode", "local")
    return mode if mode in OIDC_LOGIN_MODES else "local"


def oidc_callback_url(db: Session) -> str:
    return f"{app_base_url(db)}/auth/oidc/callback"


def oidc_lifecycle_webhook_url(provider: OIDCProvider, db: Session) -> str:
    return f"{app_base_url(db)}/api/oidc/providers/{provider.id}/lifecycle"


def oidc_backchannel_logout_url(provider: OIDCProvider, db: Session) -> str:
    return f"{app_base_url(db)}/auth/oidc/{provider.id}/backchannel-logout"


def oidc_enabled_providers(db: Session) -> list[OIDCProvider]:
    return list(
        db.scalars(
            select(OIDCProvider)
            .where(OIDCProvider.enabled == True)  # noqa: E712
            .order_by(OIDCProvider.display_name, OIDCProvider.id)
        )
    )


def restore_local_login_if_no_oidc_provider(db: Session) -> None:
    db.flush()
    if oidc_login_mode(db) != "local" and not oidc_enabled_providers(db):
        set_app_setting(db, "oidc_login_mode", "local")


def oidc_provider_payload(provider: OIDCProvider, db: Session) -> dict:
    payload = provider_summary(
        provider,
        oidc_callback_url(db),
        oidc_lifecycle_webhook_url(provider, db),
        oidc_backchannel_logout_url(provider, db),
    )
    payload["recent_lifecycle_events"] = [
        {
            "id": event.id,
            "user_id": event.user_id,
            "action": event.action,
            "active": event.active,
            "occurred_at": event.occurred_at.isoformat(),
            "status": event.status,
            "message": event.message,
            "received_at": event.created_at.isoformat(),
        }
        for event in db.scalars(
            select(OIDCLifecycleEvent)
            .where(OIDCLifecycleEvent.provider_id == provider.id)
            .order_by(OIDCLifecycleEvent.id.desc())
            .limit(10)
        )
    ]
    payload["claim_mappings"] = [
        {
            "id": mapping.id,
            "source_claim": mapping.source_claim,
            "external_value": mapping.external_value,
            "target_role_id": mapping.target_role_id,
            "target_role_name": mapping.target_role.name if mapping.target_role else "",
            "target_group_id": mapping.target_group_id,
            "target_group_name": mapping.target_group.name if mapping.target_group else "",
            "enabled": mapping.enabled,
            "privileged_approved": mapping.privileged_approved,
            "privileged": bool(oidc_mapping_permissions(mapping) & DANGEROUS),
        }
        for mapping in sorted(provider.claim_mappings, key=lambda item: (item.source_claim, item.external_value, item.id))
    ]
    payload["recent_access_decisions"] = [
        {
            "id": event.id,
            "identity_id": event.identity_id,
            "user_id": event.user_id,
            "decision": event.decision,
            "reason": event.reason,
            "details": event.details,
            "created_at": event.created_at.isoformat(),
        }
        for event in db.scalars(select(OIDCAccessDecision).where(
            OIDCAccessDecision.provider_id == provider.id
        ).order_by(OIDCAccessDecision.id.desc()).limit(20))
    ]
    return payload


def validate_oidc_provider_values(
    display_name: str,
    issuer_url: str,
    client_id: str,
    scopes: str,
    provisioning_mode: str,
) -> tuple[str, str, str, str, str]:
    name = display_name.strip()
    client = client_id.strip()
    if not name:
        raise OIDCError("Provider display name is required.")
    if not client:
        raise OIDCError("OIDC client ID is required.")
    provisioning = provisioning_mode.strip().lower()
    if provisioning not in OIDC_PROVISIONING_MODES:
        raise OIDCError("Provisioning mode must be explicit linking or player-only automatic creation.")
    return name[:120], normalize_issuer(issuer_url), client[:255], normalize_scopes(scopes), provisioning


def update_oidc_provider(
    db: Session,
    provider: OIDCProvider,
    *,
    display_name: str,
    issuer_url: str,
    client_id: str,
    client_secret: str | None,
    scopes: str,
    provisioning_mode: str,
    enabled: bool,
    default_role_id: int | None = None,
    admission_claim: str = "",
    admission_values=None,
    sync_display_name_on_login: bool = False,
    sync_email_on_login: bool = False,
    sync_mappings_on_login: bool = True,
    lifecycle_sync_enabled: bool | None = None,
    lifecycle_webhook_secret: str | None = None,
    remove_lifecycle_webhook_secret: bool = False,
    lifecycle_disable_local_access: bool | None = None,
) -> None:
    name, issuer, client, clean_scopes, provisioning = validate_oidc_provider_values(
        display_name, issuer_url, client_id, scopes, provisioning_mode
    )
    changed_protocol = (
        provider.issuer_url != issuer
        or provider.client_id != client
        or bool(client_secret)
        or provider.scopes != clean_scopes
    )
    provider.display_name = name
    provider.issuer_url = issuer
    provider.client_id = client
    provider.scopes = clean_scopes
    provider.provisioning_mode = provisioning
    provider.default_role = safe_oidc_default_role(db, default_role_id) if provisioning == "jit" else None
    provider.admission_claim = normalize_oidc_claim_name(admission_claim)
    provider.admission_values = normalize_oidc_admission_values(admission_values) if provider.admission_claim else []
    if provider.admission_claim and not provider.admission_values:
        raise OIDCError("Admission restrictions require at least one allowed claim value.")
    provider.sync_display_name_on_login = sync_display_name_on_login
    provider.sync_email_on_login = sync_email_on_login
    provider.sync_mappings_on_login = sync_mappings_on_login
    if client_secret:
        provider.client_secret_encrypted = encrypt_secret(client_secret, SESSION_SECRET)
    if not provider.client_secret_encrypted:
        raise OIDCError("OIDC client secret is required.")
    if changed_protocol:
        provider.last_tested_at = None
        provider.last_test_status = ""
        provider.last_test_message = "Configuration changed; test it again before enabling."
    if enabled and not (provider.last_tested_at and provider.last_test_status == "ok"):
        raise OIDCError("Test this provider successfully before enabling it.")
    provider.enabled = enabled
    if remove_lifecycle_webhook_secret:
        provider.lifecycle_webhook_secret_encrypted = ""
    if lifecycle_webhook_secret:
        if len(lifecycle_webhook_secret) < 32:
            raise OIDCError("The lifecycle webhook secret must contain at least 32 characters.")
        provider.lifecycle_webhook_secret_encrypted = encrypt_secret(lifecycle_webhook_secret, SESSION_SECRET)
    if lifecycle_disable_local_access is not None:
        provider.lifecycle_disable_local_access = lifecycle_disable_local_access
    if lifecycle_sync_enabled is not None:
        if lifecycle_sync_enabled and not provider.lifecycle_webhook_secret_encrypted:
            raise OIDCError("Save a lifecycle webhook secret before enabling lifecycle synchronization.")
        provider.lifecycle_sync_enabled = lifecycle_sync_enabled


def oidc_event_time(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def revoke_oidc_user_access(db: Session, user: User, *, revoke_credentials: bool) -> None:
    user.session_version = (user.session_version or 1) + 1
    if not revoke_credentials:
        return
    user.api_token_hash = None
    user.api_token_prefix = ""
    user.api_token_last_used_at = None
    now = utcnow()
    db.execute(
        update(PuzzleFeedToken)
        .where(PuzzleFeedToken.user_id == user.id, PuzzleFeedToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        update(PushSubscription)
        .where(PushSubscription.user_id == user.id, PushSubscription.revoked_at.is_(None))
        .values(revoked_at=now)
    )


def reactivate_lifecycle_identity(db: Session, identity: OIDCIdentity, user: User) -> None:
    if user.is_deleted:
        return
    was_user_disabled = identity.user_disabled_by_lifecycle
    identity.lifecycle_active = True
    identity.user_disabled_by_lifecycle = False
    db.flush()
    another_lifecycle_block = db.scalar(
        select(OIDCIdentity.id).where(
            OIDCIdentity.user_id == user.id,
            OIDCIdentity.id != identity.id,
            OIDCIdentity.lifecycle_active == False,  # noqa: E712
            OIDCIdentity.user_disabled_by_lifecycle == True,  # noqa: E712
        ).limit(1)
    )
    if was_user_disabled and another_lifecycle_block is None:
        user.is_active = True


def record_oidc_lifecycle_event(
    db: Session,
    provider: OIDCProvider,
    *,
    event_hash: str,
    subject_hash: str,
    action: str,
    active: bool | None,
    occurred_at: datetime,
    status: str,
    message: str,
    identity: OIDCIdentity | None = None,
    user: User | None = None,
) -> OIDCLifecycleEvent:
    event = OIDCLifecycleEvent(
        provider_id=provider.id,
        identity_id=identity.id if identity else None,
        user_id=user.id if user else None,
        event_hash=event_hash,
        subject_hash=subject_hash,
        action=action,
        active=active,
        occurred_at=occurred_at,
        status=status,
        message=message[:300],
    )
    db.add(event)
    provider.last_lifecycle_event_at = utcnow()
    provider.last_lifecycle_status = status
    provider.last_lifecycle_message = message[:300]
    return event


def unique_account_display_name(db: Session, value: str) -> str:
    base = re.sub(r"\s+", " ", value).strip()[:70] or "OIDC user"
    candidate = base
    number = 2
    while db.scalar(select(User.id).where(
        (User.display_name == candidate)
        | (User.display_name_normalized == normalized_identity(candidate))
    )) is not None:
        suffix = f" {number}"
        candidate = f"{base[:80 - len(suffix)]}{suffix}"
        number += 1
    return candidate


def oidc_identity_after_provisioning_race(db: Session, issuer: str, subject: str) -> OIDCIdentity | None:
    """Reuse the identity committed by the winning concurrent JIT callback."""
    for attempt in range(6):
        identity = db.scalar(select(OIDCIdentity).where(
            OIDCIdentity.issuer == issuer, OIDCIdentity.subject == subject
        ))
        if identity is not None:
            return identity
        db.rollback()
        time.sleep(0.05 * (attempt + 1))
    return None


OIDC_CLAIM_NAME = re.compile(r"^[A-Za-z0-9_.:/-]{1,120}$")


def normalize_oidc_claim_name(value: str) -> str:
    name = value.strip()
    if name and not OIDC_CLAIM_NAME.fullmatch(name):
        raise OIDCError("Claim names may contain only letters, numbers, dot, dash, underscore, colon, and slash.")
    return name


def normalize_oidc_admission_values(values) -> list[str]:
    if isinstance(values, str):
        values = values.replace("\r", "\n").split("\n")
    clean: list[str] = []
    for value in values or []:
        item = str(value).strip()
        if not item:
            continue
        if len(item) > 200 or len(clean) >= 100:
            raise OIDCError("Admission values must contain at most 100 values of 200 characters each.")
        if item not in clean:
            clean.append(item)
    return clean


def safe_oidc_default_role(db: Session, role_id: int | None) -> PermissionRole:
    role = db.get(PermissionRole, role_id) if role_id else db.scalar(
        select(PermissionRole).where(PermissionRole.name == "Player")
    )
    if role is None:
        initialize_permissions(db)
        role = db.scalar(select(PermissionRole).where(PermissionRole.name == "Player"))
    if role is None or not set(role.permissions or []) <= PLAYER:
        raise OIDCError("The automatic-provisioning default role must not grant more access than Player.")
    return role


def oidc_admission_allowed(provider: OIDCProvider, claims: dict) -> tuple[bool, str]:
    if not provider.admission_claim:
        return True, "No admission restriction configured."
    values = claim_values(claims, provider.admission_claim)
    if values is None:
        return False, f"Required admission claim {provider.admission_claim} is missing."
    if not set(values) & set(provider.admission_values or []):
        return False, "The external account is not a member of an allowed admission value."
    return True, "Admission claim matched."


def record_oidc_access_decision(
    db: Session,
    provider: OIDCProvider,
    *,
    issuer: str,
    subject: str,
    decision: str,
    reason: str,
    identity: OIDCIdentity | None = None,
    user: User | None = None,
    details: dict | None = None,
) -> None:
    db.add(OIDCAccessDecision(
        provider_id=provider.id,
        identity_id=identity.id if identity else None,
        user_id=user.id if user else None,
        subject_hash=hash_secret(f"{issuer}:{subject}"),
        decision=decision[:24],
        reason=reason[:300],
        details=details or {},
    ))


def oidc_mapping_permissions(mapping: OIDCClaimMapping) -> set[str]:
    if mapping.target_role is not None:
        return set(mapping.target_role.permissions or [])
    if mapping.target_group is not None:
        return set().union(*(set(role.permissions or []) for role in mapping.target_group.roles)) if mapping.target_group.roles else set()
    return set()


def validate_oidc_mapping(mapping: OIDCClaimMapping) -> None:
    mapping.source_claim = normalize_oidc_claim_name(mapping.source_claim)
    mapping.external_value = mapping.external_value.strip()
    if not mapping.source_claim or not mapping.external_value or len(mapping.external_value) > 200:
        raise OIDCError("A mapping requires a claim name and exact external value.")
    if (mapping.target_role_id is None) == (mapping.target_group_id is None):
        raise OIDCError("A mapping must target exactly one local role or access group.")
    if oidc_mapping_permissions(mapping) & DANGEROUS and not mapping.privileged_approved:
        raise OIDCError("Mappings that grant high-privilege permissions require explicit approval.")


def has_manual_break_glass_admin(db: Session) -> bool:
    for user in db.scalars(select(User).where(User.is_active == True)):  # noqa: E712
        roles = list(user.roles or [])
        for group in user.account_groups or []:
            roles.extend(group.roles or [])
        permissions = set().union(*(set(role.permissions or []) for role in roles)) if roles else set()
        permissions |= {name for name, allowed in (user.permission_overrides or {}).items() if allowed is True}
        permissions -= {name for name, allowed in (user.permission_overrides or {}).items() if allowed is False}
        if ADMIN_CORE <= permissions:
            return True
    return False


def save_oidc_claim_mapping(
    db: Session,
    provider: OIDCProvider,
    actor: User,
    payload: OIDCClaimMappingWrite,
    mapping: OIDCClaimMapping | None = None,
) -> OIDCClaimMapping:
    role = db.get(PermissionRole, payload.target_role_id) if payload.target_role_id else None
    group = db.get(AccountGroup, payload.target_group_id) if payload.target_group_id else None
    if payload.target_role_id and role is None:
        raise OIDCError("The target role does not exist.")
    if payload.target_group_id and group is None:
        raise OIDCError("The target access group does not exist.")
    mapping = mapping or OIDCClaimMapping(provider_id=provider.id, created_by_id=actor.id)
    before = {
        "source_claim": mapping.source_claim,
        "external_value": mapping.external_value,
        "target_role_id": mapping.target_role_id,
        "target_group_id": mapping.target_group_id,
        "enabled": mapping.enabled,
    } if mapping.id else {}
    mapping.source_claim = payload.source_claim
    mapping.external_value = payload.external_value
    mapping.target_role = role
    mapping.target_group = group
    mapping.target_role_id = role.id if role else None
    mapping.target_group_id = group.id if group else None
    mapping.enabled = payload.enabled
    mapping.privileged_approved = payload.privileged_approved
    validate_oidc_mapping(mapping)
    if mapping.privileged_approved and not has_manual_break_glass_admin(db):
        raise OIDCError("Keep a manually granted break-glass administrator before enabling privileged mappings.")
    duplicate = db.scalar(
        select(OIDCClaimMapping.id).where(
            OIDCClaimMapping.provider_id == provider.id,
            OIDCClaimMapping.source_claim == mapping.source_claim,
            OIDCClaimMapping.external_value == mapping.external_value,
            OIDCClaimMapping.target_role_id == mapping.target_role_id,
            OIDCClaimMapping.target_group_id == mapping.target_group_id,
            OIDCClaimMapping.id != (mapping.id or 0),
        )
    )
    if duplicate is not None:
        raise OIDCError("That exact claim mapping already exists.")
    if mapping.id and before and (
        not mapping.enabled
        or before["source_claim"] != mapping.source_claim
        or before["external_value"] != mapping.external_value
        or before["target_role_id"] != mapping.target_role_id
        or before["target_group_id"] != mapping.target_group_id
    ):
        # Configuration changes invalidate only this mapping's materialized
        # grants. A future login may re-add them if the new mapping matches.
        db.execute(delete(OIDCManagedRoleGrant).where(OIDCManagedRoleGrant.mapping_id == mapping.id))
        db.execute(delete(OIDCManagedGroupGrant).where(OIDCManagedGroupGrant.mapping_id == mapping.id))
    db.add(mapping)
    db.flush()
    after = {
        "source_claim": mapping.source_claim,
        "external_value": mapping.external_value,
        "target_role_id": mapping.target_role_id,
        "target_group_id": mapping.target_group_id,
        "enabled": mapping.enabled,
        "privileged_approved": mapping.privileged_approved,
    }
    audit(db, actor, "oidc_claim_mapping", mapping.id, "oidc.mapping.updated", before, after)
    return mapping


def oidc_mapping_target(value: str) -> tuple[int | None, int | None]:
    try:
        target_type, raw_id = value.split(":", 1)
        target_id = int(raw_id)
    except (ValueError, AttributeError) as error:
        raise OIDCError("Choose one mapping target.") from error
    if target_id < 1 or target_type not in {"role", "group"}:
        raise OIDCError("Choose one mapping target.")
    return (target_id, None) if target_type == "role" else (None, target_id)


def account_group_payload(group: AccountGroup) -> dict:
    return {
        "id": group.id,
        "name": group.name,
        "description": group.description,
        "roles": [{"id": role.id, "name": role.name} for role in sorted(group.roles, key=lambda item: item.name)],
    }


def validate_account_group_mapping_privilege(
    db: Session, group: AccountGroup | None, roles: list[PermissionRole]
) -> None:
    if group is None or not (set().union(*(set(role.permissions or []) for role in roles)) & DANGEROUS):
        return
    mappings = list(db.scalars(select(OIDCClaimMapping).where(
        OIDCClaimMapping.target_group_id == group.id, OIDCClaimMapping.enabled == True  # noqa: E712
    )))
    if any(not mapping.privileged_approved for mapping in mappings):
        raise HTTPException(409, "Approve every enabled mapping before this group can grant high-privilege access")
    if mappings and not has_manual_break_glass_admin(db):
        raise HTTPException(409, "Keep a manually granted break-glass administrator for privileged mappings")


def validate_role_mapping_privilege(
    db: Session, role: PermissionRole | None, permissions: set[str]
) -> None:
    if role is None or not (permissions & DANGEROUS):
        return
    direct = list(db.scalars(select(OIDCClaimMapping).where(
        OIDCClaimMapping.target_role_id == role.id, OIDCClaimMapping.enabled == True  # noqa: E712
    )))
    mapped_groups = list(db.scalars(select(AccountGroup).where(AccountGroup.roles.any(PermissionRole.id == role.id))))
    group_ids = [group.id for group in mapped_groups]
    indirect = list(db.scalars(select(OIDCClaimMapping).where(
        OIDCClaimMapping.target_group_id.in_(group_ids), OIDCClaimMapping.enabled == True  # noqa: E712
    ))) if group_ids else []
    mappings = direct + indirect
    if any(not mapping.privileged_approved for mapping in mappings):
        raise HTTPException(409, "Approve every enabled mapping before this role can grant high-privilege access")
    if mappings and not has_manual_break_glass_admin(db):
        raise HTTPException(409, "Keep a manually granted break-glass administrator for privileged mappings")


def save_account_group_record(
    db: Session, actor: User, payload: AccountGroupWrite, group: AccountGroup | None = None
) -> AccountGroup:
    name = payload.name.strip()
    existing = db.scalar(select(AccountGroup).where(AccountGroup.name == name))
    if existing is not None and existing is not group:
        raise HTTPException(409, "Access group name already exists")
    roles = list(db.scalars(select(PermissionRole).where(PermissionRole.id.in_(set(payload.role_ids)))))
    if len(roles) != len(set(payload.role_ids)):
        raise HTTPException(422, "Unknown role")
    validate_account_group_mapping_privilege(db, group, roles)
    before = account_group_payload(group) if group else {}
    group = group or AccountGroup(name=name)
    group.name = name
    group.description = payload.description.strip()
    group.roles = roles
    db.add(group)
    db.flush()
    audit(db, actor, "account_group", group.id, "account_group.updated", before, account_group_payload(group))
    return group


def sync_oidc_mapping_grants(db: Session, identity: OIDCIdentity, provider: OIDCProvider, claims: dict) -> dict:
    if not provider.sync_mappings_on_login:
        identity.last_mapping_status = "disabled"
        identity.last_mapping_message = "Login-time claim synchronization is disabled."
        return {"added": 0, "removed": 0, "unchanged": 0, "skipped_claims": []}
    db.flush()
    existing_roles = {grant.mapping_id: grant for grant in identity.managed_role_grants}
    existing_groups = {grant.mapping_id: grant for grant in identity.managed_group_grants}
    added = removed = unchanged = 0
    skipped: set[str] = set()
    for mapping in provider.claim_mappings:
        if not mapping.enabled:
            continue
        values = claim_values(claims, mapping.source_claim)
        if values is None:
            skipped.add(mapping.source_claim)
            continue
        matched = mapping.external_value in values
        existing = existing_roles.get(mapping.id) or existing_groups.get(mapping.id)
        if matched and existing is None:
            if mapping.target_role_id is not None:
                db.add(OIDCManagedRoleGrant(
                    identity_id=identity.id, mapping_id=mapping.id, role_id=mapping.target_role_id
                ))
            else:
                db.add(OIDCManagedGroupGrant(
                    identity_id=identity.id, mapping_id=mapping.id, group_id=mapping.target_group_id
                ))
            added += 1
        elif not matched and existing is not None:
            db.delete(existing)
            removed += 1
        else:
            unchanged += 1
    identity.last_mapping_sync_at = utcnow()
    identity.last_mapping_status = "ok"
    identity.last_mapping_message = (
        f"Applied login-only claim sync: {added} added, {removed} removed; "
        f"{len(skipped)} absent claims preserved."
    )[:300]
    return {"added": added, "removed": removed, "unchanged": unchanged, "skipped_claims": sorted(skipped)}


def oidc_claim_preview(provider: OIDCProvider, claims: dict) -> dict:
    admitted, admission_message = oidc_admission_allowed(provider, claims)
    matched_roles: list[dict] = []
    matched_groups: list[dict] = []
    absent_claims: set[str] = set()
    permissions: set[str] = set()
    for mapping in provider.claim_mappings:
        if not mapping.enabled:
            continue
        values = claim_values(claims, mapping.source_claim)
        if values is None:
            absent_claims.add(mapping.source_claim)
            continue
        if mapping.external_value not in values:
            continue
        item = {
            "mapping_id": mapping.id,
            "claim": mapping.source_claim,
            "external_value": mapping.external_value,
            "privileged": bool(oidc_mapping_permissions(mapping) & DANGEROUS),
        }
        if mapping.target_role is not None:
            matched_roles.append({**item, "id": mapping.target_role.id, "name": mapping.target_role.name})
            permissions |= set(mapping.target_role.permissions or [])
        elif mapping.target_group is not None:
            matched_groups.append({**item, "id": mapping.target_group.id, "name": mapping.target_group.name})
            for role in mapping.target_group.roles:
                permissions |= set(role.permissions or [])
    return {
        "admitted": admitted,
        "admission_message": admission_message,
        "matched_roles": matched_roles,
        "matched_groups": matched_groups,
        "effective_mapped_permissions": sorted(permissions),
        "absent_claims_preserved": sorted(absent_claims),
    }


def puzzle_url(puzzle_id: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/puzzles/{puzzle_id}"


def puzzle_print_url(puzzle_id: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/puzzles/{puzzle_id}/print"


def puzzle_print_render_url(puzzle_id: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/puzzles/{puzzle_id}/print/render"


def authorized_render_url(puzzle, user, request, db):
    token = URLSafeTimedSerializer(SESSION_SECRET, salt='puzzary-print-render').dumps({
        'puzzle_id':puzzle.id, 'user_id':user.id, 'session_version':user.session_version,
        'api':bool(request.headers.get('authorization')),
        'puzzle_access': puzzle_unlock_fingerprint(puzzle) if puzzle.access_password_hash else '',
    })
    query = {'render_token': token}
    if request.query_params.get('mode') == 'current':
        query['mode'] = 'current'
    if request.query_params.get('group'):
        query['group'] = request.query_params['group']
    return puzzle_print_render_url(puzzle.id,db) + '?' + urlencode(query)


def puzzle_qr_short_url(puzzle_id: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/q/{puzzle_id}"


def puzzle_qr_svg_url(puzzle_id: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/puzzles/{puzzle_id}/qr.svg"


PRINT_PAGE_PRESETS = {
    "receipt": {"label": "Receipt roll", "width_mm": 80.0, "height_mm": None, "margin_mm": 4.0},
    "zebra": {"label": "Zebra roll", "width_mm": 80.0, "height_mm": None, "margin_mm": 4.0},
    "4x6": {"label": "4 x 6 in", "width_mm": 101.6, "height_mm": 152.4, "margin_mm": 5.0},
    "letter": {"label": "US Letter", "width_mm": 215.9, "height_mm": 279.4, "margin_mm": 8.0},
    "a4": {"label": "A4", "width_mm": 210.0, "height_mm": 297.0, "margin_mm": 8.0},
}


def positive_float(value: str | None, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number <= 0:
        return default
    return number


def apply_print_request_layout(layout: dict, request: Request | None = None) -> dict:
    params = request.query_params if request is not None else {}
    requested_size = str(
        params.get("page_size") or params.get("size") or layout.get("page_size") or "receipt"
    ).strip().lower()
    if requested_size not in PRINT_PAGE_PRESETS and requested_size != "custom":
        requested_size = "receipt"

    preset = PRINT_PAGE_PRESETS.get(requested_size, PRINT_PAGE_PRESETS["receipt"])
    width_mm = positive_float(params.get("width_mm"), preset["width_mm"])
    height_mm = positive_float(params.get("height_mm"), preset["height_mm"])
    margin_mm = positive_float(params.get("margin_mm"), preset["margin_mm"]) or 0
    if width_mm is None:
        width_mm = PRINT_PAGE_PRESETS["receipt"]["width_mm"]

    if not 25 <= width_mm <= 1000 or (height_mm is not None and not 25 <= height_mm <= 5000):
        raise HTTPException(status_code=422, detail="Width must be 25-1000mm and height 25-5000mm")
    if params.get("margin_mm") == "0":
        margin_mm = 0

    shortest_side = min(width_mm, height_mm) if height_mm is not None else width_mm
    margin_mm = min(margin_mm, max((shortest_side - 10) / 2, 0))
    content_width_mm = max(width_mm - (margin_mm * 2), 10)

    layout["page_size"] = requested_size
    layout["page_size_label"] = "Custom" if requested_size == "custom" else preset["label"]
    layout["page_width_mm"] = round(width_mm, 2)
    layout["page_height_mm"] = round(height_mm, 2) if height_mm else None
    layout["page_margin_mm"] = round(margin_mm, 2)
    layout["content_width_mm"] = round(content_width_mm, 2)
    layout["page_size_presets"] = [
        {"value": key, "label": value["label"]} for key, value in PRINT_PAGE_PRESETS.items()
    ] + [{"value": "custom", "label": "Custom"}]
    return layout


def qr_png_data_uri(value: str) -> str:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=2, box_size=8)
    qr.add_data(value)
    qr.make(fit=True)
    image = qr.make_image(image_factory=PyPNGImage)
    buffer = BytesIO()
    image.save(buffer)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def print_layout_context(puzzle: Puzzle, puzzle_type, db: Session | None = None) -> dict:
    layout = puzzle_type.print_layout.as_dict()
    if puzzle_type.print_layout_builder is not None:
        try:
            override = puzzle_type.print_layout_builder(
                puzzle.print_payload or {},
                puzzle.play_payload or {},
                puzzle.puzzle_metadata or {},
            )
        except Exception:
            override = {}
        if isinstance(override, dict):
            layout.update(override)
    layout.setdefault("slug", puzzle.puzzle_type)
    layout.setdefault("sheet_class", "print-layout-default")
    layout.setdefault("page_size", "receipt")
    layout.setdefault("fit_to_width", True)
    layout.setdefault("include_open_link", True)
    layout.setdefault("include_solution", False)
    layout.setdefault("show_prompt", True)
    layout.setdefault("instructions", "")
    layout.setdefault("notes", [])
    layout.setdefault("max_width_px", 760)
    layout["url"] = puzzle_url(puzzle.id, db)
    layout["print_url"] = puzzle_print_url(puzzle.id, db)
    layout["render_url"] = puzzle_print_render_url(puzzle.id, db)
    layout["short_url"] = puzzle_qr_short_url(puzzle.id, db)
    layout["qr_url"] = puzzle_qr_svg_url(puzzle.id, db)
    layout["qr_target_url"] = puzzle_qr_short_url(puzzle.id, db)
    layout["qr_data_uri"] = qr_png_data_uri(layout["qr_target_url"])
    return layout


def serialize_puzzle(puzzle: Puzzle, db: Session | None = None) -> PuzzleSummary:
    plugin = get_puzzle_type(puzzle.puzzle_type)
    private_keys = plugin.private_metadata_keys if plugin else ()
    return PuzzleSummary(
        id=puzzle.id,
        puzzle_revision=puzzle.revision_number,
        play_version=puzzle.play_version,
        puzzle_type=puzzle.puzzle_type,
        title=puzzle.title,
        theme=puzzle.theme,
        difficulty=puzzle.difficulty,
        completion_message=puzzle.completion_message or "",
        url=puzzle_url(puzzle.id, db),
        print_payload=puzzle.print_payload,
        play_payload=public_play_payload(puzzle),
        metadata={key: value for key, value in (puzzle.puzzle_metadata or {}).items() if key not in private_keys},
        hints=[hint.text for hint in sorted(puzzle.hints, key=lambda item: item.order)],
        visibility="unlisted" if puzzle_is_unlisted(puzzle) else "public",
        password_protected=bool(puzzle.access_password_hash),
        publication_state=puzzle_publication_state(puzzle),
        publish_at=puzzle.publish_at,
        offline_allowed=not bool((puzzle.puzzle_metadata or {}).get("offline_disabled")),
    )


def public_play_payload(puzzle: Puzzle) -> dict:
    """Return only data that is safe to expose to an ordinary player."""
    payload = deepcopy(puzzle.play_payload or {})
    if puzzle.puzzle_type == "word_search":
        solution_gimmes = (puzzle.solution_payload or {}).get("gimmes", {})
        words = solution_gimmes.get("words", []) if isinstance(solution_gimmes, dict) else []
        payload["gimmes"] = {
            "mode": "found_words",
            "words": [str(word).upper() for word in words if str(word).strip()],
            "cells": printable_gimme_cells(puzzle),
        }
    elif puzzle.puzzle_type == "crossword":
        payload["grid"] = [
            [
                {"open": bool(cell.get("open", cell.get("letter"))), "number": cell.get("number", "")}
                for cell in row
            ]
            for row in payload.get("grid", [])
        ]
        payload["clues"] = [
            {key: value for key, value in clue.items() if key != "answer"}
            for clue in payload.get("clues", [])
        ]
        payload["gimmes"] = deepcopy((puzzle.solution_payload or {}).get("gimmes", {}))
    return payload


def portable_puzzle_item(puzzle: Puzzle, db: Session | None = None) -> dict:
    return {
        "schema": "puzzary.puzzle.item.v1",
        "origin": {
            "id": puzzle.id,
            "url": puzzle_url(puzzle.id, db),
            "exported_from": app_base_url(db),
        },
        "puzzle_type": puzzle.puzzle_type,
        "title": puzzle.title,
        "theme": puzzle.theme,
        "difficulty": puzzle.difficulty,
        "prompt": puzzle.prompt,
        "completion_message": puzzle.completion_message or "",
        "print_payload": puzzle.print_payload or {},
        "play_payload": puzzle.play_payload or {},
        "solution_payload": puzzle.solution_payload or {},
        "metadata": puzzle.puzzle_metadata or {},
        "hints": [hint.text for hint in sorted(puzzle.hints, key=lambda item: item.order)],
        "category": puzzle.category.name if puzzle.category else "",
        "tags": [tag.label for tag in puzzle.tags],
        "source": puzzle.source,
        "created_at": puzzle.created_at.isoformat() if puzzle.created_at else None,
        "attribution": {
            "creator": creator_label(puzzle),
            "license": (puzzle.puzzle_metadata or {}).get("license", ""),
        },
    }


def portable_puzzle_bundle(puzzles: list[Puzzle], db: Session | None = None) -> dict:
    return {
        "schema": "puzzary.puzzle.bundle.v1",
        "exported_at": utcnow().isoformat(),
        "exported_from": app_base_url(db),
        "count": len(puzzles),
        "items": [portable_puzzle_item(puzzle, db) for puzzle in puzzles],
    }


def puzzle_import_sources_from_github(url: str, api_token: str = "") -> list[dict[str, str]]:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host == "gist.github.com":
        gist_id = parsed.path.strip("/").split("/")[-1]
        if not gist_id:
            raise ValueError("GitHub Gist URL is missing a gist id")
        gist_api_url = f"https://api.github.com/gists/{gist_id}"
        gist_payload = json.loads(fetch_dictionary_source(gist_api_url, "generic", api_token)[0]["text"])
        sources = []
        for file_data in gist_payload.get("files", {}).values():
            raw_url = file_data.get("raw_url")
            filename = str(file_data.get("filename", "")).lower()
            if raw_url and filename.endswith((".json", ".puzzary")):
                sources.extend(fetch_dictionary_source(raw_url, "generic", api_token))
        if not sources:
            raise ValueError("No JSON puzzle files were found in that Gist")
        return sources
    sources = fetch_dictionary_source(url, "github", api_token)
    if len(sources) > 1:
        sources = [
            source for source in sources
            if str(source.get("url", "")).lower().endswith((".json", ".puzzary"))
        ]
    if not sources:
        raise ValueError("No JSON puzzle files were found in that GitHub source")
    return sources


def fetch_puzzle_import_sources(source_url: str, api_token: str = "") -> list[dict[str, str]]:
    url = source_url.strip()
    if not url:
        return []
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Puzzle import source must be an http or https URL")
    if parsed.netloc.lower() == "pastebin.com" or parsed.netloc.lower().endswith("github.com"):
        if "github.com" in parsed.netloc.lower():
            return puzzle_import_sources_from_github(url, api_token)
        return fetch_dictionary_source(url, "generic", api_token)
    if parsed.path.rstrip("/").endswith("/api/puzzles/export"):
        return fetch_dictionary_source(url, "generic", api_token)
    if re.search(r"/api/puzzles/[^/]+/export$", parsed.path.rstrip("/")):
        return fetch_dictionary_source(url, "generic", api_token)
    if parsed.path.rstrip("/") and parsed.path.rstrip("/") != "/":
        return fetch_dictionary_source(url, "generic", api_token)
    export_url = f"{parsed.scheme}://{parsed.netloc}/api/puzzles/export"
    return fetch_dictionary_source(export_url, "generic", api_token)


def puzzle_items_from_manifest(payload: object) -> list[dict]:
    if not isinstance(payload, dict):
        raise ValueError("Puzzle import must be a JSON object")
    schema = str(payload.get("schema", ""))
    if schema == "puzzary.puzzle.bundle.v1":
        items = payload.get("items", [])
        if not isinstance(items, list):
            raise ValueError("Puzzle bundle items must be a list")
        return [item for item in items if isinstance(item, dict)]
    if schema == "puzzary.puzzle.item.v1" or {"puzzle_type", "print_payload", "play_payload", "solution_payload"} <= set(payload.keys()):
        return [payload]
    if "items" in payload and isinstance(payload["items"], list):
        return [item for item in payload["items"] if isinstance(item, dict)]
    raise ValueError("Unsupported puzzle import schema")


def parse_puzzle_import_items(source_text: str = "", source_url: str = "", api_token: str = "") -> list[dict]:
    sources: list[dict[str, str]] = []
    if source_text.strip():
        sources.append({"url": "pasted-content", "content_type": "application/json", "text": source_text})
    sources.extend(fetch_puzzle_import_sources(source_url, api_token))
    if not sources:
        raise ValueError("Provide pasted JSON, an uploaded file, or a source URL")
    items: list[dict] = []
    for source in sources:
        try:
            payload = json.loads(source["text"])
        except json.JSONDecodeError as error:
            raise ValueError(f"Puzzle source is not valid JSON: {error}") from error
        source_items = puzzle_items_from_manifest(payload)
        for item in source_items:
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            item["metadata"] = {**metadata, "import_source_url": source.get("url", source_url)}
            items.append(item)
    return items


def normalize_import_id(item: dict) -> str:
    origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
    return str(origin.get("id") or item.get("id") or "").strip()


def existing_imported_puzzle(db: Session, item: dict) -> Puzzle | None:
    origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
    origin_id = normalize_import_id(item)
    origin_url = str(origin.get("url") or "").strip()
    matches = []
    if origin_id:
        matches.append(Puzzle.puzzle_metadata["import_origin"]["id"].as_string() == origin_id)
    if origin_url:
        matches.append(Puzzle.puzzle_metadata["import_origin"]["url"].as_string() == origin_url)
    if not matches:
        return None
    return db.scalar(select(Puzzle).where(Puzzle.source == "imported", or_(*matches)).limit(1))


def validate_portable_puzzle_item(db: Session, item: dict) -> tuple[bool, str]:
    puzzle_type_slug = str(item.get("puzzle_type") or "").strip()
    if not puzzle_type_slug:
        return False, "Missing puzzle_type"
    if get_puzzle_type(puzzle_type_slug) is None:
        return False, f"Puzzle type '{puzzle_type_slug}' is not installed"
    if not is_puzzle_type_enabled(db, puzzle_type_slug):
        return False, f"Puzzle type '{puzzle_type_slug}' is disabled"
    for key in ("print_payload", "play_payload", "solution_payload"):
        if not isinstance(item.get(key), dict):
            return False, f"{key} must be an object"
    return True, ""


def validate_manual_puzzle_payload(db: Session, payload: PuzzleManualWrite, allow_draft: bool = True) -> tuple[bool, str]:
    item = {
        "puzzle_type": payload.puzzle_type,
        "print_payload": payload.print_payload,
        "play_payload": payload.play_payload,
        "solution_payload": payload.solution_payload,
    }
    valid, error = validate_portable_puzzle_item(db, item)
    if not valid:
        return False, error
    if payload.draft and allow_draft:
        return True, ""
    for key in ("print_payload", "play_payload", "solution_payload"):
        value = getattr(payload, key)
        if not value:
            return False, f"{key} is required before publishing"
        kind = str(value.get("kind") or "").strip()
        if not kind:
            return False, f"{key}.kind is required before publishing"
        if kind != payload.puzzle_type:
            return False, f"{key}.kind must match puzzle_type"
    return True, ""


def parse_json_object_field(value: str, field_name: str) -> dict:
    text = value.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{field_name} must be valid JSON: {error}") from error
    if not isinstance(parsed, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    return parsed


def normalize_completion_message(value: str) -> str:
    message = value.strip()
    if len(message) > 500:
        raise ValueError("Completion message must be 500 characters or fewer")
    if any(ord(character) < 32 and character not in "\r\n\t" for character in message):
        raise ValueError("Completion message contains unsupported control characters")
    return message


def manual_payload_from_form(
    puzzle_type: str,
    title: str,
    theme: str,
    difficulty: str,
    completion_message: str,
    prompt: str,
    print_payload: str,
    play_payload: str,
    solution_payload: str,
    metadata: str,
    hints: str,
    draft: str,
    visibility: str = "public",
    access_password: str = "",
    remove_access_password: bool = False,
    publish_at: str = "",
    offline_allowed: bool = True,
) -> PuzzleManualWrite:
    hint_lines = [line.strip() for line in hints.splitlines() if line.strip()]
    if not title.strip():
        raise ValueError("Title is required for raw payload mode")
    return PuzzleManualWrite(
        puzzle_type=puzzle_type.strip(),
        title=title.strip(),
        theme=(theme.strip() or "manual")[:80],
        difficulty=(difficulty.strip() or "manual")[:40],
        completion_message=normalize_completion_message(completion_message),
        prompt=prompt.strip(),
        print_payload=parse_json_object_field(print_payload, "Print payload"),
        play_payload=parse_json_object_field(play_payload, "Play payload"),
        solution_payload=parse_json_object_field(solution_payload, "Solution payload"),
        metadata=parse_json_object_field(metadata, "Metadata"),
        hints=hint_lines,
        draft=draft == "true",
        visibility="unlisted" if visibility == "unlisted" else "public",
        access_password=access_password,
        remove_access_password=remove_access_password,
        publish_at=parse_local_datetime(publish_at, "Publication date/time") if publish_at.strip() else None,
        offline_allowed=offline_allowed,
    )


def write_manual_puzzle(
    db: Session,
    payload: PuzzleManualWrite,
    creator: User | None,
    puzzle: Puzzle | None = None,
) -> Puzzle:
    if creator:
        require_owned(creator, 'puzzles', 'edit', puzzle.created_by_id) if puzzle else require_permission(creator, 'puzzles.create')
        if not payload.draft:
            require_owned(creator, 'puzzles', 'publish', puzzle.created_by_id if puzzle else creator.id)
        if not payload.draft and payload.publish_at is not None:
            require_owned(creator, 'puzzles', 'schedule', puzzle.created_by_id if puzzle else creator.id)
    valid, error = validate_manual_puzzle_payload(db, payload)
    if not valid:
        raise ValueError(error)
    schedule_at = require_future_publish_at(payload.publish_at) if not payload.draft and payload.publish_at else None
    metadata = dict(payload.metadata or {})
    metadata["manual"] = True
    metadata["draft"] = bool(payload.draft)
    metadata["visibility"] = payload.visibility
    metadata["offline_disabled"] = not payload.offline_allowed
    metadata["manual_updated_at"] = utcnow().isoformat()
    now = datetime.now(timezone.utc)
    creating = puzzle is None
    before_state = None if creating else puzzle_publication_state(puzzle)
    before_publish_at = None if creating or puzzle.publish_at is None else puzzle.publish_at.isoformat()
    if creating:
        puzzle = Puzzle(
            id=uuid.uuid4().hex[:12],
            puzzle_type=payload.puzzle_type,
            title=payload.title[:160],
            theme=payload.theme[:80],
            difficulty=payload.difficulty[:40],
            prompt=payload.prompt,
            completion_message=normalize_completion_message(payload.completion_message),
            print_payload=payload.print_payload,
            play_payload=payload.play_payload,
            solution_payload=payload.solution_payload,
            puzzle_metadata=metadata,
            source="manual",
            publish_at=schedule_at,
            auto_archive_at=None if payload.draft else default_auto_archive_at(schedule_at),
            archived_at=now if payload.draft else None,
            created_by_id=creator.id if creator is not None else None,
        )
        db.add(puzzle)
        db.flush()
    else:
        puzzle.puzzle_type = payload.puzzle_type
        puzzle.title = payload.title[:160]
        puzzle.theme = payload.theme[:80]
        puzzle.difficulty = payload.difficulty[:40]
        puzzle.prompt = payload.prompt
        puzzle.completion_message = normalize_completion_message(payload.completion_message)
        puzzle.print_payload = payload.print_payload
        puzzle.play_payload = payload.play_payload
        puzzle.solution_payload = payload.solution_payload
        puzzle.puzzle_metadata = metadata
        puzzle.source = "manual"
        puzzle.publish_at = schedule_at
        puzzle.archived_at = now if payload.draft else None
        if payload.draft:
            puzzle.auto_archive_at = None
        elif puzzle.auto_archive_at is None or (
            schedule_at is not None
            and (puzzle.auto_archive_at.replace(tzinfo=timezone.utc) if puzzle.auto_archive_at.tzinfo is None else puzzle.auto_archive_at) <= schedule_at
        ):
            puzzle.auto_archive_at = default_auto_archive_at(schedule_at)
    update_puzzle_access_password(
        puzzle,
        payload.access_password,
        payload.remove_access_password if not creating else False,
    )
    puzzle.hints.clear()
    db.flush()
    for index, hint_text in enumerate(payload.hints, start=1):
        db.add(PuzzleHint(puzzle_id=puzzle.id, order=index, text=hint_text))
    after_state = puzzle_publication_state(puzzle)
    if creator is not None:
        action = None
        if after_state == "scheduled":
            action = "puzzle.rescheduled" if before_state == "scheduled" else "puzzle.scheduled"
        elif before_state == "scheduled" and after_state == "draft":
            action = "puzzle.schedule_canceled"
        elif after_state == "published" and (creating or before_state in {"draft", "scheduled"}):
            action = "puzzle.published"
        if action:
            audit(db, creator, "puzzle", puzzle.id, action, {
                "state": before_state, "publish_at": before_publish_at,
            }, {
                "state": after_state,
                "publish_at": puzzle.publish_at.isoformat() if puzzle.publish_at else None,
            })
    if after_state == "published" and (creating or before_state in {"draft", "scheduled"}):
        puzzle_notifications.queue_puzzle_publication(db, puzzle)
    db.commit()
    db.refresh(puzzle)
    return puzzle


def puzzle_is_draft(puzzle: Puzzle) -> bool:
    metadata = puzzle.puzzle_metadata if isinstance(puzzle.puzzle_metadata, dict) else {}
    return bool(metadata.get("draft"))


def manual_puzzle_publish_error(db: Session, puzzle: Puzzle) -> str:
    metadata = puzzle.puzzle_metadata if isinstance(puzzle.puzzle_metadata, dict) else {}
    if not (metadata.get("manual") or puzzle.source == "manual"):
        return ""
    payload = PuzzleManualWrite(
        puzzle_type=puzzle.puzzle_type,
        title=puzzle.title,
        theme=puzzle.theme,
        difficulty=puzzle.difficulty,
        prompt=puzzle.prompt,
        completion_message=puzzle.completion_message or "",
        print_payload=puzzle.print_payload or {},
        play_payload=puzzle.play_payload or {},
        solution_payload=puzzle.solution_payload or {},
        metadata=metadata,
        draft=False,
        visibility="unlisted" if puzzle_is_unlisted(puzzle) else "public",
    )
    valid, error = validate_manual_puzzle_payload(db, payload, allow_draft=False)
    return "" if valid else error


def active_word_definitions(word: DictionaryWord) -> list[DictionaryDefinition]:
    return [definition for definition in word.definitions if definition.archived_at is None]


templates.env.globals["active_word_definitions"] = active_word_definitions


def dashboard_review_context(
    db: Session,
    puzzles: list[Puzzle],
    all_word_banks: list[WordBank],
    bank_counts: dict,
) -> dict:
    now = utcnow()
    soon_cutoff = now + timedelta(hours=24)
    draft_puzzles = [puzzle for puzzle in puzzles if puzzle_is_draft(puzzle)]
    incomplete_puzzles = []
    manual_ids = [puzzle.id for puzzle in puzzles
                  if (puzzle.puzzle_metadata or {}).get("manual") or puzzle.source == "manual"]
    manuals = {puzzle.id: puzzle for puzzle in db.scalars(select(Puzzle).where(Puzzle.id.in_(manual_ids)))} if manual_ids else {}
    for puzzle_id in manual_ids:
        puzzle = manuals[puzzle_id]
        error = manual_puzzle_publish_error(db, puzzle)
        if error:
            incomplete_puzzles.append({"puzzle": puzzle, "error": error})
    dictionary = dashboard_dictionary_review(db)
    archived_banks = [bank for bank in all_word_banks if bank.archived_at is not None]
    empty_banks = [
        bank for bank in all_word_banks
        if bank.archived_at is None and bank_counts[bank.id] == 0
    ]
    auto_archive_soon = []
    for puzzle in puzzles:
        auto_archive_at = utc_datetime(puzzle.auto_archive_at)
        if puzzle.archived_at is None and auto_archive_at is not None and now <= auto_archive_at <= soon_cutoff:
            auto_archive_soon.append(puzzle)
    return {
        "counts": {
            **dictionary["counts"],
            "draft_puzzles": len(draft_puzzles),
            "incomplete_puzzles": len(incomplete_puzzles),
            "archived_banks": len(archived_banks),
            "empty_banks": len(empty_banks),
            "unused_tags": unused_tag_count(db),
            "auto_archive_soon": len(auto_archive_soon),
        },
        "draft_puzzles": draft_puzzles[:8],
        "incomplete_puzzles": incomplete_puzzles[:8],
        "words_without_definitions": dictionary["words_without_definitions"],
    }


def import_portable_puzzles(
    db: Session,
    items: list[dict],
    creator: User | None = None,
    dry_run: bool = True,
    duplicate_policy: str = "skip",
    import_ids: list[str] | None = None,
    idempotency_key: str = "",
) -> dict:
    selected_ids = {str(item_id) for item_id in (import_ids or []) if str(item_id).strip()}
    result = {
        "dry_run": dry_run,
        "total": len(items),
        "processed": 0,
        "imported": 0,
        "skipped": 0,
        "duplicates": 0,
        "unsupported": 0,
        "items": [],
        "errors": [],
    }
    for index, item in enumerate(items, start=1):
        origin_id = normalize_import_id(item) or f"item-{index}"
        if selected_ids and origin_id not in selected_ids:
            continue
        result["processed"] += 1
        valid, error = validate_portable_puzzle_item(db, item)
        row = {
            "origin_id": origin_id,
            "title": str(item.get("title") or "Imported Puzzle"),
            "puzzle_type": str(item.get("puzzle_type") or ""),
            "action": "preview",
            "error": error,
        }
        if not valid:
            result["unsupported"] += 1
            result["skipped"] += 1
            row["action"] = "unsupported"
            result["items"].append(row)
            continue
        prior_request_import = None
        if idempotency_key:
            prior_request_import = db.scalar(select(Puzzle).where(
                Puzzle.source == "imported",
                Puzzle.puzzle_metadata["import_request_id"].as_string() == idempotency_key,
                Puzzle.puzzle_metadata["import_request_item"].as_string() == origin_id,
            ))
        if prior_request_import is not None:
            result["duplicates"] += 1
            result["skipped"] += 1
            row["action"] = "duplicate"
            row["existing_id"] = prior_request_import.id
            row["local_id"] = prior_request_import.id
            result["items"].append(row)
            continue
        duplicate = existing_imported_puzzle(db, item)
        if duplicate is not None and duplicate_policy != "copy":
            result["duplicates"] += 1
            result["skipped"] += 1
            row["action"] = "duplicate"
            row["existing_id"] = duplicate.id
            result["items"].append(row)
            continue
        row["action"] = "import" if not dry_run else "ready"
        result["items"].append(row)
        if dry_run:
            continue
        origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        metadata = {
            **metadata,
            "imported_at": utcnow().isoformat(),
            "import_origin": origin,
            "import_schema": str(item.get("schema") or "puzzary.puzzle.item.v1"),
            **({"import_request_id": idempotency_key, "import_request_item": origin_id} if idempotency_key else {}),
        }
        draft = bool(creator and not can_owned(creator,'puzzles','publish',creator.id))
        metadata['draft'] = draft
        puzzle = Puzzle(
            id=uuid.uuid4().hex[:12],
            puzzle_type=str(item.get("puzzle_type")),
            title=str(item.get("title") or "Imported Puzzle")[:160],
            theme=str(item.get("theme") or "imported")[:80],
            difficulty=str(item.get("difficulty") or "imported")[:40],
            prompt=str(item.get("prompt") or ""),
            completion_message=normalize_completion_message(str(item.get("completion_message") or "")),
            print_payload=item.get("print_payload") or {},
            play_payload=item.get("play_payload") or {},
            solution_payload=item.get("solution_payload") or {},
            puzzle_metadata=metadata,
            source="imported",
            auto_archive_at=None if draft else default_auto_archive_at(),
            archived_at=utcnow() if draft else None,
            created_by_id=creator.id if creator is not None else None,
        )
        db.add(puzzle)
        db.flush()
        for hint_index, hint_text in enumerate(item.get("hints") if isinstance(item.get("hints"), list) else [], start=1):
            if str(hint_text).strip():
                db.add(PuzzleHint(puzzle_id=puzzle.id, order=hint_index, text=str(hint_text).strip()))
        if not draft:
            puzzle_notifications.queue_puzzle_publication(db, puzzle)
        result["imported"] += 1
        row["local_id"] = puzzle.id
    if not dry_run:
        db.commit()
    return result


def puzzle_preview(puzzle: Puzzle, artwork_options: dict) -> dict:
    kind = puzzle.puzzle_type
    puzzle_type = get_puzzle_type(kind)
    label = puzzle_type.label if puzzle_type is not None else kind.replace("_", " ").title()
    fallback = fallback_preview(kind, label)
    metadata = puzzle.puzzle_metadata or {}
    if puzzle_type is None:
        return fallback
    if kind == "jigsaw":
        rows, columns = (str(artwork_options.get(key, "")) for key in ("rows", "columns"))
        rows = int(rows) if re.fullmatch(r"[0-9]{1,3}", rows) else 0
        columns = int(columns) if re.fullmatch(r"[0-9]{1,3}", columns) else 0
        count = metadata.get("piece_count") or rows * columns
        dimensions = f"{rows} × {columns} · " if rows and columns else ""
        return {
            **fallback, "kind": "jigsaw", "meta": f"{dimensions}{count} pieces" if count else "Jigsaw",
            "rows": rows, "columns": columns,
            "image_url": f"/puzzles/{puzzle.id}/thumbnail" if library_artwork_visible(puzzle, artwork_options) else "",
        }
    if kind == "color":
        count = metadata.get("region_count")
        return {
            **fallback, "kind": "color", "meta": f"{count} regions" if count else "Color",
            "mode": artwork_options.get("mode") or "free", "region_count": count or 0,
            "image_url": f"/puzzles/{puzzle.id}/thumbnail" if library_artwork_visible(puzzle, artwork_options) else "",
        }
    if kind in DIAGRAM_TYPES:
        return fallback | extra_preview(kind, puzzle.play_payload or {}) | {
            "image_url": f"/puzzles/{puzzle.id}/thumbnail",
        }
    if puzzle_type.social_preview_artwork:
        fallback["image_url"] = f"/puzzles/{puzzle.id}/thumbnail"
    if puzzle_type.preview_builder is None:
        return fallback
    try:
        preview = puzzle_type.preview_builder(puzzle.print_payload or {}, puzzle.play_payload or {}, puzzle.puzzle_metadata or {})
    except Exception:
        return fallback
    if not isinstance(preview, dict) or not isinstance(preview.get("kind"), str) or not preview["kind"]:
        return fallback
    # Image bytes and URLs from plugin preview dictionaries never go in the page or list API.
    preview = {key: value for key, value in preview.items() if key not in {"image", "image_alt", "image_url"}}
    return fallback | preview


def library_metadata(db: Session):
    # The editor stores an additional copy of uploaded artwork in its options.
    metadata = Puzzle.puzzle_metadata
    if db.get_bind().dialect.name == "postgresql":
        public_fields = cast(metadata, JSONB).op("-")("manual_editor_options")
    else:
        public_fields = func.json_remove(metadata, "$.manual_editor_options")
    return with_expression(metadata, type_coerce(public_fields, metadata.type))


LIBRARY_ARTWORK_OPTIONS = {
    "jigsaw": (
        Puzzle.play_payload["show_reference"].as_string().label("reference"),
        Puzzle.play_payload["mystery_mode"].as_string().label("mystery"),
        Puzzle.play_payload["rows"].as_string().label("rows"),
        Puzzle.play_payload["columns"].as_string().label("columns"),
    ),
    "color": (
        Puzzle.play_payload["progressive"]["enabled"].as_string().label("progressive"),
        Puzzle.play_payload["mode"].as_string().label("mode"),
    ),
}


def library_artwork_visible(puzzle: Puzzle, options: dict) -> bool:
    metadata = puzzle.puzzle_metadata or {}
    off = {"none", "false", "0", ""}
    if puzzle.puzzle_type == "jigsaw":
        return (
            str(options.get("reference")).lower() in {"true", "1"}
            and str(options.get("mystery")).lower() in off
            and str(metadata.get("mystery_mode")).lower() in off
            and str(metadata.get("show_reference")).lower() in {"none", "true", "1"}
        )
    return str(options.get("progressive")).lower() in off and str(metadata.get("progressive_reveal")).lower() in off


def library_previews(db: Session, request: Request, user: User, puzzles: list[Puzzle]) -> dict:
    ids = [puzzle.id for puzzle in puzzles]
    series_ids = set(db.scalars(select(PuzzleSeriesEntry.puzzle_id).where(PuzzleSeriesEntry.puzzle_id.in_(ids)))) if ids else set()
    previews = {}
    permitted = []
    for puzzle in puzzles:
        if not puzzle_access_granted(request, puzzle):
            previews[puzzle.id] = {"kind": "locked", "label": "Password protected", "icon": "🔒", "meta": "Unlock to view"}
            continue
        if puzzle.id in series_ids:
            try:
                require_series_access(db, puzzle, user)
            except HTTPException as error:
                if error.status_code != 423:
                    raise
                previews[puzzle.id] = {"kind": "locked", "label": "Series stage locked", "icon": "🔒", "meta": "Complete the previous stage"}
                continue
        permitted.append(puzzle)

    preview_ids = []
    for puzzle in permitted:
        plugin = get_puzzle_type(puzzle.puzzle_type)
        if plugin and (plugin.preview_builder or puzzle.puzzle_type in DIAGRAM_TYPES) and puzzle.puzzle_type not in LIBRARY_ARTWORK_OPTIONS:
            preview_ids.append(puzzle.id)
    if preview_ids:
        # Load only the play/print representations required by existing preview builders.
        db.scalars(select(Puzzle).where(Puzzle.id.in_(preview_ids)).options(
            load_only(Puzzle.id, Puzzle.print_payload, Puzzle.play_payload),
        )).all()
    artwork_options = {}
    for kind, columns in LIBRARY_ARTWORK_OPTIONS.items():
        artwork_ids = [puzzle.id for puzzle in permitted if puzzle.puzzle_type == kind]
        if artwork_ids:
            rows = db.execute(select(Puzzle.id, *columns).where(Puzzle.id.in_(artwork_ids))).mappings()
            artwork_options.update((row["id"], row) for row in rows)
    permitted_ids = [puzzle.id for puzzle in permitted]
    custom_ids = set(db.scalars(
        select(PuzzleThumbnail.puzzle_id).where(PuzzleThumbnail.puzzle_id.in_(permitted_ids)),
    )) if permitted_ids else set()
    for puzzle in permitted:
        options = artwork_options.get(puzzle.id, {})
        preview = puzzle_preview(puzzle, options)
        if puzzle.id in custom_ids and (
            puzzle.puzzle_type not in LIBRARY_ARTWORK_OPTIONS or library_artwork_visible(puzzle, options)
        ):
            preview["image_url"] = f"/puzzles/{puzzle.id}/thumbnail"
        previews[puzzle.id] = preview
    return previews


def library_preview_answers(db: Session, user: User, previews: dict) -> dict:
    ids = [puzzle_id for puzzle_id, preview in previews.items() if preview["kind"] in {"sudoku", "crossword"}]
    if not ids:
        return {}
    rows = db.execute(select(
        PuzzleProgress.puzzle_id, PuzzleProgress.progress_payload["answers"],
    ).where(PuzzleProgress.user_id == user.id, PuzzleProgress.puzzle_id.in_(ids)))
    return {
        puzzle_id: {
            cell: value for cell, value in answers.items()
            if isinstance(value, str) and len(value) == 1 and value.isalnum()
        }
        for puzzle_id, answers in rows if isinstance(answers, dict)
    }


def parse_date_boundary(value: str, end_of_day: bool = False) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        if "T" in text:
            parsed = datetime.fromisoformat(text)
        else:
            parsed = datetime.fromisoformat(f"{text}T{'23:59:59' if end_of_day else '00:00:00'}")
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Date filter is not valid") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=app_timezone())
    return parsed.astimezone(timezone.utc)


def library_filter_state(request: Request, current_user: User) -> dict:
    params = request.query_params
    status = params.get("status", "any")
    if status not in {"any", "not_started", "in_progress", "completed"}:
        status = "any"
    completed = params.get("completed", "any")
    if completed not in {"any", "completed", "not_completed"}:
        completed = "any"
    started = params.get("started", "any")
    if started not in {"any", "started", "not_started"}:
        started = "any"
    archive_status = params.get("archive_status", "any")
    if archive_status not in {"any", "soon", "scheduled", "none"}:
        archive_status = "any"
    availability = params.get("availability", "active")
    if availability not in {"active", "archived", "scheduled", "any"}:
        availability = "active"
    sort = params.get("sort", "created_desc")
    valid_sorts = {
        "created_desc",
        "created_asc",
        "archive_asc",
        "archive_desc",
        "title_asc",
        "title_desc",
        "type_asc",
        "difficulty_asc",
        "creator_asc",
        "progress_desc",
        "progress_asc",
    }
    if sort not in valid_sorts:
        sort = "created_desc"
    return {
        "q": params.get("q", "").strip(),
        "types": params.getlist("type"),
        "tags": params.getlist("tag"),
        "themes": params.getlist("theme"),
        "difficulty": params.getlist("difficulty"),
        "status": status,
        "completed": completed,
        "started": started,
        "created_from": params.get("created_from", ""),
        "created_to": params.get("created_to", ""),
        "archive_from": params.get("archive_from", ""),
        "archive_to": params.get("archive_to", ""),
        "archive_status": archive_status,
        "created_by": params.get("created_by", "any"),
        "availability": availability,
        "sort": sort,
        "printable": params.get("printable", "false").lower() in {"1", "true", "yes"},
        "limit": max(12, min(200, int(params.get("limit", "60") or 60))) if str(params.get("limit", "60")).isdigit() else 60,
        "current_user_id": current_user.id,
    }


def library_theme_label(value: str) -> str:
    return value.replace("_", " ").replace("-", " ").title()


def library_theme_value(value: str) -> str:
    return slugify(library_theme_label(value))


def puzzle_theme_keys(puzzle: Puzzle) -> set[str]:
    keys = {puzzle.theme, slugify(puzzle.theme) if puzzle.theme else "", library_theme_value(puzzle.theme) if puzzle.theme else ""}
    if puzzle.category is not None:
        keys |= {str(puzzle.category.id), puzzle.category.slug, puzzle.category.name, library_theme_value(puzzle.category.name)}
    if puzzle.word_bank is not None:
        keys |= {puzzle.word_bank.slug, puzzle.word_bank.name, library_theme_value(puzzle.word_bank.name)}
    return {key for key in keys if key}


def creator_label(puzzle: Puzzle) -> str:
    return puzzle.creator.display_name if puzzle.creator is not None else "Unknown"


def puzzle_search_text(puzzle: Puzzle) -> str:
    parts = [
        puzzle.title,
        puzzle.prompt,
        puzzle.puzzle_type,
        puzzle.theme,
        puzzle.difficulty,
        puzzle.category.name if puzzle.category else "",
        puzzle.word_bank.name if puzzle.word_bank else "",
        creator_label(puzzle),
    ]
    parts.extend(tag.label for tag in puzzle.tags)
    return " ".join(part for part in parts if part).lower()


def active_filter_chips(filters: dict, options: dict) -> list[dict[str, str]]:
    chips: list[dict[str, str]] = []
    param_map = {
        "types": ("type", "Type", {item["value"]: item["label"] for item in options["types"]}),
        "tags": ("tag", "Tag", {item["value"]: item["label"] for item in options["tags"]}),
        "themes": ("theme", "Theme", {item["value"]: item["label"] for item in options["themes"]}),
        "difficulty": ("difficulty", "Difficulty", {item["value"]: item["label"] for item in options["difficulty"]}),
    }
    for key, (param, label, labels) in param_map.items():
        for value in filters[key]:
            chips.append({"param": param, "value": value, "label": f"{label}: {labels.get(value, value)}"})
    single_filters = [
        ("q", "Search", ""),
        ("status", "Status", "any"),
        ("completed", "Completed", "any"),
        ("started", "Started", "any"),
        ("created_from", "Created after", ""),
        ("created_to", "Created before", ""),
        ("archive_from", "Archives after", ""),
        ("archive_to", "Archives before", ""),
        ("archive_status", "Archive", "any"),
        ("created_by", "Creator", "any"),
        ("availability", "Availability", "active"),
        ("sort", "Sort", "created_desc"),
    ]
    creator_labels = {item["value"]: item["label"] for item in options["creators"]}
    sort_labels = {item["value"]: item["label"] for item in options["sorts"]}
    for key, label, default in single_filters:
        value = filters[key]
        if value == default or value == "":
            continue
        label_value = creator_labels.get(value, value) if key == "created_by" else sort_labels.get(value, value) if key == "sort" else value.replace("_", " ").title()
        chips.append({"param": key, "value": value, "label": f"{label}: {label_value}"})
    return chips


def query_without(request: Request, param: str, value: str | None = None) -> str:
    pairs = []
    for key, item in request.query_params.multi_items():
        if key == param and (value is None or item == value):
            continue
        pairs.append((key, item))
    query = urlencode(pairs, doseq=True)
    return f"/library?{query}" if query else "/library"


def safe_library_return_to(value: str) -> str:
    if re.fullmatch(r"/collections/[a-f0-9]{24}", value):
        return value
    if not value.startswith("/library"):
        return "/library"
    if "://" in value or value.startswith("//"):
        return "/library"
    return value


def safe_return_to(value: str, default: str = "/library") -> str:
    if not value or "://" in value or value.startswith("//"):
        return default
    allowed_prefixes = ("/library", "/puzzles/", "/groups", "/generate", "/admin", "/account", "/collections")
    if not value.startswith(allowed_prefixes):
        return default
    return value


def library_options(db: Session, puzzles: list[Puzzle], current_user: User) -> dict:
    visible_tag_ids = {tag.id for puzzle in puzzles for tag in puzzle.tags}
    tags = db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(visible_tag_ids)).order_by(PuzzleTag.tag_type, PuzzleTag.name)).all()
    users = db.scalars(select(User).order_by(User.display_name)).all()
    theme_values: dict[str, str] = {}
    for puzzle in puzzles:
        if puzzle.theme:
            theme_values.setdefault(library_theme_value(puzzle.theme), library_theme_label(puzzle.theme))
        if puzzle.category is not None:
            theme_values.setdefault(library_theme_value(puzzle.category.name), puzzle.category.name)
        if puzzle.word_bank is not None:
            theme_values.setdefault(library_theme_value(puzzle.word_bank.name), puzzle.word_bank.name)
    return {
        "types": [{"value": puzzle_type.slug, "label": puzzle_type.label} for puzzle_type in list_puzzle_types()],
        "tags": [{"value": str(tag.id), "label": tag.label} for tag in tags],
        "themes": [{"value": value, "label": label} for value, label in sorted(theme_values.items(), key=lambda item: item[1].lower())],
        "difficulty": [{"value": value, "label": value.title()} for value in ("easy", "medium", "hard")],
        "creators": [
            {"value": "me", "label": "Created by me"},
            {"value": "unknown", "label": "Unknown creator"},
        ] + [{"value": str(user.id), "label": user.display_name} for user in users],
        "sorts": [
            {"value": "created_desc", "label": "Newest first"},
            {"value": "created_asc", "label": "Oldest first"},
            {"value": "archive_asc", "label": "Archive soonest"},
            {"value": "archive_desc", "label": "Archive latest"},
            {"value": "title_asc", "label": "Title A-Z"},
            {"value": "title_desc", "label": "Title Z-A"},
            {"value": "type_asc", "label": "Puzzle type"},
            {"value": "difficulty_asc", "label": "Difficulty"},
            {"value": "creator_asc", "label": "Creator"},
            {"value": "progress_desc", "label": "Most progress"},
            {"value": "progress_asc", "label": "Least progress"},
        ],
    }


def filtered_library(
    db: Session,
    request: Request,
    current_user: User,
    include_archived_for_admin: bool = True,
    *,
    include_unplayed_totals: bool = True,
) -> dict:
    def discoverable(puzzle: Puzzle) -> bool:
        if puzzle.archived_at is not None:
            return include_archived_for_admin and can_view(current_user, puzzle)
        return can_discover(current_user, puzzle)

    filters = library_filter_state(request, current_user)
    include_unplayed_totals = include_unplayed_totals or filters["sort"].startswith("progress_")
    query = select(Puzzle).options(
        library_metadata(db), defer(Puzzle.print_payload), defer(Puzzle.play_payload),
        selectinload(Puzzle.tags), selectinload(Puzzle.category), selectinload(Puzzle.word_bank),
        selectinload(Puzzle.creator),
    ).order_by(desc(Puzzle.created_at))
    if not include_unplayed_totals:
        query = query.options(defer(Puzzle.solution_payload))
    all_puzzles = [puzzle for puzzle in db.scalars(query) if discoverable(puzzle)]
    options = library_options(db, all_puzzles, current_user)
    progress_by_puzzle = progress_states(db, current_user, all_puzzles, include_unplayed_totals=include_unplayed_totals)
    now = utcnow()
    soon_cutoff = now + timedelta(hours=48)
    created_from = parse_date_boundary(filters["created_from"]) if filters["created_from"] else None
    created_to = parse_date_boundary(filters["created_to"], end_of_day=True) if filters["created_to"] else None
    archive_from = parse_date_boundary(filters["archive_from"]) if filters["archive_from"] else None
    archive_to = parse_date_boundary(filters["archive_to"], end_of_day=True) if filters["archive_to"] else None
    selected_tags = {int(tag_id) for tag_id in filters["tags"] if str(tag_id).isdigit()}

    def matches(puzzle: Puzzle) -> bool:
        if not discoverable(puzzle):
            return False
        if filters["availability"] == "active" and puzzle.archived_at is not None:
            return False
        if filters["availability"] == "archived" and puzzle.archived_at is None:
            return False
        if filters["availability"] == "scheduled" and puzzle.auto_archive_at is None:
            return False
        if filters["printable"]:
            puzzle_type = get_puzzle_type(puzzle.puzzle_type)
            if puzzle_type is None or not puzzle_type.supports_print or puzzle_type.digital_only:
                return False
            if not puzzle_access_granted(request, puzzle):
                return False
            try:
                require_series_access(db, puzzle, current_user)
            except HTTPException as error:
                if error.status_code == 423:
                    return False
                raise
        if not include_archived_for_admin and puzzle.archived_at is not None:
            return False
        if filters["types"] and puzzle.puzzle_type not in filters["types"]:
            return False
        if filters["difficulty"] and puzzle.difficulty not in filters["difficulty"]:
            return False
        if filters["themes"] and not (puzzle_theme_keys(puzzle) & set(filters["themes"])):
            return False
        if selected_tags and not ({tag.id for tag in puzzle.tags} & selected_tags):
            return False
        progress = progress_by_puzzle.get(puzzle.id, {"found": 0, "total": 0, "status": "not_started"})
        status = str(progress.get("status", "not_started"))
        if filters["status"] != "any" and status != filters["status"]:
            return False
        if filters["completed"] == "completed" and status != "completed":
            return False
        if filters["completed"] == "not_completed" and status == "completed":
            return False
        if filters["started"] == "started" and status == "not_started":
            return False
        if filters["started"] == "not_started" and status != "not_started":
            return False
        if created_from and puzzle.created_at < created_from:
            return False
        if created_to and puzzle.created_at > created_to:
            return False
        if archive_from and (puzzle.auto_archive_at is None or puzzle.auto_archive_at < archive_from):
            return False
        if archive_to and (puzzle.auto_archive_at is None or puzzle.auto_archive_at > archive_to):
            return False
        if filters["archive_status"] == "scheduled" and puzzle.auto_archive_at is None:
            return False
        if filters["archive_status"] == "none" and puzzle.auto_archive_at is not None:
            return False
        if filters["archive_status"] == "soon" and not (puzzle.archived_at is None and puzzle.auto_archive_at is not None and now <= puzzle.auto_archive_at <= soon_cutoff):
            return False
        if filters["created_by"] == "me" and puzzle.created_by_id != current_user.id:
            return False
        if filters["created_by"] == "unknown" and puzzle.created_by_id is not None:
            return False
        if filters["created_by"].isdigit() and puzzle.created_by_id != int(filters["created_by"]):
            return False
        if filters["q"] and filters["q"].lower() not in puzzle_search_text(puzzle):
            return False
        return True

    filtered = [puzzle for puzzle in all_puzzles if matches(puzzle)]
    sort = filters["sort"]
    difficulty_rank = {"easy": 1, "medium": 2, "hard": 3}

    def archive_key(puzzle: Puzzle) -> datetime:
        return puzzle.auto_archive_at or datetime.max.replace(tzinfo=timezone.utc)

    sorters = {
        "created_asc": lambda puzzle: (puzzle.created_at, puzzle.id),
        "archive_asc": lambda puzzle: (archive_key(puzzle), puzzle.title.lower()),
        "archive_desc": lambda puzzle: (archive_key(puzzle), puzzle.title.lower()),
        "title_asc": lambda puzzle: (puzzle.title.lower(), puzzle.id),
        "title_desc": lambda puzzle: (puzzle.title.lower(), puzzle.id),
        "type_asc": lambda puzzle: (puzzle.puzzle_type, puzzle.title.lower()),
        "difficulty_asc": lambda puzzle: (difficulty_rank.get(puzzle.difficulty, 99), puzzle.title.lower()),
        "creator_asc": lambda puzzle: (creator_label(puzzle).lower(), puzzle.title.lower()),
        "progress_desc": lambda puzzle: (int(progress_by_puzzle.get(puzzle.id, {}).get("found", 0)), puzzle.created_at),
        "progress_asc": lambda puzzle: (int(progress_by_puzzle.get(puzzle.id, {}).get("found", 0)), puzzle.created_at),
        "created_desc": lambda puzzle: (puzzle.created_at, puzzle.id),
    }
    reverse = sort in {"created_desc", "archive_desc", "title_desc", "progress_desc"}
    filtered.sort(key=sorters.get(sort, sorters["created_desc"]), reverse=reverse)
    limit = filters["limit"]
    visible = filtered[:limit]
    return {
        "puzzles": visible,
        "all_count": len(all_puzzles),
        "result_count": len(filtered),
        "has_more": len(filtered) > limit,
        "next_limit": min(200, limit + 24),
        "filters": filters,
        "options": options,
        "progress_by_puzzle": {puzzle.id: progress_by_puzzle[puzzle.id] for puzzle in visible if puzzle.id in progress_by_puzzle},
        "previews_by_puzzle": library_previews(db, request, current_user, visible),
        "labels_by_type": {puzzle_type.slug: puzzle_type.label for puzzle_type in list_puzzle_types()},
    }


def serialize_library_item(puzzle: Puzzle, current_user: User, preview: dict, progress: dict | None, db: Session | None = None) -> dict:
    progress = progress or {"found": 0, "total": progress_response(puzzle, current_user, None).expected_count, "status": "not_started"}
    return {
        "id": puzzle.id,
        "title": puzzle.title,
        "puzzle_type": puzzle.puzzle_type,
        "puzzle_type_label": get_puzzle_type(puzzle.puzzle_type).label if get_puzzle_type(puzzle.puzzle_type) else puzzle.puzzle_type,
        "theme": puzzle.theme,
        "difficulty": puzzle.difficulty,
        "category": puzzle.category.name if puzzle.category else None,
        "tags": [serialize_tag(tag) for tag in puzzle.tags],
        "created_by": {
            "id": puzzle.creator.id if puzzle.creator else None,
            "display_name": creator_label(puzzle),
        },
        "created_at": puzzle.created_at.isoformat() if puzzle.created_at else None,
        "auto_archive_at": puzzle.auto_archive_at.isoformat() if puzzle.auto_archive_at else None,
        "publication_state": puzzle_publication_state(puzzle),
        "publish_at": puzzle.publish_at.isoformat() if puzzle.publish_at else None,
        "archived_at": puzzle.archived_at.isoformat() if puzzle.archived_at else None,
        "source": puzzle.source,
        "progress": progress,
        "preview": preview,
        "url": puzzle_url(puzzle.id, db),
        "password_protected": bool(puzzle.access_password_hash),
    }


def serialize_generation_field(field) -> dict:
    validation = {}
    if field.required:
        validation["required"] = True
    if field.minimum is not None:
        validation["minimum"] = field.minimum
    if field.maximum is not None:
        validation["maximum"] = field.maximum
    if field.options:
        validation["allowed_values"] = [option["value"] for option in field.options]
    return {
        "name": field.name,
        "label": field.label,
        "field_type": field.field_type,
        "default": field.default,
        "required": field.required,
        "help_text": field.help_text,
        "options": list(field.options),
        "minimum": field.minimum,
        "maximum": field.maximum,
        "enabled_when": dict(field.enabled_when),
        "validation": validation,
    }


def validate_generation_options(puzzle_type, options: dict, fields=None) -> dict:
    validated = dict(options or {})
    for field in (fields if fields is not None else puzzle_type.generation_fields):
        raw_value = validated.get(field.name)
        raw_values = raw_value if isinstance(raw_value, list) else ([raw_value] if raw_value not in (None, "") else [])
        values = [str(value).strip() for value in raw_values if str(value).strip()]
        input_name = f"gen_{field.name}"
        if field.required and not values:
            raise WebFormError(f"{field.label} is required", field=input_name, status_code=400)

        allowed_values = {str(option["value"]) for option in field.options}
        if allowed_values and values:
            invalid_values = [value for value in values if value not in allowed_values]
            if invalid_values:
                raise WebFormError(f"{field.label} has an unsupported value", field=input_name, status_code=400)

        if field.field_type == "number" and values:
            try:
                numeric_value = int(values[0])
            except ValueError as error:
                raise WebFormError(f"{field.label} must be a number", field=input_name, status_code=400) from error
            if field.minimum is not None and numeric_value < field.minimum:
                raise WebFormError(f"{field.label} must be at least {field.minimum}", field=input_name, status_code=400)
            if field.maximum is not None and numeric_value > field.maximum:
                raise WebFormError(f"{field.label} must be no more than {field.maximum}", field=input_name, status_code=400)
    return validated


def puzzle_export_contract(puzzle_type) -> list[dict]:
    options = []
    if puzzle_type.supports_print and not puzzle_type.digital_only:
        variants = ["blank", "current"] if puzzle_type.supports_current_print else ["blank"]
        options.extend({"format": output, "variants": variants, "offline": False} for output in ("print", "pdf"))
    options.extend({
        "format": item.format, "variants": [item.variant], "label": item.label,
        "offline": item.offline and puzzle_type.supports_offline,
    } for item in puzzle_type.image_exports)
    return options


def serialize_puzzle_type_contract(puzzle_type, enabled: bool = True) -> dict:
    needs_word_bank = "word_bank" in puzzle_type.source_requirements
    return {
        "slug": puzzle_type.slug,
        "label": puzzle_type.label,
        "description": puzzle_type.description,
        "enabled": enabled,
        "supports_generator": puzzle_type.supports_generator,
        "creation_modes": [
            mode
            for mode, supported in (
                ("generate", puzzle_type.supports_generator),
                ("manual", puzzle_type.manual_builder is not None),
            )
            if supported
        ],
        "supports_print": puzzle_type.supports_print,
        "exports": puzzle_export_contract(puzzle_type) if enabled else [],
        "supports_web_play": puzzle_type.supports_web_play,
        "supports_group_solve": puzzle_type.collaboration is not None,
        "supports_demo": demo_mode.compatible(puzzle_type),
        "supports_offline": puzzle_type.supports_offline,
        "offline_progress_fields": list(puzzle_type.offline_progress_fields),
        "offline_notes": puzzle_type.offline_notes,
        "offline_validation": puzzle_type.offline_validation,
        "offline_hash_mode": puzzle_type.offline_hash_mode,
        "offline_has_game_data": puzzle_type.offline_game_data is not None,
        "offline_has_solution_parts": puzzle_type.offline_solution_parts is not None,
        "collaboration_fields": [serialize_generation_field(field) for field in puzzle_type.collaboration_fields],
        "digital_only": puzzle_type.digital_only,
        "supports_gimmes": puzzle_type.supports_gimmes,
        "gimme_modes": list(puzzle_type.gimme_modes),
        "needs_word_bank": needs_word_bank,
        "theme_mode": puzzle_type.theme_mode,
        "source_requirements": list(puzzle_type.source_requirements),
        "word_bank_fields": list(puzzle_type.word_bank_fields) if needs_word_bank else [],
        "word_bank_required_fields": list(puzzle_type.word_bank_required_fields) if needs_word_bank else [],
        "generation_fields": [serialize_generation_field(field) for field in puzzle_type.generation_fields],
        "manual_editor_fields": [serialize_generation_field(field) for field in puzzle_type.manual_editor_fields],
        "manual_editor_script": puzzle_type.manual_editor_script,
        "play_script": puzzle_type.play_script,
        "supports_manual_editor": puzzle_type.manual_builder is not None,
        "print_layout": puzzle_type.print_layout.as_dict(),
        "templates": {
            "play": f"puzzle_types/{puzzle_type.slug}.html",
            "solution": f"puzzle_solutions/{puzzle_type.slug}.html",
            "print": f"puzzle_print/{puzzle_type.slug}.html",
        },
    }


def puzzle_type_generation_schemas(db: Session | None = None, include_disabled: bool = False) -> dict[str, dict]:
    schemas = {}
    disabled = disabled_puzzle_type_slugs(db) if db is not None else set()
    for puzzle_type in list_puzzle_types():
        enabled = puzzle_type.slug not in disabled
        if not enabled and not include_disabled:
            continue
        schemas[puzzle_type.slug] = serialize_puzzle_type_contract(puzzle_type, enabled)
    return schemas


def generation_options_from_form(form) -> dict:
    options = {}
    for key, value in form.multi_items():
        if not key.startswith("gen_"):
            continue
        option_key = key.removeprefix("gen_")
        value = str(value).strip()
        if value:
            if option_key in options:
                if not isinstance(options[option_key], list):
                    options[option_key] = [options[option_key]]
                options[option_key].append(value)
            else:
                options[option_key] = value
    return options


def prefixed_options_from_form(form, prefix: str) -> dict:
    options = {}
    for key, value in form.multi_items():
        if not key.startswith(prefix):
            continue
        option_key = key.removeprefix(prefix)
        value = str(value).strip()
        if value:
            if option_key in options:
                if not isinstance(options[option_key], list):
                    options[option_key] = [options[option_key]]
                options[option_key].append(value)
            else:
                options[option_key] = value
    return options


def build_manual_payload_from_helper(
    db: Session,
    puzzle_type_slug: str,
    title: str,
    theme: str,
    difficulty: str,
    completion_message: str,
    draft: str,
    form,
    visibility: str = "public",
    access_password: str = "",
    remove_access_password: bool = False,
    publish_at: str = "",
    offline_allowed: bool = True,
) -> PuzzleManualWrite:
    puzzle_type = get_puzzle_type(puzzle_type_slug)
    if puzzle_type is None or not is_puzzle_type_enabled(db, puzzle_type_slug):
        raise ValueError("Unsupported puzzle type")
    if puzzle_type.manual_builder is None:
        raise ValueError("This puzzle type does not have a GUI editor helper yet")
    try:
        manual_options = validate_generation_options(
            puzzle_type,
            prefixed_options_from_form(form, "manual_"),
            fields=puzzle_type.manual_editor_fields,
        )
    except HTTPException as error:
        raise ValueError(str(error.detail)) from error
    manual_options["_theme"] = theme.strip() or "manual"
    manual_options["_difficulty"] = difficulty.strip() or "manual"
    generated = puzzle_type.manual_builder(manual_options)
    metadata = dict(generated.metadata or {})
    metadata["manual_editor"] = True
    metadata["manual_editor_options"] = manual_options
    return PuzzleManualWrite(
        puzzle_type=puzzle_type_slug,
        title=(title.strip() or generated.title)[:160],
        theme=(theme.strip() or "manual")[:80],
        difficulty=(difficulty.strip() or "manual")[:40],
        completion_message=normalize_completion_message(completion_message),
        prompt=generated.prompt,
        print_payload=generated.print_payload,
        play_payload=generated.play_payload,
        solution_payload=generated.solution_payload,
        metadata=metadata,
        hints=generated.hints,
        draft=draft == "true",
        visibility="unlisted" if visibility == "unlisted" else "public",
        access_password=access_password,
        remove_access_password=remove_access_password,
        publish_at=parse_local_datetime(publish_at, "Publication date/time") if publish_at.strip() else None,
        offline_allowed=offline_allowed,
    )


def printable_gimme_cells(puzzle: Puzzle) -> dict[str, str]:
    print_payload = puzzle.print_payload if isinstance(puzzle.print_payload, dict) else {}
    solution_payload = puzzle.solution_payload if isinstance(puzzle.solution_payload, dict) else {}
    gimmes = print_payload.get("gimmes") if isinstance(print_payload.get("gimmes"), dict) else solution_payload.get("gimmes", {})
    if not isinstance(gimmes, dict):
        return {}

    if print_payload.get("kind") == "crossword":
        cells = gimmes.get("cells", {})
        if not isinstance(cells, dict):
            return {}
        return {str(key): str(value).upper()[:1] for key, value in cells.items() if str(value).strip()}

    if print_payload.get("kind") == "word_search":
        gimme_words = {str(word).upper() for word in gimmes.get("words", []) if str(word).strip()}
        cells = {}
        for placement in solution_payload.get("placements", []):
            word = str(placement.get("word", "")).upper()
            if word not in gimme_words:
                continue
            start = placement.get("start", [])
            direction = placement.get("direction", [])
            if len(start) != 2 or len(direction) != 2:
                continue
            x, y = int(start[0]), int(start[1])
            dx, dy = int(direction[0]), int(direction[1])
            for index, letter in enumerate(word):
                cells[f"{x + dx * index},{y + dy * index}"] = letter
        return cells

    return {}


def printable_gimme_words(puzzle: Puzzle) -> list[str]:
    print_payload = puzzle.print_payload if isinstance(puzzle.print_payload, dict) else {}
    solution_payload = puzzle.solution_payload if isinstance(puzzle.solution_payload, dict) else {}
    gimmes = print_payload.get("gimmes") if isinstance(print_payload.get("gimmes"), dict) else solution_payload.get("gimmes", {})
    if not isinstance(gimmes, dict):
        return []
    return sorted({str(word).upper() for word in gimmes.get("words", []) if str(word).strip()})


def printable_gimme_entries(puzzle: Puzzle) -> list[dict[str, int | str]]:
    print_payload = puzzle.print_payload if isinstance(puzzle.print_payload, dict) else {}
    solution_payload = puzzle.solution_payload if isinstance(puzzle.solution_payload, dict) else {}
    gimmes = print_payload.get("gimmes") if isinstance(print_payload.get("gimmes"), dict) else solution_payload.get("gimmes", {})
    if not isinstance(gimmes, dict):
        return []
    return [
        {"number": int(entry["number"]), "direction": str(entry["direction"])[:12]}
        for entry in gimmes.get("entries", [])
        if isinstance(entry, dict) and str(entry.get("number", "")).isdigit()
        and entry.get("direction") in {"across", "down"}
    ]


def serialize_tag(tag: PuzzleTag) -> dict:
    return {
        "id": tag.id,
        "type": tag.tag_type,
        "name": tag.name,
        "slug": tag.slug,
        "label": tag.label,
    }


def serialize_definition(definition: DictionaryDefinition) -> dict:
    return {
        "id": definition.id,
        "definition": definition.definition,
        "part_of_speech": definition.part_of_speech,
        "clues": stored_definition_clues(definition),
        "example": definition.example,
        "source": definition.source,
        "position": definition.position,
        "properties": definition.properties or {},
        "archived": definition.archived_at is not None,
        "archived_at": definition.archived_at.isoformat() if definition.archived_at else None,
        "tags": [serialize_tag(tag) for tag in definition.tags],
    }


def serialize_dictionary_word(word: DictionaryWord) -> dict:
    return {
        "id": word.id,
        "word": word.word,
        "display_text": word.display_text,
        "clue": word.clue,
        "part_of_speech": word.part_of_speech,
        "properties": word.properties or {},
        "archived": word.archived_at is not None,
        "banned": word.banned_at is not None,
        "tags": [serialize_tag(tag) for tag in word.tags],
        "definitions": [serialize_definition(definition) for definition in word.definitions],
    }


def dictionary_export_payload(words: list[DictionaryWord]) -> dict:
    return {
        "schema": "puzzary.dictionary.v1",
        "exported_at": utcnow().isoformat(),
        "total": len(words),
        "items": [serialize_dictionary_word(word) for word in words],
    }


def serialize_word_bank_link(link: WordBankWord) -> dict:
    return {
        "id": link.id,
        "word_id": link.word_id,
        "definition_id": link.definition_id,
        "position": link.position,
        "word": serialize_dictionary_word(link.word) if link.word is not None else None,
        "definition": serialize_definition(link.definition) if link.definition is not None else None,
    }


def serialize_word_bank(bank: WordBank, include_words: bool = False) -> dict:
    payload = bank.payload if isinstance(bank.payload, dict) else {}
    data = {
        "id": bank.id,
        "name": bank.name,
        "slug": bank.slug,
        "description": bank.description,
        "mode": word_bank_mode(bank),
        "category_id": bank.category_id,
        "category": bank.category.name if bank.category else None,
        "tags": [serialize_tag(tag) for tag in bank.tags],
        "properties": payload.get("properties", {}),
        "archived": bank.archived_at is not None,
        "archived_at": bank.archived_at.isoformat() if bank.archived_at else None,
        "created_at": bank.created_at.isoformat() if bank.created_at else None,
    }
    if include_words:
        data["entries"] = [serialize_word_bank_link(link) for link in sorted(bank.word_links, key=lambda item: item.position)]
    else:
        data["entry_count"] = len(bank.word_links)
    return data


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return slug or uuid.uuid4().hex[:8]


def unique_slug(db: Session, model: type, value: str, ignore_id: int | None = None) -> str:
    base_slug = slugify(value)
    slug = base_slug
    suffix = 2
    while True:
        existing = db.scalar(select(model).where(model.slug == slug))
        if existing is None or existing.id == ignore_id:
            return slug
        slug = f"{base_slug}_{suffix}"
        suffix += 1


def parse_words(value: str) -> list[str]:
    words = []
    for part in re.split(r"[\n,;]+", value):
        word = re.sub(r"[^A-Za-z0-9]+", "", part).upper()
        if word and word not in words:
            words.append(word)
    return words


def normalize_word(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", value).upper()


def normalize_dictionary_word(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", value).lower()


def normalize_definition_signature(definition: str, part_of_speech: str = "") -> str:
    normalized_definition = re.sub(r"\s+", " ", definition.strip().lower())
    normalized_part = re.sub(r"\s+", " ", part_of_speech.strip().lower())
    return f"{normalized_part}|{normalized_definition}"


def import_dictionary_words(
    db: Session,
    imported_words: list[ImportedWord],
    source_label: str = "",
    tag_ids: list[int] | None = None,
    dry_run: bool = True,
    max_items: int = 500,
) -> dict:
    import_label = source_label.strip() or "External Import"
    imported_at = datetime.now(timezone.utc).isoformat()
    selected_tags = tags_for_ids(db, tag_ids or [])
    source_tag = get_or_create_tag(db, "Source", import_label) if not dry_run else None
    if source_tag is not None and all(tag.id != source_tag.id for tag in selected_tags):
        selected_tags.append(source_tag)

    result = {
        "dry_run": dry_run,
        "source_label": import_label,
        "fetched_words": len(imported_words),
        "processed_words": 0,
        "added_words": 0,
        "merged_words": 0,
        "skipped_words": 0,
        "added_definitions": 0,
        "skipped_duplicate_definitions": 0,
        "sample_words": [],
        "errors": [],
    }

    for imported in imported_words[: max(1, min(max_items, 5000))]:
        word_key = normalize_dictionary_word(imported.word)
        if not word_key:
            result["skipped_words"] += 1
            continue
        result["processed_words"] += 1
        existing = db.scalar(select(DictionaryWord).where(DictionaryWord.word == word_key))
        word_exists = existing is not None
        if not dry_run and existing is None:
            existing = DictionaryWord(
                word=word_key,
                display_text=imported.display_text.strip() or imported.word.strip(),
                clue=imported.clue.strip(),
                part_of_speech=imported.part_of_speech.strip(),
                properties={**(imported.properties or {}), "import_source": import_label, "imported_at": imported_at},
            )
            existing.tags = list(selected_tags)
            db.add(existing)
            db.flush()
        elif not dry_run and existing is not None:
            if not existing.display_text and imported.display_text.strip():
                existing.display_text = imported.display_text.strip()
            if not existing.clue and imported.clue.strip():
                existing.clue = imported.clue.strip()
            if not existing.part_of_speech and imported.part_of_speech.strip():
                existing.part_of_speech = imported.part_of_speech.strip()
            existing_tag_ids = {tag.id for tag in existing.tags}
            for tag in selected_tags:
                if tag.id not in existing_tag_ids:
                    existing.tags.append(tag)
                    existing_tag_ids.add(tag.id)

        if word_exists:
            result["merged_words"] += 1
        else:
            result["added_words"] += 1
        if len(result["sample_words"]) < 10:
            result["sample_words"].append(
                {
                    "word": imported.display_text or imported.word,
                    "action": "merge" if word_exists else "add",
                    "definitions": len(imported.definitions),
                }
            )

        existing_signatures = set()
        if existing is not None:
            existing_signatures = {
                normalize_definition_signature(definition.definition, definition.part_of_speech)
                for definition in existing.definitions
            }
        seen_import_signatures: set[str] = set()
        for index, imported_definition in enumerate(imported.definitions, start=1):
            signature = normalize_definition_signature(
                imported_definition.definition,
                imported_definition.part_of_speech or imported.part_of_speech,
            )
            if not signature.strip("|") or signature in existing_signatures or signature in seen_import_signatures:
                result["skipped_duplicate_definitions"] += 1
                continue
            seen_import_signatures.add(signature)
            result["added_definitions"] += 1
            if dry_run or existing is None:
                continue
            definition = DictionaryDefinition(
                word=existing,
                definition=imported_definition.definition.strip(),
                part_of_speech=(imported_definition.part_of_speech or imported.part_of_speech).strip(),
                example=imported_definition.example.strip(),
                source=import_label[:120],
                position=max((item.position for item in existing.definitions), default=0) + index,
                properties={
                    **(imported_definition.properties or {}),
                    "import_source": import_label,
                    "imported_at": imported_at,
                    "clues": [clue.strip() for clue in imported_definition.clues if clue.strip()],
                },
            )
            definition.tags = definition_tags_from_form(
                db,
                [tag.id for tag in selected_tags],
                definition.part_of_speech,
                "\n".join(imported_definition.clues),
            )
            for tag_name in imported_definition.tags:
                tag = get_or_create_tag(db, "Imported", tag_name)
                if tag is not None and all(existing_tag.id != tag.id for existing_tag in definition.tags):
                    definition.tags.append(tag)
            db.add(definition)

    if not dry_run:
        db.commit()
    return result


def normalize_seed(value: str | None) -> str:
    if value and value.strip():
        return value.strip()
    return uuid.uuid4().hex[:12]


def word_bank_words(bank: WordBank | None) -> list[str]:
    if bank is None:
        return []
    linked_words = [link.word.word for link in sorted(bank.word_links, key=lambda item: item.position)]
    if linked_words:
        return linked_words
    words = bank.payload.get("words", [])
    if not isinstance(words, list):
        return []
    return [str(word).upper() for word in words if str(word).strip()]


def word_bank_mode(bank: WordBank | None) -> str:
    if bank is None or not isinstance(bank.payload, dict):
        return "manual"
    return str(bank.payload.get("mode") or "manual")


def definition_clue(definition: DictionaryDefinition | None) -> str:
    if definition is None:
        return ""
    clues = stored_definition_clues(definition)
    return clues[0] if clues else definition.definition


templates.env.globals["word_bank_mode"] = word_bank_mode
templates.env.globals["definition_clue"] = definition_clue


def word_bank_entries(db: Session, bank: WordBank | None, excluded_tag_ids: set[int] | None = None, dictionary_words: list[DictionaryWord] | None = None) -> list[dict]:
    if bank is None:
        return []
    excluded_tag_ids = excluded_tag_ids or set()
    entries: list[dict] = []
    if word_bank_mode(bank) == "automatic":
        tag_ids = {tag.id for tag in bank.tags}
        if not tag_ids:
            return []
        words = dictionary_words if dictionary_words is not None else db.scalars(dictionary_statement()).all()
        for word in words:
            if word.archived_at is not None or word.banned_at is not None:
                continue
            word_tag_ids = {tag.id for tag in word.tags}
            definitions = sorted(
                [definition for definition in word.definitions if definition.archived_at is None],
                key=lambda item: item.position,
            )
            matched_definitions = [
                definition
                for definition in definitions
                if tag_ids & ({tag.id for tag in definition.tags} | word_tag_ids)
            ]
            if not matched_definitions and tag_ids & word_tag_ids:
                matched_definitions = [None]
            for definition in matched_definitions:
                if definition is not None and excluded_tag_ids & {tag.id for tag in definition.tags}:
                    continue
                if excluded_tag_ids & word_tag_ids:
                    continue
                entries.append({"word": word, "definition": definition, "properties": {**(word.properties or {}), **((definition.properties or {}) if definition else {})}})
        return entries

    for link in sorted(bank.word_links, key=lambda item: item.position):
        word = link.word
        if word.archived_at is not None or word.banned_at is not None:
            continue
        if excluded_tag_ids & {tag.id for tag in word.tags}:
            continue
        definition = link.definition
        if definition is not None and definition.archived_at is not None:
            continue
        if definition is not None and excluded_tag_ids & {tag.id for tag in definition.tags}:
            continue
        entries.append({"word": word, "definition": definition, "properties": {**(word.properties or {}), **((definition.properties or {}) if definition else {})}})
    return entries


def get_or_create_word(db: Session, value: str) -> DictionaryWord | None:
    word = normalize_word(value)
    if not word:
        return None
    existing = db.scalar(select(DictionaryWord).where(DictionaryWord.word == word))
    if existing is not None:
        return existing
    entry = DictionaryWord(word=word, display_text=word)
    db.add(entry)
    db.flush()
    return entry


def sync_word_bank_words(db: Session, bank: WordBank, words: list[str]) -> None:
    bank.word_links.clear()
    db.flush()
    for position, word_value in enumerate(words):
        entry = get_or_create_word(db, word_value)
        if entry is not None:
            bank.word_links.append(WordBankWord(word=entry, position=position))


def add_word_bank_link(db: Session, bank: WordBank, word: DictionaryWord, definition: DictionaryDefinition | None = None) -> None:
    if any(link.word_id == word.id for link in bank.word_links):
        return
    next_position = max((link.position for link in bank.word_links), default=-1) + 1
    bank.word_links.append(WordBankWord(word=word, definition=definition, position=next_position))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_local_datetime(value: str, label: str = "Date/time") -> datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise WebFormError(f"{label} is not valid", status_code=400) from error
    if parsed.tzinfo is None:
        zone = app_timezone()
        localized = parsed.replace(tzinfo=zone)
        round_trip = localized.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if round_trip != parsed:
            raise WebFormError(f"{label} falls in a daylight-saving time gap")
        parsed = localized
    return parsed.astimezone(timezone.utc)


def normalize_publish_at(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return parse_local_datetime(value, "Publication date/time")
    if value.tzinfo is None:
        value = value.replace(tzinfo=app_timezone())
    return value.astimezone(timezone.utc)


def require_future_publish_at(value: datetime | str | None) -> datetime | None:
    publish_at = normalize_publish_at(value)
    if publish_at is not None and publish_at <= utcnow():
        raise WebFormError("Do not publish until must be in the future; publish now instead", field="publish_at")
    return publish_at


def schedule_puzzle(db: Session, actor: User, puzzle: Puzzle, value: datetime | str | None) -> None:
    before_state = puzzle_publication_state(puzzle)
    before_time = puzzle.publish_at.isoformat() if puzzle.publish_at else None
    publish_at = require_future_publish_at(value)
    if publish_at is None:
        if before_state != "scheduled":
            return
        metadata = dict(puzzle.puzzle_metadata or {})
        metadata["draft"] = True
        puzzle.puzzle_metadata = metadata
        puzzle.publish_at = None
        puzzle.archived_at = utcnow()
        puzzle.auto_archive_at = None
        audit(db, actor, "puzzle", puzzle.id, "puzzle.schedule_canceled", {
            "state": before_state, "publish_at": before_time,
        }, {"state": "draft", "publish_at": None})
        return
    if before_state not in {"draft", "scheduled"}:
        raise HTTPException(409, "Only a draft or scheduled puzzle can be scheduled")
    metadata = dict(puzzle.puzzle_metadata or {})
    metadata["draft"] = False
    puzzle.puzzle_metadata = metadata
    puzzle.publish_at = publish_at
    puzzle.archived_at = None
    archive_at = utc_datetime(puzzle.auto_archive_at)
    if (archive_at is None and before_state == "draft") or (archive_at is not None and archive_at <= publish_at):
        puzzle.auto_archive_at = default_auto_archive_at(publish_at)
    audit(db, actor, "puzzle", puzzle.id,
          "puzzle.rescheduled" if before_state == "scheduled" else "puzzle.scheduled",
          {"state": before_state, "publish_at": before_time},
          {"state": "scheduled", "publish_at": publish_at.isoformat()})


def publish_puzzle_now(db: Session, actor: User, puzzle: Puzzle) -> None:
    before = {
        "state": puzzle_publication_state(puzzle),
        "publish_at": puzzle.publish_at.isoformat() if puzzle.publish_at else None,
    }
    metadata = dict(puzzle.puzzle_metadata or {})
    if puzzle.source == "manual":
        metadata["manual"] = True
        metadata["manual_published_at"] = utcnow().isoformat()
    metadata["draft"] = False
    puzzle.puzzle_metadata = metadata
    puzzle.publish_at = None
    puzzle.archived_at = None
    archive_at = normalize_publish_at(puzzle.auto_archive_at)
    if archive_at is None or archive_at <= utcnow():
        puzzle.auto_archive_at = default_auto_archive_at()
    audit(db, actor, "puzzle", puzzle.id, "puzzle.published", before, {
        "state": "published", "publish_at": None,
    })
    puzzle_notifications.queue_puzzle_publication(db, puzzle)


def apply_due_auto_archives(db: Session) -> int:
    now = utcnow()
    due_puzzles = db.scalars(
        select(Puzzle).where(
            Puzzle.archived_at.is_(None),
            Puzzle.auto_archive_at.is_not(None),
            Puzzle.auto_archive_at <= now,
            or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= now),
        )
    ).all()
    for puzzle in due_puzzles:
        puzzle.archived_at = now
    if due_puzzles:
        db.commit()
    return len(due_puzzles)


def dictionary_import_source_summary(source: DictionaryImportSource) -> dict:
    return {
        "id": source.id,
        "name": source.name,
        "source_url": source.source_url,
        "source_type": source.source_type,
        "source_label": source.source_label,
        "sync_interval_hours": source.sync_interval_hours,
        "max_items": source.max_items,
        "enabled": source.enabled,
        "has_api_token": bool(source.source_api_token),
        "last_synced_at": source.last_synced_at.isoformat() if source.last_synced_at else None,
        "next_sync_at": source.next_sync_at.isoformat() if source.next_sync_at else None,
        "last_result": source.last_result or {},
        "created_at": source.created_at.isoformat() if source.created_at else None,
    }


def schedule_next_dictionary_import(source: DictionaryImportSource, now: datetime | None = None) -> None:
    base = now or utcnow()
    interval = max(1, min(int(source.sync_interval_hours or 24), 24 * 30))
    source.next_sync_at = base + timedelta(hours=interval)


def run_dictionary_import_source(db: Session, source: DictionaryImportSource, dry_run: bool = False) -> dict:
    now = utcnow()
    try:
        sources = fetch_dictionary_source(source.source_url, source.source_type, source.source_api_token)
        imported_words = parse_imported_words(sources)
        result = import_dictionary_words(
            db,
            imported_words,
            source_label=source.source_label or source.name or source.source_url,
            tag_ids=[],
            dry_run=dry_run,
            max_items=source.max_items,
        )
        result["source_count"] = len(sources)
        result["source_url"] = source.source_url
        result["source_type"] = source.source_type
        result["synced_at"] = now.isoformat()
    except ValueError as error:
        result = {
            "dry_run": dry_run,
            "source_url": source.source_url,
            "source_type": source.source_type,
            "errors": [str(error)],
            "synced_at": now.isoformat(),
        }
    source.last_synced_at = now
    source.last_result = result
    schedule_next_dictionary_import(source, now)
    db.commit()
    return result


def run_due_dictionary_import_sources(db: Session) -> int:
    now = utcnow()
    sources = db.scalars(
        select(DictionaryImportSource).where(
            DictionaryImportSource.enabled == True,  # noqa: E712
            (DictionaryImportSource.next_sync_at.is_(None)) | (DictionaryImportSource.next_sync_at <= now),
        )
    ).all()
    for source in sources:
        run_dictionary_import_source(db, source, dry_run=False)
    return len(sources)


async def auto_archive_loop() -> None:
    while True:
        with SessionLocal() as db:
            apply_due_auto_archives(db)
        await asyncio.sleep(60)


async def dictionary_import_source_loop() -> None:
    while True:
        with SessionLocal() as db:
            run_due_dictionary_import_sources(db)
        await asyncio.sleep(DICTIONARY_SYNC_CHECK_SECONDS)


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_api_token() -> str:
    return f"pzy_{secrets.token_urlsafe(32)}"


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PASSWORD_ITERATIONS)
    return f"{PASSWORD_SCHEME}${PASSWORD_ITERATIONS}${salt}${derived.hex()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        scheme, iterations_text, salt, digest = stored_hash.split("$", 3)
        if scheme != PASSWORD_SCHEME:
            return False
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iterations_text))
        return hmac.compare_digest(derived.hex(), digest)
    except (TypeError, ValueError):
        return False


def password_error(password: str) -> str:
    if len(password) < 10:
        return "Use at least 10 characters."
    if password.lower() == password or password.upper() == password:
        return "Use a mix of uppercase and lowercase letters."
    if not any(char.isdigit() for char in password):
        return "Add at least one number."
    return ""


def puzzle_password_key(request: Request, puzzle: Puzzle) -> tuple[str, str]:
    client = request.client.host if request.client else "unknown"
    user_id = getattr(request.state, "puzzary_user_id", None) or request.session.get("user_id", "guest")
    return puzzle.id, f"{client}:{user_id}"


def puzzle_unlock_fingerprint(puzzle: Puzzle) -> str:
    return hash_secret(puzzle.access_password_hash or "")


def remember_puzzle_unlock(request: Request, puzzle: Puzzle) -> None:
    unlocks = dict(request.session.get("puzzle_unlocks", {}))
    if len(unlocks) >= 100 and puzzle.id not in unlocks:
        unlocks.pop(next(iter(unlocks)))
    unlocks[puzzle.id] = puzzle_unlock_fingerprint(puzzle)
    request.session["puzzle_unlocks"] = unlocks


def puzzle_access_granted(request: Request, puzzle: Puzzle, password: str = "") -> bool:
    if not puzzle.access_password_hash:
        return True
    unlocks = request.session.get("puzzle_unlocks", {})
    if isinstance(unlocks, dict) and hmac.compare_digest(
        str(unlocks.get(puzzle.id, "")), puzzle_unlock_fingerprint(puzzle)
    ):
        return True
    supplied = password or request.headers.get("x-puzzle-password", "")
    if supplied and verify_password(supplied, puzzle.access_password_hash):
        remember_puzzle_unlock(request, puzzle)
        with PUZZLE_PASSWORD_ATTEMPT_LOCK:
            PUZZLE_PASSWORD_ATTEMPTS.pop(puzzle_password_key(request, puzzle), None)
        return True
    return False


def require_puzzle_access(request: Request, puzzle: Puzzle, password: str = "") -> None:
    if puzzle_access_granted(request, puzzle, password):
        return
    key = puzzle_password_key(request, puzzle)
    now = time.monotonic()
    with PUZZLE_PASSWORD_ATTEMPT_LOCK:
        attempts = PUZZLE_PASSWORD_ATTEMPTS.setdefault(key, deque())
        while attempts and now - attempts[0] >= PUZZLE_PASSWORD_ATTEMPT_WINDOW:
            attempts.popleft()
        if len(attempts) >= PUZZLE_PASSWORD_ATTEMPT_LIMIT:
            retry = max(1, int(PUZZLE_PASSWORD_ATTEMPT_WINDOW - (now - attempts[0])))
            raise HTTPException(429, "Too many incorrect puzzle password attempts. Try again shortly.", headers={"Retry-After": str(retry)})
        if password or request.headers.get("x-puzzle-password", ""):
            attempts.append(now)
    raise HTTPException(423, "Puzzle access password required or incorrect")


def update_puzzle_access_password(puzzle: Puzzle, password: str = "", remove: bool = False) -> None:
    if password and remove:
        raise ValueError("Enter a new puzzle password or remove the existing password, not both")
    if password:
        error = password_error(password)
        if error:
            raise ValueError(error)
        puzzle.access_password_hash = hash_password(password)
    elif remove:
        puzzle.access_password_hash = None
    if password or remove:
        with PUZZLE_PASSWORD_ATTEMPT_LOCK:
            for key in [key for key in PUZZLE_PASSWORD_ATTEMPTS if key[0] == puzzle.id]:
                PUZZLE_PASSWORD_ATTEMPTS.pop(key, None)


def request_puzzle(request: Request, db: Session) -> Puzzle | None:
    puzzle_id = request.path_params.get("puzzle_id")
    if puzzle_id:
        return db.get(Puzzle, puzzle_id)
    group_id = request.path_params.get("group_id")
    if group_id:
        from app.models import GroupSolve
        group = db.get(GroupSolve, group_id)
        return db.get(Puzzle, group.puzzle_id) if group else None
    return None


GUEST_LINK_ACTIVE_MINUTES = 20


def puzzle_guest_link_eligible(puzzle: Puzzle | None) -> bool:
    if puzzle is None or puzzle.archived_at is not None:
        return False
    if puzzle.auto_archive_at is not None and (puzzle.auto_archive_at.replace(tzinfo=timezone.utc) if puzzle.auto_archive_at.tzinfo is None else puzzle.auto_archive_at) <= utcnow():
        return False
    return puzzle_is_published(puzzle)


def guest_link_is_valid(link: PuzzleGuestLink, puzzle: Puzzle | None = None) -> bool:
    if link.revoked_at is not None:
        return False
    if link.expires_at is not None and (link.expires_at.replace(tzinfo=timezone.utc) if link.expires_at.tzinfo is None else link.expires_at) <= utcnow():
        return False
    return puzzle_guest_link_eligible(puzzle or link.puzzle)


templates.env.globals["guest_link_is_valid"] = guest_link_is_valid


def guest_link_from_token(db: Session, token: str, for_update: bool = False) -> PuzzleGuestLink | None:
    statement = select(PuzzleGuestLink).where(PuzzleGuestLink.token_hash == hash_secret(token))
    if for_update:
        statement = statement.with_for_update()
    return db.scalar(statement)


def guest_link_user_for_puzzle(
    request: Request,
    db: Session,
    puzzle_id: str,
    require_group_solve: bool = False,
):
    sessions = request.session.get("puzzle_guest_links", {})
    raw_token = sessions.get(puzzle_id, "") if isinstance(sessions, dict) else ""
    if not raw_token:
        return None
    guest_session = db.scalar(select(PuzzleGuestSession).where(
        PuzzleGuestSession.token_hash == hash_secret(raw_token),
        PuzzleGuestSession.revoked_at.is_(None),
    ))
    if guest_session is None:
        return None
    link = db.get(PuzzleGuestLink, guest_session.link_id)
    puzzle = db.get(Puzzle, puzzle_id)
    if link is None or link.puzzle_id != puzzle_id or not guest_link_is_valid(link, puzzle):
        return None
    if require_group_solve and not link.allow_group_solve:
        return None
    guest_session.last_seen_at = utcnow()
    db.commit()
    permissions = {"library.view", "puzzles.play"}
    if link.allow_group_solve:
        permissions.add("groups.join")
    return SimpleNamespace(
        id=-(1_000_000 + guest_session.id),
        display_name=guest_session.display_name,
        is_admin=False,
        is_guest=True,
        is_guest_link=True,
        guest_permissions=permissions,
        guest_session=guest_session,
        guest_link=link,
        can=lambda permission: permission in permissions,
    )


def current_play_revision(db, puzzle):
    number = db.info.get("puzzle_play_revision")
    return number if number is not None else revisions.ensure_head(db, puzzle)


def set_request_play_revision(db, puzzle, request):
    db.info["puzzle_play_revision"] = revisions.select_play_revision(
        db, puzzle, request.headers.get("X-Puzzary-Play-Version"), request.headers.get("X-Puzzary-Puzzle-Revision"),
    )


def progress_record_for_user(db: Session, puzzle: Puzzle, user, create: bool = False):
    revision = current_play_revision(db, puzzle) if create else None
    if getattr(user, "is_guest_link", False):
        session = user.guest_session
        if create:
            session.revision_number = revision
        return session
    progress = db.scalar(select(PuzzleProgress).where(PuzzleProgress.puzzle_id == puzzle.id, PuzzleProgress.user_id == user.id))
    if progress is None and create:
        progress = PuzzleProgress(puzzle_id=puzzle.id, user_id=user.id, progress_payload={})
        db.add(progress)
    if create:
        progress.revision_number = revision
    return progress


def series_entry_available(entry: PuzzleSeriesEntry) -> bool:
    puzzle = entry.puzzle
    if puzzle is None or not puzzle_is_published(puzzle):
        return False
    archive_at = puzzle.auto_archive_at
    if archive_at is not None and archive_at.tzinfo is None:
        archive_at = archive_at.replace(tzinfo=timezone.utc)
    return archive_at is None or utcnow() < archive_at


def puzzle_progress_complete(db: Session, puzzle: Puzzle, user) -> bool:
    if getattr(user, "is_guest_link", False) and user.guest_link.puzzle_id != puzzle.id:
        return False
    progress = progress_record_for_user(db, puzzle, user)
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if plugin is not None and progress is not None:
        found, total = plugin.progress_counter(progress.progress_payload or {}, puzzle.solution_payload)
        if total > 0 and found >= total:
            return True
    if getattr(user, "is_guest", False):
        return False
    return db.scalar(select(PuzzleAttempt.id).where(
        PuzzleAttempt.puzzle_id == puzzle.id,
        PuzzleAttempt.user_id == user.id,
        PuzzleAttempt.play_version == puzzle.play_version,
        PuzzleAttempt.is_correct == True,  # noqa: E712
    ).limit(1)) is not None


def group_puzzle_complete(db: Session, group, puzzle: Puzzle) -> bool:
    if not revisions.group_revision_compatible(db, group, puzzle):
        return False
    state = group.state if group.puzzle_id == puzzle.id else (group.puzzle_states or {}).get(puzzle.id)
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if state is None or plugin is None:
        return False
    from app.group_teams import progress_state
    from app.groups import collaboration_context

    found, total = plugin.progress_counter(progress_state(state, collaboration_context(db, group)), puzzle.solution_payload)
    return total > 0 and found >= total


def series_admin_bypass(user, series: PuzzleSeries) -> bool:
    return not getattr(user, "is_guest", False) and (
        user.can("puzzles.metadata.any")
        or (series.created_by_id == user.id and user.can("puzzles.metadata.own"))
    )


def puzzle_series_contexts(db: Session, puzzle: Puzzle, user, group=None) -> list[dict]:
    memberships = db.scalars(select(PuzzleSeriesEntry).where(PuzzleSeriesEntry.puzzle_id == puzzle.id)).all()
    contexts = []
    for membership in memberships:
        series = membership.series
        if series.archived_at is not None:
            continue
        ordered = sorted(series.entries, key=lambda item: (item.position, item.id))
        active = [entry for entry in ordered if series_entry_available(entry)]
        completed_by_id = {}
        for entry in active:
            shared = group is not None and series.group_progression == "shared"
            completed_by_id[entry.id] = group_puzzle_complete(db, group, entry.puzzle) if shared else puzzle_progress_complete(db, entry.puzzle, user)
        previous_complete = True
        stages = []
        for entry in ordered:
            available = entry in active
            scheduled = entry.puzzle is not None and puzzle_is_scheduled(entry.puzzle)
            unlocked = series_admin_bypass(user, series) or (available and (not series.require_previous or previous_complete))
            completed = bool(completed_by_id.get(entry.id))
            stages.append({
                "entry": entry,
                "puzzle": entry.puzzle,
                "available": available,
                "scheduled": scheduled,
                "unlocked": unlocked,
                "completed": completed,
                "current": entry.puzzle_id == puzzle.id,
            })
            if series.require_previous and (available or scheduled):
                previous_complete = previous_complete and available and completed
        current = next((stage for stage in stages if stage["current"]), None)
        contexts.append({
            "series": series,
            "stages": stages,
            "current": current,
            "current_number": next((index + 1 for index, stage in enumerate(stages) if stage["current"]), 0),
            "total": len(stages),
        })
    return contexts


def require_series_access(db: Session, puzzle: Puzzle, user, group=None) -> list[dict]:
    contexts = puzzle_series_contexts(db, puzzle, user, group)
    locked = next((context for context in contexts if context["current"] and not context["current"]["unlocked"]), None)
    if locked is not None:
        prior = next((stage for stage in reversed(locked["stages"][:locked["current_number"] - 1]) if stage["available"]), None)
        title = prior["puzzle"].title if prior is not None else "the previous puzzle"
        raise HTTPException(423, f'Complete "{title}" to unlock this series stage')
    return contexts


def series_group_for_request(request: Request, db: Session, puzzle: Puzzle | None):
    group_id = request.path_params.get("group_id") or request.query_params.get("group", "")
    if not group_id or puzzle is None:
        return None
    from app.models import GroupSolve
    group = db.get(GroupSolve, group_id)
    return group if group is not None and group.puzzle_id == puzzle.id else None


def require_web_series_puzzle(request: Request, db: Session, user, puzzle_id: str) -> Puzzle:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    require_puzzle_access(request, puzzle)
    require_series_access(db, puzzle, user, series_group_for_request(request, db, puzzle))
    return puzzle


def issue_password_setup_token(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    user.reset_token_hash = hash_secret(token)
    user.reset_token_expires_at = utcnow() + timedelta(hours=RESET_TOKEN_TTL_HOURS)
    user.must_change_password = True
    user.session_version = (user.session_version or 1) + 1
    db.commit()
    return token


def issue_api_token(db: Session, user: User) -> str:
    token = new_api_token()
    user.api_token_hash = hash_secret(token)
    user.api_token_prefix = token[:10]
    user.api_token_last_used_at = None
    db.commit()
    return token


def api_token_from_request(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return request.headers.get("x-puzzary-api-token", "").strip()


def setup_url(token: str, db: Session | None = None) -> str:
    return f"{app_base_url(db)}/password/setup#token={token}"


def registration_invite_url(token: str, db: Session) -> str:
    return f"{app_base_url(db)}/register/invite#token={token}"


def write_bootstrap_setup_link(user: User, token: str) -> None:
    path = UPLOAD_DIR.parent / "bootstrap-admin-setup.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "Puzzary initial admin setup\n"
        f"Account: {user.display_name}\n"
        f"Setup link: {setup_url(token)}\n"
        f"Expires: {user.reset_token_expires_at}\n"
    )
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(content)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    logging.getLogger("puzzary.bootstrap").warning(
        "The first administrator needs a password. Read the one-time setup link from %s.",
        path,
    )


def clear_bootstrap_setup_link() -> None:
    path = UPLOAD_DIR.parent / "bootstrap-admin-setup.txt"
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def bootstrap_admin_pending(db: Session) -> bool:
    return db.scalar(
        select(User.id).where(
            User.is_admin == True,  # noqa: E712
            User.is_active == True,  # noqa: E712
            User.password_hash.is_(None),
        ).limit(1)
    ) is not None


def login_rate_key(request: Request, username: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}:{username.strip().lower()}"


def login_limited(request: Request, username: str) -> bool:
    key = login_rate_key(request, username)
    now = time.time()
    attempts = [stamp for stamp in LOGIN_ATTEMPTS.get(key, []) if now - stamp < LOGIN_RATE_LIMIT_WINDOW]
    LOGIN_ATTEMPTS[key] = attempts
    return len(attempts) >= LOGIN_RATE_LIMIT_MAX


def record_login_failure(request: Request, username: str) -> None:
    key = login_rate_key(request, username)
    LOGIN_ATTEMPTS.setdefault(key, []).append(time.time())


def clear_login_failures(request: Request, username: str) -> None:
    LOGIN_ATTEMPTS.pop(login_rate_key(request, username), None)


def registration_rate_key(request: Request, kind: str, identity: str = "") -> str:
    host = request.client.host if request.client else "unknown"
    identity_hash = hash_secret(normalized_identity(identity))[:20] if identity else ""
    return f"{kind}:{host}:{identity_hash}"


def consume_registration_attempt(
    request: Request,
    kind: str,
    identity: str,
    window: int,
    maximum: int,
) -> int:
    key = registration_rate_key(request, kind, identity)
    now = time.monotonic()
    with REGISTRATION_ATTEMPT_LOCK:
        attempts = REGISTRATION_ATTEMPTS.setdefault(key, deque())
        while attempts and now - attempts[0] >= window:
            attempts.popleft()
        if len(attempts) >= maximum:
            return max(1, int(window - (now - attempts[0])))
        attempts.append(now)
    return 0


def registration_csrf_token(request: Request) -> str:
    token = str(request.session.get("registration_csrf", ""))
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["registration_csrf"] = token
    return token


def require_registration_csrf(request: Request, token: str, *, rotate: bool = True) -> None:
    expected = str(request.session.get("registration_csrf", ""))
    if not expected or not token or not hmac.compare_digest(expected, token):
        raise WebFormError("Registration form expired. Reload the page and try again.", status_code=403)
    if rotate:
        request.session["registration_csrf"] = secrets.token_urlsafe(32)


def registration_form_context(request: Request, db: Session, **values) -> dict:
    return {
        "request": request,
        "current_user": current_user(request, db),
        "csrf_token": registration_csrf_token(request),
        "verification_hours": registration_verification_hours(db),
        "verification_required": registration_verification_required(db),
        "error": "",
        "submitted": False,
        "display_name": "",
        "email": "",
        **values,
    }


def registration_display_name(display_name: str) -> str:
    clean_name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", display_name)).strip()
    if len(clean_name) < 2 or len(clean_name) > 80 or any(ord(character) < 32 for character in clean_name):
        raise ValueError("Display name must be between 2 and 80 readable characters.")
    return clean_name


def validate_registration_password(password: str) -> None:
    if len(password) > 256:
        raise ValueError("Password is too long.")
    error = password_error(password)
    if error:
        raise ValueError(error)


def validate_registration_input(display_name: str, email: str, password: str) -> tuple[str, str]:
    clean_name = registration_display_name(display_name)
    clean_email = validate_mailbox(email)
    validate_registration_password(password)
    return clean_name, clean_email


def password_recovery_available(db: Session) -> bool:
    return registration_mail_ready(db) and registration_public_url_safe(db)


def password_recovery_eligible(db: Session, user: User | None) -> bool:
    return bool(
        user and user.is_active and user.password_hash and user.email and user.email_normalized
        and user.email_verified_at and (oidc_login_mode(db) != "oidc" or user.is_admin)
    )


def password_recovery_binding(user: User) -> str:
    return hash_secret(json.dumps([user.email_normalized, user.password_hash, user.session_version]))


def password_recovery_matches(db: Session, user: User | None, record: PasswordRecoveryToken | None,
                              token_hash: str, now: datetime) -> bool:
    return bool(
        record and password_recovery_eligible(db, user)
        and hmac.compare_digest(record.token_hash, token_hash)
        and as_utc(record.expires_at) > now
        and hmac.compare_digest(record.account_binding, password_recovery_binding(user))
    )


def deliver_password_recovery(user_id: int, token: str) -> None:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        record = db.get(PasswordRecoveryToken, user_id)
        if not password_recovery_available(db) or not password_recovery_matches(db, user, record, hash_secret(token), utcnow()):
            return
        try:
            settings = registration_mail_settings(db, include_password=True)
            message = EmailMessage()
            message["Subject"] = f"Reset your {app_setting(db, 'instance_name', 'Puzzary')} password"
            message["From"] = settings["from_address"]
            message["To"] = user.email
            link = f"{app_base_url(db)}/password/recover/reset#token={quote(token)}"
            message.set_content(
                f"Open this one-time link to choose a new password:\n\n{link}\n\n"
                f"The link expires in {PASSWORD_RECOVERY_MINUTES} minutes. "
                "If you did not request a reset, you can ignore this email.\n"
            )
            deliver_registration_message(settings, message)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning("Password recovery email failed for user %s (%s)",
                                               user_id, type(error).__name__)


def queue_password_recovery(request: Request, db: Session, tasks: BackgroundTasks, email: str) -> None:
    if not password_recovery_available(db):
        return
    if consume_registration_attempt(request, "password-recovery-ip", "", window=900, maximum=12):
        return
    try:
        address = validate_mailbox(email)
    except ValueError:
        return
    user = db.scalar(select(User).where(User.email_normalized == address).with_for_update())
    if not password_recovery_eligible(db, user):
        return
    now = utcnow()
    record = db.get(PasswordRecoveryToken, user.id)
    if record is not None and as_utc(record.issued_at) > now - timedelta(minutes=1):
        return
    token = secrets.token_urlsafe(32)
    if record is None:
        record = PasswordRecoveryToken(user_id=user.id)
        db.add(record)
    record.token_hash = hash_secret(token)
    record.account_binding = password_recovery_binding(user)
    record.issued_at = now
    record.expires_at = now + timedelta(minutes=PASSWORD_RECOVERY_MINUTES)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return
    tasks.add_task(deliver_password_recovery, user.id, token)


def complete_password_recovery(request: Request, db: Session, token: str, password: str) -> None:
    invalid = WebFormError(PASSWORD_RECOVERY_INVALID, status_code=400)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise invalid
    if consume_registration_attempt(request, "password-recovery-confirm", "", window=60, maximum=20):
        raise WebFormError("Too many attempts. Wait a moment and try again.", status_code=429)
    token_hash = hash_secret(token)
    user = db.scalar(select(User).join(PasswordRecoveryToken, PasswordRecoveryToken.user_id == User.id)
                     .where(PasswordRecoveryToken.token_hash == token_hash).with_for_update(of=User))
    if user is None:
        raise invalid
    record = db.get(PasswordRecoveryToken, user.id, populate_existing=True)
    if not password_recovery_matches(db, user, record, token_hash, utcnow()):
        raise invalid
    try:
        validate_registration_password(password)
    except ValueError as error:
        raise WebFormError(str(error), field="password") from error
    consumed = db.execute(delete(PasswordRecoveryToken).where(
        PasswordRecoveryToken.user_id == user.id, PasswordRecoveryToken.token_hash == token_hash,
    ))
    if consumed.rowcount != 1:
        db.rollback()
        raise invalid
    user.password_hash = hash_password(password)
    user.must_change_password = False
    user.reset_token_hash = None
    user.reset_token_expires_at = None
    user.session_version = (user.session_version or 1) + 1
    audit(db, user, "user", user.id, "password.recovered", {}, {})
    db.commit()


def issue_registration_verification(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    user.email_verification_token_hash = hash_secret(token)
    user.email_verification_expires_at = utcnow() + timedelta(hours=registration_verification_hours(db))
    user.email_verification_sent_at = utcnow()
    return token


def request_public_registration(
    request: Request,
    db: Session,
    display_name: str,
    email: str,
    password: str,
) -> None:
    if not public_registration_available(db):
        raise HTTPException(403, "Public registration is disabled.")
    ip_retry = consume_registration_attempt(
        request,
        "create-ip",
        "",
        REGISTRATION_RATE_LIMIT_WINDOW,
        REGISTRATION_IP_RATE_LIMIT_MAX,
    )
    identity_retry = consume_registration_attempt(
        request,
        "create-identity",
        email,
        REGISTRATION_RATE_LIMIT_WINDOW,
        REGISTRATION_RATE_LIMIT_MAX,
    )
    retry = max(ip_retry, identity_retry)
    if retry:
        raise HTTPException(429, "Too many registration attempts. Try again later.", headers={"Retry-After": str(retry)})
    clean_name, clean_email = validate_registration_input(display_name, email, password)
    name_identity = normalized_identity(clean_name)
    existing = db.scalar(select(User.id).where(
        (User.display_name_normalized == name_identity)
        | (User.email_normalized == clean_email)
        | (User.display_name == clean_name)
        | (User.email == clean_email)
    ))
    if existing is not None:
        return
    role = registration_default_role(db)
    now = utcnow()
    verification_required = registration_verification_required(db)
    user = User(
        display_name=clean_name,
        display_name_normalized=name_identity,
        email=clean_email,
        email_normalized=clean_email,
        password_hash=hash_password(password),
        is_admin=False,
        is_active=not verification_required,
        permissions_initialized=True,
        permission_overrides={},
        roles=[role],
        registration_source="self",
        registration_created_at=now,
    )
    token = issue_registration_verification(db, user) if verification_required else ""
    try:
        db.add(user)
        db.flush()
        audit(db, user, "user", user.id, "registration.created", {}, {"role_id": role.id})
        if verification_required:
            send_registration_verification(db, user, token)
            audit(db, user, "user", user.id, "registration.email_sent", {}, {})
        else:
            audit(db, user, "user", user.id, "registration.activated", {}, {})
        db.commit()
    except IntegrityError:
        db.rollback()
    except Exception:
        db.rollback()
        logging.getLogger("puzzary.registration").exception("Could not deliver a public registration verification email.")


def resend_registration_verification(request: Request, db: Session, email: str) -> None:
    if not public_registration_available(db):
        raise HTTPException(403, "Public registration is disabled.")
    if not registration_verification_required(db):
        return
    try:
        clean_email = validate_mailbox(email)
    except ValueError:
        clean_email = normalized_identity(email)[:255]
    ip_retry = consume_registration_attempt(
        request,
        "resend-ip",
        "",
        REGISTRATION_RESEND_WINDOW,
        REGISTRATION_IP_RATE_LIMIT_MAX,
    )
    identity_retry = consume_registration_attempt(
        request,
        "resend-identity",
        clean_email,
        REGISTRATION_RESEND_WINDOW,
        REGISTRATION_RESEND_MAX,
    )
    retry = max(ip_retry, identity_retry)
    if retry:
        raise HTTPException(429, "Too many verification requests. Try again later.", headers={"Retry-After": str(retry)})
    user = db.scalar(select(User).where(
        User.email_normalized == clean_email,
        User.registration_source == "self",
        User.is_active == False,  # noqa: E712
        User.email_verified_at.is_(None),
    ))
    if user is None:
        return
    sent_at = as_utc(user.email_verification_sent_at) if user.email_verification_sent_at else None
    if sent_at and (utcnow() - sent_at).total_seconds() < REGISTRATION_RESEND_MIN_SECONDS:
        return
    token = issue_registration_verification(db, user)
    try:
        send_registration_verification(db, user, token)
        audit(db, user, "user", user.id, "registration.email_resent", {}, {})
        db.commit()
    except Exception:
        db.rollback()
        logging.getLogger("puzzary.registration").exception("Could not resend a registration verification email.")


def find_login_user(db: Session, username: str) -> User | None:
    normalized = username.strip()
    if not normalized:
        return None
    identity = normalized_identity(normalized)
    display_name_user = db.scalar(
        select(User).where(
            (User.display_name == normalized)
            | (User.display_name_normalized == identity)
        )
    )
    if display_name_user is not None:
        return display_name_user
    return db.scalar(select(User).where(User.email_normalized == identity))


def api_user_from_token(request: Request, db: Session) -> User | None:
    token = api_token_from_request(request)
    if not token:
        return None
    user = db.scalar(select(User).where(User.api_token_hash == hash_secret(token), User.is_active == True))  # noqa: E712
    if user is not None:
        user.api_token_last_used_at = utcnow()
        db.commit()
        request.state.puzzary_api_authenticated = True
    return user


def require_api_user(request: Request, db: Session) -> User:
    user = api_user_from_token(request, db) or current_user(request, db)
    if user is None:
        puzzle = request_puzzle(request, db)
        user = guest_link_user_for_puzzle(request, db, puzzle.id) if puzzle is not None else None
        if user is None:
            raise HTTPException(status_code=401, detail="API token required")
        require_puzzle_access(request, puzzle)
        authorize_request(request, db, user)
        require_series_access(db, puzzle, user, series_group_for_request(request, db, puzzle))
        return user
    request.state.puzzary_user_id = user.id
    revisions.set_context(db, user.id, request.headers.get("X-Puzzary-Change-Note"))
    authorize_request(request, db, user)
    route_name = getattr(request.scope.get("route"), "name", "")
    puzzle = request_puzzle(request, db)
    management_bypass = puzzle is not None and route_name in {"api_update_manual_puzzle", "api_export_puzzle"} and can_owned(
        user, "puzzles", "metadata", puzzle.created_by_id
    )
    if route_name in {"api_puzzle_revisions", "api_puzzle_revision_preview", "api_restore_puzzle_revision"}:
        return user  # Scoped edit permission was checked by authorize_request.
    if puzzle is not None and not management_bypass:
        require_puzzle_access(request, puzzle)
        require_series_access(db, puzzle, user, series_group_for_request(request, db, puzzle))
    return user


def normalized_identity(value: str) -> str:
    return unicodedata.normalize("NFKC", value.strip()).casefold()


def normalized_email(value: str) -> str | None:
    email = normalized_identity(value)
    return email or None


def create_user_record(
    db: Session,
    display_name: str,
    email: str = "",
    is_admin: bool = False,
    password: str = "",
    *,
    invited: bool = False,
) -> tuple[User, str | None]:
    clean_name = display_name.strip()
    invite_source = PENDING_INVITE_SOURCE
    if invited:
        if clean_name:
            try:
                clean_name = registration_display_name(clean_name)
            except ValueError as error:
                raise WebFormError(str(error), field="display_name") from error
        else:
            invite_source = OPEN_NAME_INVITE_SOURCE
            clean_name = f"Pending invitation {uuid.uuid4().hex}"
        if email.strip():
            try:
                email = validate_mailbox(email)
            except ValueError as error:
                raise WebFormError(str(error), field="email") from error
    if not clean_name:
        raise WebFormError("Display name is required", field="display_name", status_code=400)
    clean_name_identity = normalized_identity(clean_name)
    if db.scalar(select(User).where(
        (User.display_name == clean_name) | (User.display_name_normalized == clean_name_identity)
    )):
        raise WebFormError("That display name is already in use", field="display_name", status_code=400)
    clean_email = normalized_email(email)
    if clean_email and db.scalar(select(User).where(
        (User.email == clean_email) | (User.email_normalized == clean_email)
    )):
        raise WebFormError("That email is already in use", field="email", status_code=400)
    if password.strip() and (error := password_error(password)):
        raise WebFormError(error, field="password", status_code=400)
    user = User(
        display_name=clean_name,
        display_name_normalized=clean_name_identity,
        email=clean_email,
        email_normalized=clean_email,
        email_verified_at=utcnow() if clean_email and not invited else None,
        registration_source=invite_source if invited else "admin",
        is_admin=is_admin,
        is_active=not invited,
    )
    from app.models import PermissionRole
    role = db.scalar(select(PermissionRole).where(PermissionRole.name == ('Admin' if is_admin else 'Player')))
    if role is None:
        initialize_permissions(db)
        role = db.scalar(select(PermissionRole).where(PermissionRole.name == ('Admin' if is_admin else 'Player')))
    user.roles = [role]
    user.permissions_initialized = True
    db.add(user)
    db.flush()
    setup_token = None
    if password.strip():
        user.password_hash = hash_password(password)
        user.must_change_password = True
    else:
        setup_token = issue_password_setup_token(db, user)
        db.refresh(user)
        return user, setup_token
    db.commit()
    db.refresh(user)
    return user, setup_token


def ensure_admin_user(db: Session) -> None:
    admin_user = db.scalar(
        select(User).where(User.is_admin == True, User.is_active == True).order_by(User.created_at, User.id)  # noqa: E712
    )
    if admin_user is None:
        admin_user = db.scalar(select(User).where(User.is_admin == True).order_by(User.created_at, User.id))  # noqa: E712
    if admin_user is None:
        admin_user = db.scalar(select(User).where(
            User.registration_source.is_distinct_from(DELETED_USER_SOURCE),
        ).order_by(User.created_at, User.id))
    if admin_user is None:
        display_name = os.getenv("PUZZARY_BOOTSTRAP_ADMIN_NAME", "admin").strip() or "admin"
        admin_user = User(
            display_name=display_name,
            display_name_normalized=normalized_identity(display_name),
            registration_source="bootstrap",
            is_admin=True,
            is_active=True,
        )
        db.add(admin_user)
        db.flush()
    else:
        admin_user.is_admin = True
        admin_user.is_active = True
        if not admin_user.display_name_normalized:
            admin_user.display_name_normalized = normalized_identity(admin_user.display_name)
        if admin_user.email and not admin_user.email_normalized:
            admin_user.email_normalized = normalized_email(admin_user.email)
    if admin_user.password_hash:
        db.commit()
        clear_bootstrap_setup_link()
        return
    token_missing_or_expired = (
        not admin_user.reset_token_hash
        or not admin_user.reset_token_expires_at
        or as_utc(admin_user.reset_token_expires_at) <= utcnow()
    )
    if token_missing_or_expired:
        token = issue_password_setup_token(db, admin_user)
        write_bootstrap_setup_link(admin_user, token)
        return
    db.commit()


def seed_word_banks(db: Session) -> None:
    existing = set(db.scalars(select(WordBank.slug)).all())
    dictionaries = db.scalars(select(PuzzleDictionary).order_by(PuzzleDictionary.name)).all()
    for dictionary in dictionaries:
        if dictionary.slug in existing:
            continue
        db.add(
            bank := WordBank(
                name=dictionary.name,
                slug=dictionary.slug,
                description=dictionary.description,
                payload={"words": dictionary.words},
            )
        )
        sync_word_bank_words(db, bank, dictionary.words)
        existing.add(dictionary.slug)

    for slug, words in THEMES.items():
        if slug in existing:
            continue
        db.add(
            bank := WordBank(
                name=slug.replace("_", " ").title(),
                slug=slug,
                description="Seeded from the original Puzzary word list.",
                payload={"words": words},
            )
        )
        sync_word_bank_words(db, bank, words)
        existing.add(slug)
    for bank in db.scalars(select(WordBank)).all():
        if not bank.word_links:
            sync_word_bank_words(db, bank, word_bank_words(bank))
    db.commit()


def seed_word_definitions(db: Session) -> None:
    changed = False
    for word in db.scalars(select(DictionaryWord).order_by(DictionaryWord.word)).all():
        if word.clue.strip() and not word.definitions:
            definition = DictionaryDefinition(
                definition=word.clue.strip(),
                part_of_speech=word.part_of_speech,
                position=0,
                source="legacy_clue",
            )
            definition.tags = definition_tags_from_form(db, [], word.part_of_speech, word.clue)
            word.definitions.append(definition)
            changed = True
    if changed:
        db.commit()


def ensure_definition_from_clue(db: Session, word: DictionaryWord) -> None:
    if word.clue.strip() and not word.definitions:
        definition = DictionaryDefinition(
            definition=word.clue.strip(),
            part_of_speech=word.part_of_speech,
            position=0,
            source="word_clue",
        )
        definition.tags = definition_tags_from_form(db, [], word.part_of_speech, word.clue)
        word.definitions.append(definition)


def word_bank_options(db: Session, include_archived: bool = False) -> list[WordBank]:
    statement = select(WordBank)
    if not include_archived:
        statement = statement.where(WordBank.archived_at.is_(None))
    return db.scalars(statement.order_by(WordBank.name)).all()


def word_bank_for_slug(db: Session, slug: str) -> WordBank | None:
    return db.scalar(select(WordBank).where(WordBank.slug == slug, WordBank.archived_at.is_(None)))


def word_banks_for_slugs(db: Session, slugs: list[str]) -> list[WordBank]:
    normalized = [slug.strip() for slug in slugs if slug.strip()]
    if not normalized:
        return []
    if "__all__" in normalized:
        return word_bank_options(db)
    banks = db.scalars(
        select(WordBank).where(WordBank.slug.in_(normalized), WordBank.archived_at.is_(None))
    ).all()
    by_slug = {bank.slug: bank for bank in banks}
    return [by_slug[slug] for slug in normalized if slug in by_slug]


def word_banks_for_ids(db: Session, bank_ids: list[int]) -> list[WordBank]:
    cleaned = [int(bank_id) for bank_id in bank_ids if int(bank_id) >= 0]
    if not cleaned:
        return []
    if 0 in cleaned:
        return word_bank_options(db)
    banks = db.scalars(
        select(WordBank).where(WordBank.id.in_(cleaned), WordBank.archived_at.is_(None))
    ).all()
    by_id = {bank.id: bank for bank in banks}
    return [by_id[bank_id] for bank_id in cleaned if bank_id in by_id]


def combined_word_bank_entries(db: Session, banks: list[WordBank], excluded_tag_ids: set[int] | None = None) -> list[dict]:
    entries = []
    seen = set()
    dictionary_words = db.scalars(dictionary_statement()).all() if any(word_bank_mode(bank) == "automatic" for bank in banks) else None
    for bank in banks:
        for entry in word_bank_entries(db, bank, excluded_tag_ids, dictionary_words):
            word = entry.get("word") if isinstance(entry, dict) else None
            definition = entry.get("definition") if isinstance(entry, dict) else None
            key = (getattr(word, "id", None), getattr(definition, "id", None) if definition is not None else None)
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
    return entries


def word_bank_source_theme(banks: list[WordBank], fallback: str = "") -> str:
    if len(banks) == 1:
        return banks[0].slug
    if len(banks) > 1:
        return "all_word_banks"
    return fallback


def tags_for_ids(db: Session, tag_ids: list[int]) -> list[PuzzleTag]:
    if not tag_ids:
        return []
    return db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(tag_ids))).all()


def normalize_tag_type(value: str) -> str:
    return value.strip() or "General"


def typed_tag_slug(tag_type: str, name: str) -> str:
    normalized_type = normalize_tag_type(tag_type)
    if normalized_type == "General":
        return slugify(name)
    return slugify(f"{normalized_type} {name}")


def get_or_create_tag(db: Session, tag_type: str, name: str) -> PuzzleTag | None:
    tag_name = name.strip()
    if not tag_name:
        return None
    normalized_type = normalize_tag_type(tag_type)
    existing = db.scalar(
        select(PuzzleTag).where(
            PuzzleTag.tag_type == normalized_type,
            PuzzleTag.name == tag_name,
        )
    )
    if existing is not None:
        return existing
    tag = PuzzleTag(
        name=tag_name,
        tag_type=normalized_type,
        slug=unique_slug(db, PuzzleTag, typed_tag_slug(normalized_type, tag_name)),
    )
    db.add(tag)
    db.flush()
    return tag


def definition_tags_from_form(
    db: Session,
    tag_ids: list[int],
    part_of_speech_tag: str = "",
    clue_tag: str = "",
) -> list[PuzzleTag]:
    tags = tags_for_ids(db, tag_ids)
    existing_ids = {tag.id for tag in tags}
    for tag_type, value in (("Part of Speech", part_of_speech_tag),):
        tag = get_or_create_tag(db, tag_type, value)
        if tag is not None and tag.id not in existing_ids:
            tags.append(tag)
            existing_ids.add(tag.id)
    for value in [line.strip() for line in clue_tag.splitlines() if line.strip()]:
        if len(value) > 120:
            continue
        tag = get_or_create_tag(db, "Clue", value)
        if tag is not None and tag.id not in existing_ids:
            tags.append(tag)
            existing_ids.add(tag.id)
    return tags


def blocked_words_for_generation(db: Session, excluded_tag_ids: set[int]) -> list[str]:
    blocked = []
    for word in db.scalars(select(DictionaryWord)).all():
        has_excluded_tag = excluded_tag_ids and any(tag.id in excluded_tag_ids for tag in word.tags)
        if word.banned_at is not None or has_excluded_tag:
            blocked.append(word.word)
    return blocked


def require_admin_user(request: Request, db: Session) -> User | RedirectResponse:
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    authorize_request(request, db, user, administrative=True)
    return user


def require_admin_api(request: Request, db: Session) -> User:
    user = require_api_user(request, db)
    authorize_request(request, db, user, administrative=True)
    return user


def current_user(request: Request, db: Session) -> User | None:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, int(user_id))
    if user is None or not user.is_active:
        request.session.clear()
        return None
    if server_demo.ENABLED and (not server_demo.is_demo_account(user) or demo_mode.live_session(db, request) is None):
        request.session.clear()
        return None
    if int(request.session.get("session_version", 0)) != int(user.session_version or 1) or not native_auth.session_allowed(request, db, user):
        request.session.clear()
        return None
    return user


def require_web_user(request: Request, db: Session) -> User | RedirectResponse:
    user = current_user(request, db)
    if user is None:
        target = safe_return_to(str(request.url.path) + (f"?{request.url.query}" if request.url.query else ""))
        return RedirectResponse(url=f"/login?return_to={quote(target)}", status_code=303)
    request.state.puzzary_user_id = user.id
    revisions.set_context(db, user.id)
    authorize_request(request, db, user)
    route_name = getattr(request.scope.get("route"), "name", "")
    puzzle = request_puzzle(request, db)
    if puzzle is not None and route_name not in {"puzzle_page", "unlock_puzzle"} and not request.url.path.startswith("/admin/"):
        require_puzzle_access(request, puzzle)
    return user


def found_words_for_progress(progress: PuzzleProgress | None) -> list[str]:
    if progress is None:
        return []
    words = progress.progress_payload.get("found_words", [])
    if not isinstance(words, list):
        return []
    return [str(word).upper() for word in words]


def progress_response(puzzle: Puzzle, user: User, progress: PuzzleProgress | None) -> PuzzleProgressResponse:
    progress_payload = progress.progress_payload if progress is not None else {}
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None:
        return PuzzleProgressResponse(
            puzzle_id=puzzle.id,
            user_id=user.id,
            found_words=[],
            answers={},
            expected_count=0,
            found_count=0,
            revision=progress_revision(progress),
            puzzle_revision=puzzle.revision_number,
            play_version=puzzle.play_version,
        )
    found_count, expected_count = puzzle_type.progress_counter(progress_payload, puzzle.solution_payload)
    return PuzzleProgressResponse(
        puzzle_id=puzzle.id,
        user_id=user.id,
        found_words=progress_payload.get("found_words", []) if isinstance(progress_payload.get("found_words", []), list) else [],
        answers=progress_payload.get("answers", {}) if isinstance(progress_payload.get("answers", {}), dict) else {},
        expected_count=expected_count,
        found_count=found_count,
        revision=progress_revision(progress),
        puzzle_revision=puzzle.revision_number,
        play_version=puzzle.play_version,
    )


def progress_revision(progress: PuzzleProgress | None) -> str:
    if progress is None:
        return "none"
    value = getattr(progress, "updated_at", None)
    timestamp = ""
    if value is not None:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        timestamp = value.astimezone(timezone.utc).isoformat(timespec="microseconds")
    material = json.dumps(progress.progress_payload or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{timestamp}\n{material}".encode("utf-8")).hexdigest()


def offline_puzzle_version(puzzle: Puzzle) -> str:
    plugin = get_puzzle_type(puzzle.puzzle_type)
    package = LOADED_PACKAGES.get(puzzle.puzzle_type)
    public_payload = {
        "id": puzzle.id,
        "type": puzzle.puzzle_type,
        "title": puzzle.title,
        "prompt": puzzle.prompt,
        "completion_message": puzzle.completion_message,
        "play_payload": public_play_payload(puzzle),
        "publish_at": puzzle.publish_at.isoformat() if puzzle.publish_at else None,
        "archived_at": puzzle.archived_at.isoformat() if puzzle.archived_at else None,
        "module_version": package.version if package else "",
        "play_script": plugin.play_script if plugin else "",
        "offline_progress_fields": list(plugin.offline_progress_fields) if plugin else [],
        "offline_validation": plugin.offline_validation if plugin else "server",
        "offline_hash_mode": plugin.offline_hash_mode if plugin else "exact",
        "offline_disabled": bool((puzzle.puzzle_metadata or {}).get("offline_disabled")),
    }
    if plugin and (exports := [
        (item.variant, item.format, item.label) for item in plugin.image_exports if item.offline
    ]):
        public_payload["offline_image_exports"] = exports
    if puzzle.play_version > 1:
        public_payload["play_version"] = puzzle.play_version
    return hashlib.sha256(
        json.dumps(public_payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def offline_puzzle_eligibility(puzzle: Puzzle, user) -> tuple[bool, str]:
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if getattr(user, "is_guest", False):
        return False, "Guest sessions stay online-only."
    if plugin is None or not plugin.supports_offline:
        return False, "This puzzle module does not support offline play."
    if plugin.offline_validation == "server":
        return False, "This puzzle module has not declared a complete offline checker."
    if (puzzle.puzzle_metadata or {}).get("offline_disabled"):
        return False, "Offline play is disabled for this puzzle."
    if not can_discover(user, puzzle, play=True):
        return False, "Only currently published library puzzles can be downloaded."
    archive_at = puzzle.auto_archive_at
    if archive_at is not None:
        if archive_at.tzinfo is None:
            archive_at = archive_at.replace(tzinfo=timezone.utc)
        if archive_at <= utcnow():
            return False, "Archived puzzles cannot be downloaded."
    if puzzle.access_password_hash:
        return False, "Password-protected puzzles stay online-only."
    return True, ""


def offline_verification(puzzle: Puzzle) -> dict:
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if plugin is None:
        raise HTTPException(409, "Puzzle module unavailable.")
    verification = {"method": plugin.offline_validation}
    if plugin.offline_game_data is not None:
        game_data = plugin.offline_game_data(deepcopy(puzzle.solution_payload or {}))
        if not isinstance(game_data, dict):
            raise HTTPException(409, "The puzzle module returned invalid offline game data.")
        verification["game_data"] = game_data
    if plugin.offline_validation == "local_rules":
        return verification
    if plugin.offline_validation != "solution_hash" or plugin.offline_solution_state is None:
        raise HTTPException(409, "This puzzle does not have a complete offline checker.")
    expected = plugin.offline_solution_state(deepcopy(puzzle.solution_payload or {}))
    if not isinstance(expected, dict):
        raise HTTPException(409, "The puzzle module returned an invalid offline verification state.")
    def commitment(state: dict) -> dict:
        if not isinstance(state, dict):
            raise HTTPException(409, "The puzzle module returned an invalid offline verification state.")
        salt = secrets.token_hex(16)
        canonical = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return {
            "salt": salt,
            "digest": hashlib.sha256(f"{salt}\n{canonical}".encode("utf-8")).hexdigest(),
            "hash_mode": plugin.offline_hash_mode,
        }
    verification.update({
        "algorithm": "SHA-256",
        **commitment(expected),
    })
    if plugin.offline_solution_parts is not None:
        parts = plugin.offline_solution_parts(deepcopy(puzzle.solution_payload or {}))
        if not isinstance(parts, dict) or any(not isinstance(key, str) for key in parts):
            raise HTTPException(409, "The puzzle module returned invalid offline verification parts.")
        verification["parts"] = {key: commitment(value) for key, value in parts.items()}
    return verification


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "puzzary", "version": __version__}


def qr_svg_bytes(value: str) -> bytes:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=1, box_size=8)
    qr.add_data(value)
    qr.make(fit=True)
    image = qr.make_image(image_factory=SvgPathImage, attrib={"class": "puzzary-qr"})
    buffer = BytesIO()
    image.save(buffer)
    return buffer.getvalue()


@app.get("/puzzles/{puzzle_id}/qr.svg")
def puzzle_qr_svg(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> Response:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    private = puzzle_is_unlisted(puzzle) or not puzzle_is_published(puzzle)
    if private:
        user = current_user(request, db)
        if user is None or not can_view(user, puzzle):
            raise HTTPException(status_code=404, detail="Puzzle not found")
    return Response(
        content=qr_svg_bytes(puzzle_qr_short_url(puzzle.id, db)),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=3600" if private else "public, max-age=3600"},
    )


@app.get("/q/{puzzle_id}")
def puzzle_qr_redirect(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> RedirectResponse:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    if puzzle_is_unlisted(puzzle) or not puzzle_is_published(puzzle):
        user = current_user(request, db)
        if user is None or not can_view(user, puzzle):
            raise HTTPException(status_code=404, detail="Puzzle not found")
    metadata = dict(puzzle.puzzle_metadata or {})
    qr_stats = metadata.get("qr")
    if not isinstance(qr_stats, dict):
        qr_stats = {}
    qr_stats["scan_count"] = int(qr_stats.get("scan_count") or 0) + 1
    qr_stats["last_scanned_at"] = utcnow().isoformat()
    metadata["qr"] = qr_stats
    puzzle.puzzle_metadata = metadata
    db.commit()
    return RedirectResponse(url=f"/puzzles/{puzzle.id}?source=qr", status_code=303)


def guest_share_context(request: Request, db: Session, token: str, error: str = ""):
    link = guest_link_from_token(db, token)
    puzzle = db.get(Puzzle, link.puzzle_id) if link else None
    if link is None or not guest_link_is_valid(link, puzzle):
        raise HTTPException(410, "This guest link has expired or was revoked")
    existing = guest_link_user_for_puzzle(request, db, puzzle.id)
    if existing and existing.guest_link.id == link.id:
        return RedirectResponse(f"/puzzles/{puzzle.id}", status_code=303)
    account = current_user(request, db)
    if account is not None and can_view(account, puzzle, play=True) and puzzle_access_granted(request, puzzle):
        return RedirectResponse(f"/puzzles/{puzzle.id}", status_code=303)
    preview = None
    if not error and guest_share_preview_available(puzzle) and (not link.max_uses or link.use_count < link.max_uses):
        preview = public_share_preview(request, db, "puzzles", puzzle)
    return templates.TemplateResponse(request, "guest_share_join.html", {
        "request": request, "current_user": account, "link": link,
        "puzzle": puzzle, "token": token, "error": error, "social_preview": preview,
    }, headers=PREVIEW_HEADERS)


@app.get("/share/{token}", response_class=HTMLResponse)
def open_guest_share(token: str, request: Request, db: Session = Depends(get_db)):
    return guest_share_context(request, db, token)


@app.post("/share/{token}", response_class=HTMLResponse)
def activate_guest_share(
    token: str,
    request: Request,
    display_name: str = Form(""),
    puzzle_password: str = Form(""),
    db: Session = Depends(get_db),
):
    link = guest_link_from_token(db, token, for_update=True)
    puzzle = db.get(Puzzle, link.puzzle_id) if link else None
    if link is None or not guest_link_is_valid(link, puzzle):
        raise HTTPException(410, "This guest link has expired or was revoked")
    name = display_name.strip()
    if not name or len(name) > 80 or any(ord(char) < 32 for char in name):
        return guest_share_context(request, db, token, "Enter a guest display name.")
    try:
        require_puzzle_access(request, puzzle, puzzle_password)
    except HTTPException as error:
        if error.status_code == 429:
            raise
        return guest_share_context(request, db, token, "The puzzle password was not accepted.")
    account = current_user(request, db)
    if account is not None and can_view(account, puzzle, play=True):
        return RedirectResponse(f"/puzzles/{puzzle.id}", status_code=303)
    if link.max_uses and link.use_count >= link.max_uses:
        raise HTTPException(410, "This guest link has reached its use limit")
    active_cutoff = utcnow() - timedelta(minutes=GUEST_LINK_ACTIVE_MINUTES)
    active_count = db.scalar(select(func.count()).select_from(PuzzleGuestSession).where(
        PuzzleGuestSession.link_id == link.id,
        PuzzleGuestSession.revoked_at.is_(None),
        PuzzleGuestSession.last_seen_at >= active_cutoff,
    )) or 0
    if link.max_concurrent_guests and active_count >= link.max_concurrent_guests:
        raise HTTPException(409, "This guest link currently has no available guest slots")
    duplicate = db.scalar(select(PuzzleGuestSession).where(
        PuzzleGuestSession.link_id == link.id,
        func.lower(PuzzleGuestSession.display_name) == name.lower(),
        PuzzleGuestSession.revoked_at.is_(None),
        PuzzleGuestSession.last_seen_at >= active_cutoff,
    ))
    if duplicate is not None:
        return guest_share_context(request, db, token, "That guest name is already active on this link.")
    session_token = secrets.token_urlsafe(32)
    guest_session = PuzzleGuestSession(
        link_id=link.id,
        token_hash=hash_secret(session_token),
        display_name=name,
        progress_payload={},
        last_seen_at=utcnow(),
    )
    db.add(guest_session)
    link.use_count += 1
    link.last_used_at = utcnow()
    if not link.token_encrypted:
        link.token_encrypted = encrypt_secret(token, SESSION_SECRET)
    db.commit()
    sessions = dict(request.session.get("puzzle_guest_links", {}))
    if len(sessions) >= 20 and puzzle.id not in sessions:
        sessions.pop(next(iter(sessions)))
    sessions[puzzle.id] = session_token
    request.session["puzzle_guest_links"] = sessions
    return RedirectResponse(f"/puzzles/{puzzle.id}", status_code=303)


def begin_oidc_authorization(
    db: Session,
    provider: OIDCProvider,
    *,
    intent: str,
    user_id: int | None,
    return_to: str,
) -> str:
    now = utcnow()
    db.execute(
        delete(OIDCAuthAttempt).where(
            (OIDCAuthAttempt.expires_at < now)
            | (OIDCAuthAttempt.used_at < now - timedelta(days=1))
        )
    )
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    authorization_url = new_authorization_request(
        provider,
        oidc_callback_url(db),
        state,
        nonce,
        code_verifier,
    )
    db.add(
        OIDCAuthAttempt(
            state_hash=hash_secret(state),
            provider_id=provider.id,
            intent=intent,
            user_id=user_id,
            code_verifier_encrypted=encrypt_secret(code_verifier, SESSION_SECRET),
            nonce=nonce,
            return_to=safe_return_to(return_to),
            expires_at=utcnow() + timedelta(minutes=OIDC_ATTEMPT_TTL_MINUTES),
        )
    )
    db.commit()
    return authorization_url


def oidc_failure_redirect(intent: str, message: str) -> RedirectResponse:
    target = "/admin/settings" if intent == "test" else "/account" if intent == "link" else "/login"
    return RedirectResponse(url=f"{target}?error={quote(message[:240])}", status_code=303)


@app.get("/auth/oidc/{provider_id}/start")
def oidc_login_start(
    provider_id: int,
    request: Request,
    return_to: str = "/library",
    db: Session = Depends(get_db),
):
    provider = db.get(OIDCProvider, provider_id)
    if provider is None or not provider.enabled or oidc_login_mode(db) == "local":
        return RedirectResponse(url="/login?error=That%20single%20sign-on%20provider%20is%20not%20available.", status_code=303)
    try:
        url = begin_oidc_authorization(
            db, provider, intent="login", user_id=None, return_to=return_to
        )
    except OIDCError as error:
        return oidc_failure_redirect("login", str(error))
    return RedirectResponse(url=url, status_code=303)


@app.post("/account/oidc/{provider_id}/link")
def oidc_link_start(provider_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    provider = db.get(OIDCProvider, provider_id)
    if provider is None or not provider.enabled:
        return RedirectResponse(url="/account?error=That%20single%20sign-on%20provider%20is%20not%20available.", status_code=303)
    try:
        url = begin_oidc_authorization(
            db, provider, intent="link", user_id=user.id, return_to="/account"
        )
    except OIDCError as error:
        return oidc_failure_redirect("link", str(error))
    return RedirectResponse(url=url, status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/test")
def oidc_test_start(provider_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    try:
        url = begin_oidc_authorization(
            db, provider, intent="test", user_id=user.id, return_to="/admin/settings"
        )
    except OIDCError as error:
        provider.last_test_status = "error"
        provider.last_test_message = str(error)[:300]
        db.commit()
        return oidc_failure_redirect("test", str(error))
    return RedirectResponse(url=url, status_code=303)


@app.post("/api/oidc/providers/{provider_id}/lifecycle")
def oidc_lifecycle_webhook(
    provider_id: int,
    payload: OIDCLifecycleEventWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    provider = db.get(OIDCProvider, provider_id)
    if provider is None or not provider.lifecycle_sync_enabled:
        raise HTTPException(404, "Lifecycle endpoint not found")
    authorization = request.headers.get("authorization", "")
    supplied_secret = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    try:
        saved_secret = decrypt_secret(provider.lifecycle_webhook_secret_encrypted, SESSION_SECRET)
    except OIDCError as error:
        provider.last_lifecycle_status = "error"
        provider.last_lifecycle_message = "The saved lifecycle secret could not be decrypted."
        db.commit()
        raise HTTPException(503, "Lifecycle endpoint is not configured correctly") from error
    if not supplied_secret or not saved_secret or not secrets.compare_digest(supplied_secret, saved_secret):
        raise HTTPException(401, "Invalid lifecycle webhook credentials")

    try:
        issuer = normalize_issuer(payload.issuer)
    except OIDCError as error:
        raise HTTPException(400, str(error)) from error
    if not secrets.compare_digest(issuer, provider.issuer_url):
        raise HTTPException(400, "Lifecycle event issuer does not match this provider")
    occurred_at = oidc_event_time(payload.occurred_at)
    now = utcnow()
    if occurred_at > now + timedelta(minutes=5) or occurred_at < now - timedelta(days=7):
        raise HTTPException(400, "Lifecycle event timestamp is outside the accepted delivery window")
    event_hash = hash_secret(f"lifecycle:{provider.id}:{payload.event_id}")
    subject_hash = hash_secret(f"{issuer}:{payload.subject}")
    if db.scalar(select(OIDCLifecycleEvent.id).where(OIDCLifecycleEvent.event_hash == event_hash)) is not None:
        return {"status": "duplicate", "processed": False}

    identity = db.scalar(
        select(OIDCIdentity).where(
            OIDCIdentity.provider_id == provider.id,
            OIDCIdentity.issuer == issuer,
            OIDCIdentity.subject == payload.subject,
        ).with_for_update()
    )
    user = db.get(User, identity.user_id) if identity is not None else None
    if identity is None or user is None or user.is_deleted:
        record_oidc_lifecycle_event(
            db,
            provider,
            event_hash=event_hash,
            subject_hash=subject_hash,
            action="activate" if payload.active else "deactivate",
            active=payload.active,
            occurred_at=occurred_at,
            status="unmatched",
            message="Authenticated lifecycle event did not match a linked identity.",
            identity=identity,
            user=user,
        )
        db.commit()
        return {"status": "unmatched", "processed": False}

    last_event_at = oidc_event_time(identity.last_lifecycle_event_at) if identity.last_lifecycle_event_at else None
    if last_event_at is not None and occurred_at <= last_event_at:
        record_oidc_lifecycle_event(
            db,
            provider,
            event_hash=event_hash,
            subject_hash=subject_hash,
            action="activate" if payload.active else "deactivate",
            active=payload.active,
            occurred_at=occurred_at,
            status="ignored",
            message="Out-of-order lifecycle event was ignored.",
            identity=identity,
            user=user,
        )
        db.commit()
        return {"status": "ignored", "processed": False}

    identity.last_lifecycle_event_at = occurred_at
    identity.last_lifecycle_event_hash = event_hash
    if payload.active:
        reactivate_lifecycle_identity(db, identity, user)
        message = "External identity reactivated; a fresh sign-in is required."
    else:
        identity.lifecycle_active = False
        if provider.lifecycle_disable_local_access:
            another_lifecycle_disable = db.scalar(
                select(OIDCIdentity.id).where(
                    OIDCIdentity.user_id == user.id,
                    OIDCIdentity.id != identity.id,
                    OIDCIdentity.user_disabled_by_lifecycle == True,  # noqa: E712
                ).limit(1)
            )
            if user.is_active or another_lifecycle_disable is not None:
                identity.user_disabled_by_lifecycle = True
            user.is_active = False
        revoke_oidc_user_access(db, user, revoke_credentials=True)
        message = "External identity deactivated; sessions and user credentials were revoked."
    record_oidc_lifecycle_event(
        db,
        provider,
        event_hash=event_hash,
        subject_hash=subject_hash,
        action="activate" if payload.active else "deactivate",
        active=payload.active,
        occurred_at=occurred_at,
        status="processed",
        message=message,
        identity=identity,
        user=user,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate", "processed": False}
    return {"status": "processed", "processed": True}


@app.post("/auth/oidc/{provider_id}/backchannel-logout")
def oidc_backchannel_logout(
    provider_id: int,
    logout_token: str = Form(""),
    db: Session = Depends(get_db),
) -> Response:
    provider = db.get(OIDCProvider, provider_id)
    if provider is None or not logout_token:
        raise HTTPException(400, "Invalid back-channel logout request")
    try:
        logout = validate_backchannel_logout(provider, logout_token)
    except OIDCError as error:
        raise HTTPException(400, str(error)) from error
    occurred_at = datetime.fromtimestamp(logout.issued_at, timezone.utc)
    now = utcnow()
    if occurred_at > now + timedelta(minutes=5) or occurred_at < now - timedelta(days=1):
        raise HTTPException(400, "Back-channel logout token is outside the accepted delivery window")
    event_hash = hash_secret(f"backchannel:{provider.id}:{logout.event_id}")
    if db.scalar(select(OIDCLifecycleEvent.id).where(OIDCLifecycleEvent.event_hash == event_hash)) is not None:
        return Response(status_code=200)
    identity = db.scalar(
        select(OIDCIdentity).where(
            OIDCIdentity.provider_id == provider.id,
            OIDCIdentity.issuer == logout.issuer,
            OIDCIdentity.subject == logout.subject,
        )
    )
    user = db.get(User, identity.user_id) if identity is not None else None
    if user is not None:
        revoke_oidc_user_access(db, user, revoke_credentials=False)
    record_oidc_lifecycle_event(
        db,
        provider,
        event_hash=event_hash,
        subject_hash=hash_secret(f"{logout.issuer}:{logout.subject}"),
        action="backchannel_logout",
        active=None,
        occurred_at=occurred_at,
        status="processed" if user is not None else "unmatched",
        message=(
            "Signed back-channel logout revoked linked browser sessions."
            if user is not None
            else "Signed back-channel logout did not match a linked identity."
        ),
        identity=identity,
        user=user,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return Response(status_code=200)


@app.get("/auth/oidc/callback")
def oidc_callback(
    request: Request,
    state: str = "",
    code: str = "",
    error: str = "",
    error_description: str = "",
    db: Session = Depends(get_db),
):
    attempt = db.scalar(
        select(OIDCAuthAttempt).where(
            OIDCAuthAttempt.state_hash == hash_secret(state),
            OIDCAuthAttempt.used_at.is_(None),
            OIDCAuthAttempt.expires_at > utcnow(),
        )
    ) if state else None
    if attempt is None:
        return RedirectResponse(url="/login?error=That%20single%20sign-on%20request%20is%20invalid%20or%20expired.", status_code=303)
    attempt.used_at = utcnow()
    db.commit()
    provider = db.get(OIDCProvider, attempt.provider_id)
    if provider is None:
        return oidc_failure_redirect(attempt.intent, "The single sign-on provider no longer exists.")
    if error:
        message = error_description.strip() or "The identity provider denied the sign-in request."
        if attempt.intent == "test":
            provider.last_test_status = "error"
            provider.last_test_message = message[:300]
            db.commit()
        return oidc_failure_redirect(attempt.intent, message)
    if not code:
        return oidc_failure_redirect(attempt.intent, "The identity provider did not return an authorization code.")
    try:
        result = complete_authorization(
            provider,
            decrypt_secret(provider.client_secret_encrypted, SESSION_SECRET),
            oidc_callback_url(db),
            code,
            decrypt_secret(attempt.code_verifier_encrypted, SESSION_SECRET),
            attempt.nonce,
        )
    except OIDCError as oidc_error:
        if attempt.intent == "test":
            provider.last_test_status = "error"
            provider.last_test_message = str(oidc_error)[:300]
            db.commit()
        return oidc_failure_redirect(attempt.intent, str(oidc_error))

    if attempt.intent == "test":
        admin = current_user(request, db)
        if admin is None or admin.id != attempt.user_id or not admin.can("settings.manage"):
            return oidc_failure_redirect("test", "The administrator session used to start this test is no longer active.")
        provider.last_tested_at = utcnow()
        provider.last_test_status = "ok"
        provider.last_test_message = f"Validated issuer and signed ID token for {result.display_name}."[:300]
        audit(db, admin, "oidc_provider", provider.id, "oidc.tested", {}, {"issuer": result.issuer})
        db.commit()
        return RedirectResponse(url="/admin/settings?message=Single%20sign-on%20test%20passed.", status_code=303)

    identity = db.scalar(
        select(OIDCIdentity).where(
            OIDCIdentity.issuer == result.issuer,
            OIDCIdentity.subject == result.subject,
        )
    )
    if attempt.intent == "link":
        user = current_user(request, db)
        if user is None or user.id != attempt.user_id:
            return oidc_failure_redirect("link", "Sign in locally again before linking an identity.")
        if identity is not None and identity.user_id != user.id:
            return oidc_failure_redirect("link", "That external identity is already linked to another account.")
        existing_for_provider = db.scalar(
            select(OIDCIdentity).where(
                OIDCIdentity.provider_id == provider.id,
                OIDCIdentity.user_id == user.id,
            )
        )
        if existing_for_provider is not None and existing_for_provider.subject != result.subject:
            return oidc_failure_redirect("link", "This account is already linked to a different identity from that provider.")
        identity = identity or existing_for_provider or OIDCIdentity(
            provider_id=provider.id,
            user_id=user.id,
            issuer=result.issuer,
            subject=result.subject,
        )
        identity.email = result.email if result.email_verified else None
        identity.display_name = result.display_name
        identity.claims = result.claims
        identity.last_login_at = utcnow()
        db.add(identity)
        audit(db, user, "user", user.id, "oidc.linked", {}, {"provider_id": provider.id, "issuer": result.issuer})
        db.commit()
        return RedirectResponse(url="/account?message=Single%20sign-on%20identity%20linked.", status_code=303)

    try:
        admitted, admission_message = oidc_admission_allowed(provider, result.claims)
    except OIDCError as claim_error:
        return oidc_failure_redirect("login", str(claim_error))
    if not admitted:
        record_oidc_access_decision(
            db, provider, issuer=result.issuer, subject=result.subject,
            decision="denied", reason=admission_message, identity=identity,
            user=db.get(User, identity.user_id) if identity else None,
            details={"admission_claim": provider.admission_claim},
        )
        db.commit()
        return oidc_failure_redirect("login", admission_message)

    provisioned = False
    if identity is None:
        if provider.provisioning_mode != "jit":
            return oidc_failure_redirect(
                "login",
                "This identity is not linked to a Puzzary account. Sign in locally and link it from Account settings.",
            )
        try:
            role = safe_oidc_default_role(db, provider.default_role_id)
        except OIDCError as role_error:
            return oidc_failure_redirect("login", str(role_error))
        verified_email = normalized_email(result.email) if result.email_verified else None
        if verified_email and db.scalar(select(User.id).where(
            (User.email == verified_email) | (User.email_normalized == verified_email)
        )) is not None:
            verified_email = None
        oidc_display_name = unique_account_display_name(db, result.display_name)
        user = User(
            display_name=oidc_display_name,
            display_name_normalized=normalized_identity(oidc_display_name),
            email=verified_email,
            email_normalized=verified_email,
            email_verified_at=utcnow() if verified_email else None,
            registration_source="oidc",
            is_admin=False,
            is_active=True,
            permissions_initialized=True,
            permission_overrides={},
            roles=[role],
        )
        try:
            db.add(user)
            db.flush()
            identity = OIDCIdentity(
                provider_id=provider.id,
                user_id=user.id,
                issuer=result.issuer,
                subject=result.subject,
                email=verified_email,
                display_name=result.display_name,
                claims=result.claims,
                last_login_at=utcnow(),
            )
            db.add(identity)
            db.flush()
        except IntegrityError:
            db.rollback()
            identity = oidc_identity_after_provisioning_race(db, result.issuer, result.subject)
            if identity is None:
                return oidc_failure_redirect("login", "The account could not be provisioned safely. Try again.")
        else:
            audit(db, user, "user", user.id, "oidc.provisioned", {}, {"provider_id": provider.id})
            provisioned = True
    user = db.get(User, identity.user_id)
    if user is not None and not user.is_deleted and not identity.lifecycle_active:
        # A completed signed authorization confirms the IdP permits a fresh
        # login again. Old sessions and credentials remain revoked.
        reactivate_lifecycle_identity(db, identity, user)
        provider.last_lifecycle_event_at = utcnow()
        provider.last_lifecycle_status = "confirmed_active"
        provider.last_lifecycle_message = "A fresh signed login confirmed that the external identity is active."
    if user is None or not user.is_active:
        return oidc_failure_redirect("login", "That Puzzary account is disabled or unavailable.")
    identity.email = result.email if result.email_verified else identity.email
    identity.display_name = result.display_name
    identity.claims = result.claims
    identity.last_login_at = utcnow()
    if provider.sync_display_name_on_login:
        candidate = re.sub(r"\s+", " ", result.display_name).strip()[:80]
        if candidate and db.scalar(select(User.id).where(
            User.id != user.id,
            (User.display_name == candidate) | (User.display_name_normalized == normalized_identity(candidate)),
        )) is None:
            user.display_name = candidate
            user.display_name_normalized = normalized_identity(candidate)
    if provider.sync_email_on_login and result.email_verified and result.email:
        candidate_email = normalized_email(result.email)
        if db.scalar(select(User.id).where(
            User.id != user.id,
            (User.email == candidate_email) | (User.email_normalized == candidate_email),
        )) is None:
            user.email = candidate_email
            user.email_normalized = candidate_email
            user.email_verified_at = utcnow()
    try:
        mapping_result = sync_oidc_mapping_grants(db, identity, provider, result.claims)
    except OIDCError as claim_error:
        db.rollback()
        return oidc_failure_redirect("login", str(claim_error))
    audit(db, user, "oidc_identity", identity.id, "oidc.mapping.synced", {}, {
        "provider_id": provider.id,
        "added": mapping_result["added"],
        "removed": mapping_result["removed"],
        "absent_claims_preserved": mapping_result["skipped_claims"],
    })
    record_oidc_access_decision(
        db, provider, issuer=result.issuer, subject=result.subject,
        decision="allowed", reason=admission_message, identity=identity, user=user,
        details={
            "provisioned": provisioned,
            "mapping_grants_added": mapping_result["added"],
            "mapping_grants_removed": mapping_result["removed"],
            "absent_claims_preserved": mapping_result["skipped_claims"],
        },
    )
    user.last_login_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        # Two first-login callbacks may race. The issuer/subject uniqueness
        # constraint chooses one account; the other callback reuses it.
        db.rollback()
        if not provisioned:
            return oidc_failure_redirect("login", "The account could not be updated safely. Try again.")
        identity = oidc_identity_after_provisioning_race(db, result.issuer, result.subject)
        user = db.get(User, identity.user_id) if identity else None
        if identity is None or user is None or not user.is_active:
            return oidc_failure_redirect("login", "The account could not be provisioned safely. Try again.")
    request.session.clear()
    request.session["user_id"] = user.id
    request.session["session_version"] = user.session_version or 1
    request.session["auth_method"] = "oidc"
    request.session["native_auth_at"] = int(time.time())
    request.session["oidc_provider_id"] = provider.id
    return RedirectResponse(url=safe_return_to(attempt.return_to), status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if server_demo.ENABLED:
        return templates.TemplateResponse(
            request, "server_demo_login.html", server_demo.login_context(request, current_user(request, db), db),
            headers=demo_mode.HEADERS,
        )
    return_to = safe_return_to(request.query_params.get("return_to", ""))
    mode = oidc_login_mode(db)
    user = current_user(request, db)
    demo_available = not user and demo_mode.settings(db).enabled and not setup_pending(db)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "current_user": user,
            "demo_available": demo_available,
            "demo_csrf": demo_mode.csrf_token(request) if demo_available else "",
            "error": request.query_params.get("error", ""),
            "message": request.query_params.get("message", ""),
            "return_to": return_to,
            "login_mode": mode,
            "oidc_providers": oidc_enabled_providers(db) if mode != "local" else [],
            "show_local_login": mode != "oidc" or request.query_params.get("local") == "1",
            "bootstrap_admin_pending": bootstrap_admin_pending(db),
            "public_registration_available": public_registration_available(db),
            "password_recovery_available": password_recovery_available(db),
            "native_passkeys_available": bool(native_auth.origin_for(db)),
            "native_csrf": native_auth.csrf_token(request),
        },
    )


@app.get("/register", response_class=HTMLResponse)
def registration_page(request: Request, db: Session = Depends(get_db)):
    if not public_registration_available(db):
        raise HTTPException(404, "Public registration is not available.")
    cleanup_stale_registrations(db)
    return templates.TemplateResponse(request, "register.html", registration_form_context(request, db))


@app.post("/register", response_class=HTMLResponse)
def registration_submit(
    request: Request,
    csrf_token: str = Form(""),
    display_name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    if not public_registration_available(db):
        raise HTTPException(403, "Public registration is disabled.")
    require_registration_csrf(request, csrf_token)
    if password != confirm_password:
        return templates.TemplateResponse(
            request,
            "register.html",
            registration_form_context(
                request, db, error="Passwords do not match.", display_name=display_name, email=email
            ),
            status_code=400,
        )
    try:
        request_public_registration(request, db, display_name, email, password)
    except ValueError as error:
        return templates.TemplateResponse(
            request,
            "register.html",
            registration_form_context(
                request, db, error=str(error), display_name=display_name, email=email
            ),
            status_code=400,
        )
    except HTTPException as error:
        if error.status_code != 429:
            raise
        return templates.TemplateResponse(
            request,
            "register.html",
            registration_form_context(request, db, error=error.detail),
            status_code=error.status_code,
            headers=error.headers,
        )
    return templates.TemplateResponse(
        request,
        "register.html",
        registration_form_context(request, db, submitted=True),
        status_code=202,
    )


@app.get("/register/invite", response_class=HTMLResponse)
def registration_invite_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "register.html", registration_form_context(
            request, db, invitation=True, awaiting_invite_token=True, verification_required=False,
        ), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def pending_invite_filter(token_hash: str, at: datetime):
    return (
        User.registration_source.in_(PENDING_INVITE_SOURCES),
        User.is_active.is_(False),
        User.reset_token_hash == token_hash,
        User.reset_token_expires_at > at,
    )


@app.post("/register/invite/details")
def registration_invite_details(
    request: Request, csrf_token: str = Form(""), invite_token: str = Form(""),
    db: Session = Depends(get_db),
):
    require_registration_csrf(request, csrf_token, rotate=False)
    user = db.scalar(select(User).where(*pending_invite_filter(hash_secret(invite_token), utcnow()))) if (
        re.fullmatch(r"[A-Za-z0-9_-]{43}", invite_token)
    ) else None
    if user is None:
        raise HTTPException(404, "Invitation invalid or expired")
    name_locked = user.registration_source == PENDING_INVITE_SOURCE
    return JSONResponse({
        "name_locked": name_locked,
        "display_name": user.display_name if name_locked else "",
        "email": user.email or "",
    }, headers={"Cache-Control": "no-store"})


@app.post("/register/invite", response_class=HTMLResponse)
def registration_invite_submit(
    request: Request,
    csrf_token: str = Form(""),
    invite_token: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    require_registration_csrf(request, csrf_token)
    user = None

    def invite_error(message: str, status: int = 400, *, retry: bool = True, headers=None):
        return templates.TemplateResponse(
            request, "register.html", registration_form_context(
                request, db, invitation=True, verification_required=False,
                invite_token=invite_token if retry else "", hide_invite_form=not retry,
                invite_name_locked=bool(user and user.registration_source == PENDING_INVITE_SOURCE),
                display_name=display_name if retry else "",
                email=(user.email or "") if retry and user else "", error=message,
            ), status_code=status,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", **(headers or {})},
        )

    invalid_message = "This invitation is invalid or expired. Ask an administrator for a new invitation."
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", invite_token):
        return invite_error(invalid_message, retry=False)
    seconds = consume_registration_attempt(request, "invite", "", window=60, maximum=30)
    if seconds:
        return invite_error("Too many attempts. Wait a moment, then reopen your invitation.", 429, retry=False,
                            headers={"Retry-After": str(seconds)})
    now = utcnow()
    token_hash = hash_secret(invite_token)
    user = db.scalar(select(User).where(*pending_invite_filter(token_hash, now)))
    if user is None:
        return invite_error(invalid_message, retry=False)
    if user.registration_source == PENDING_INVITE_SOURCE:
        display_name = user.display_name
    if password != confirm_password:
        return invite_error("Passwords do not match.")
    try:
        clean_name = display_name if user.registration_source == PENDING_INVITE_SOURCE else registration_display_name(display_name)
        validate_registration_password(password)
    except ValueError as error:
        return invite_error(str(error))
    try:
        marked_used = db.execute(
            update(User).where(
                User.id == user.id,
                *pending_invite_filter(token_hash, now),
                User.email_normalized == user.email_normalized,
            ).values(
                display_name=clean_name,
                display_name_normalized=normalized_identity(clean_name),
                password_hash=hash_password(password),
                email_verified_at=now if user.email_normalized else None,
                is_active=True,
                must_change_password=False,
                registration_source="invite",
                reset_token_hash=None,
                reset_token_expires_at=None,
            ).execution_options(synchronize_session=False),
        )
        if marked_used.rowcount != 1:
            db.rollback()
            return invite_error(invalid_message, retry=False)
        audit(db, user, "user", user.id, "registration.invite_redeemed", {},
              {"email_verified": bool(user.email_normalized)})
        db.commit()
    except IntegrityError:
        db.rollback()
        return invite_error("That display name is already in use. Choose another and try again.", 409)
    return RedirectResponse("/login?message=Account%20created.%20You%20can%20now%20sign%20in.", status_code=303,
                            headers={"Cache-Control": "no-store"})


@app.post("/register/resend", response_class=HTMLResponse)
def registration_resend(
    request: Request,
    csrf_token: str = Form(""),
    email: str = Form(""),
    db: Session = Depends(get_db),
):
    if not public_registration_available(db):
        raise HTTPException(403, "Public registration is disabled.")
    require_registration_csrf(request, csrf_token)
    try:
        resend_registration_verification(request, db, email)
    except HTTPException as error:
        if error.status_code != 429:
            raise
        return templates.TemplateResponse(
            request,
            "register.html",
            registration_form_context(request, db, error=error.detail),
            status_code=error.status_code,
            headers=error.headers,
        )
    return templates.TemplateResponse(
        request,
        "register.html",
        registration_form_context(request, db, submitted=True),
        status_code=202,
    )


@app.get("/register/verify", response_class=HTMLResponse)
def registration_verify(request: Request, token: str = "", db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email_verification_token_hash == hash_secret(token))) if token else None
    valid = bool(
        user
        and user.registration_source == "self"
        and not user.is_active
        and user.email_verification_expires_at
        and as_utc(user.email_verification_expires_at) > utcnow()
    )
    if not valid:
        return templates.TemplateResponse(
            request,
            "registration_verified.html",
            {
                "request": request,
                "current_user": current_user(request, db),
                "verified": False,
                "registration_available": public_registration_available(db),
            },
            status_code=400,
        )
    user.is_active = True
    user.email_verified_at = utcnow()
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.email_verification_sent_at = None
    user.session_version = max(1, user.session_version or 1)
    audit(db, user, "user", user.id, "registration.verified", {}, {})
    db.commit()
    signed_in = oidc_login_mode(db) != "oidc" and not native_auth.needs_native_proof(db, user)
    if signed_in:
        request.session.clear()
        request.session["user_id"] = user.id
        request.session["session_version"] = user.session_version
        request.session["auth_method"] = "local"
    return templates.TemplateResponse(
        request,
        "registration_verified.html",
        {
            "request": request,
            "current_user": user if signed_in else None,
            "verified": True,
            "local_login_available": oidc_login_mode(db) != "oidc",
        },
    )


@app.post("/api/register", status_code=202)
def api_public_registration(
    payload: PublicRegistrationCreate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    try:
        request_public_registration(request, db, payload.display_name, payload.email, payload.password)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    message = (
        "If the account details can be registered, a verification email will be sent."
        if registration_verification_required(db)
        else "If the account details can be registered, the account is ready to sign in."
    )
    return {"accepted": True, "message": message}


@app.post("/api/register/resend", status_code=202)
def api_public_registration_resend(
    payload: PublicRegistrationResend,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    resend_registration_verification(request, db, payload.email)
    return {"accepted": True, "message": "If an unverified registration exists, a verification email will be sent."}


@app.post("/login")
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    return_to: str = Form("/library"),
    db: Session = Depends(get_db),
):
    safe_target = safe_return_to(return_to)
    login_error_suffix = f"&return_to={quote(safe_target)}" if safe_target != "/library" else ""
    if login_limited(request, username):
        return RedirectResponse(url=f"/login?error=Too%20many%20attempts.%20Try%20again%20soon.{login_error_suffix}", status_code=303)
    user = find_login_user(db, username)
    if user is not None:
        user = native_auth.locked_user(db, user.id)
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        record_login_failure(request, username)
        return RedirectResponse(url=f"/login?error=Invalid%20username%20or%20password.{login_error_suffix}", status_code=303)
    if oidc_login_mode(db) == "oidc" and not user.is_admin:
        record_login_failure(request, username)
        return RedirectResponse(url=f"/login?error=Local%20login%20is%20reserved%20for%20administrator%20recovery.{login_error_suffix}", status_code=303)

    clear_login_failures(request, username)
    return RedirectResponse(native_auth.begin_password_login(request, db, user, safe_target), status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


def recovery_page(request: Request, *, status: int = 200, **context):
    return templates.TemplateResponse(request, "password_recovery.html", {
        "csrf_token": registration_csrf_token(request),
        "hide_app_chrome": True,
        **context,
    }, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/password/recover", response_class=HTMLResponse)
def password_recovery_page(request: Request, db: Session = Depends(get_db)):
    if not password_recovery_available(db):
        raise HTTPException(404, "Password recovery is unavailable.")
    return recovery_page(request)


@app.post("/password/recover", response_class=HTMLResponse)
def password_recovery_submit(
    request: Request, tasks: BackgroundTasks, email: str = Form(""), csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    require_registration_csrf(request, csrf_token)
    queue_password_recovery(request, db, tasks, email)
    return recovery_page(request, status=202, message=PASSWORD_RECOVERY_SENT)


@app.get("/password/recover/reset", response_class=HTMLResponse)
def password_recovery_reset_page(request: Request):
    return recovery_page(request, reset=True, awaiting_token=True)


@app.post("/password/recover/reset", response_class=HTMLResponse)
def password_recovery_reset_submit(
    request: Request, token: str = Form(""), csrf_token: str = Form(""),
    password: str = Form(""), confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    require_registration_csrf(request, csrf_token)
    if password != confirm_password and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return recovery_page(request, reset=True, token=token, error="Passwords do not match.", status=422)
    try:
        complete_password_recovery(request, db, token, password)
    except WebFormError as error:
        return recovery_page(request, reset=True, token=token if error.status_code != 400 else "",
                             error=error.detail, status=error.status_code)
    query = {"message": "Password reset. Sign in with your new password."}
    if oidc_login_mode(db) == "oidc":
        query["local"] = "1"
    return RedirectResponse("/login?" + urlencode(query), status_code=303, headers={"Cache-Control": "no-store"})


@app.post("/api/password/recovery", status_code=202)
def api_password_recovery_request(payload: PasswordRecoveryRequest, request: Request, tasks: BackgroundTasks,
                                  db: Session = Depends(get_db)):
    queue_password_recovery(request, db, tasks, payload.email)
    return {"message": PASSWORD_RECOVERY_SENT}


@app.post("/api/password/recovery/confirm", status_code=204)
def api_password_recovery_confirm(payload: PasswordRecoveryConfirm, request: Request,
                                  db: Session = Depends(get_db)):
    complete_password_recovery(request, db, payload.token.get_secret_value(), payload.password.get_secret_value())
    return Response(status_code=204)


@app.get("/password/setup", response_class=HTMLResponse)
def password_setup_page(request: Request, token: str = "", db: Session = Depends(get_db)):
    token_hash = hash_secret(token)
    user = db.scalar(select(User).where(
        User.reset_token_hash == token_hash,
        or_(User.registration_source.is_(None), User.registration_source.not_in(PENDING_INVITE_SOURCES)),
    ))
    token_valid = bool(
        user and user.reset_token_expires_at and as_utc(user.reset_token_expires_at) > utcnow()
    )
    return templates.TemplateResponse(
        request,
        "password_setup.html",
        {
            "request": request,
            "current_user": current_user(request, db),
            "token": token,
            "token_valid": token_valid,
            "fragment_setup": not token,
            "error": request.query_params.get("error", ""),
        },
    )


@app.post("/password/setup")
def password_setup(
    request: Request,
    token: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    token_hash = hash_secret(token)
    user = db.scalar(select(User).where(
        User.reset_token_hash == token_hash,
        or_(User.registration_source.is_(None), User.registration_source.not_in(PENDING_INVITE_SOURCES)),
    ))
    if user is None or not user.reset_token_expires_at or as_utc(user.reset_token_expires_at) <= utcnow():
        return RedirectResponse(url="/password/setup?error=That%20setup%20link%20is%20invalid%20or%20expired.", status_code=303)
    if password != confirm_password:
        return templates.TemplateResponse(
            request,
            "password_setup.html",
            {
                "request": request,
                "current_user": current_user(request, db),
                "token": token,
                "token_valid": True,
                "fragment_setup": False,
                "error": "Passwords do not match.",
            },
            status_code=400,
        )
    error = password_error(password)
    if error:
        return templates.TemplateResponse(
            request,
            "password_setup.html",
            {
                "request": request,
                "current_user": current_user(request, db),
                "token": token,
                "token_valid": True,
                "fragment_setup": False,
                "error": error,
            },
            status_code=400,
        )
    next_session_version = (user.session_version or 1) + 1
    changed = db.execute(
        update(User)
        .where(User.id == user.id, User.reset_token_hash == token_hash)
        .values(
            password_hash=hash_password(password),
            must_change_password=False,
            reset_token_hash=None,
            reset_token_expires_at=None,
            is_active=True,
            session_version=next_session_version,
        )
    )
    if changed.rowcount != 1:
        db.rollback()
        return RedirectResponse(url="/password/setup?error=That%20setup%20link%20is%20invalid%20or%20expired.", status_code=303)
    db.commit()
    db.expire_all()
    user = db.get(User, user.id)
    if user.is_admin:
        clear_bootstrap_setup_link()
    return RedirectResponse(native_auth.begin_password_login(request, db, user, "/library"), status_code=303)


@app.get("/setup", response_class=HTMLResponse)
@app.get("/admin/setup", response_class=HTMLResponse)
def setup_page(request: Request, step: str = "", db: Session = Depends(get_db)):
    revisit = request.url.path.startswith("/admin/")
    user = setup_admin(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not revisit and not setup_pending(db):
        return RedirectResponse("/admin", status_code=303)
    return render_setup_page(request, db, user, revisit=revisit, step=step or None)


@app.post("/setup/{step_name}", response_class=HTMLResponse)
@app.post("/admin/setup/{step_name}", response_class=HTMLResponse)
def setup_step_submit(
    step_name: str,
    request: Request,
    csrf_token: str = Form(""),
    action: str = Form("next"),
    instance_name: str = Form("Puzzary"),
    public_base_url: str = Form(""),
    instance_timezone: str = Form(PUZZARY_TIMEZONE),
    instance_language: str = Form("en"),
    login_mode: str = Form("local"),
    provider_display_name: str = Form(""),
    provider_issuer_url: str = Form(""),
    provider_client_id: str = Form(""),
    provider_client_secret: str = Form(""),
    provider_scopes: str = Form("openid profile email"),
    provider_provisioning_mode: str = Form("link_only"),
    public_registration_enabled: str = Form("off"),
    public_registration_verification_required: str = Form("off"),
    public_registration_role_id: str = Form("0"),
    public_registration_verification_hours: str = Form("24"),
    registration_smtp_host: str = Form(""),
    registration_smtp_port: str = Form("587"),
    registration_smtp_security: str = Form("starttls"),
    registration_smtp_username: str = Form(""),
    registration_smtp_password: str = Form(""),
    registration_smtp_from: str = Form(""),
    remove_registration_smtp_password: str = Form(""),
    test_email: str = Form(""),
    demo_config_form: bool = Form(False),
    demo_enabled: bool = Form(False),
    db: Session = Depends(get_db),
):
    revisit = request.url.path.startswith("/admin/")
    user = setup_admin(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if step_name not in SETUP_STEPS:
        raise HTTPException(404, "Unknown setup step")
    if not revisit and not setup_pending(db):
        raise HTTPException(409, "Initial setup is already complete.")
    require_setup_csrf(request, csrf_token)

    try:
        if step_name == "welcome":
            advance_setup(db, "instance")
            db.commit()
            return RedirectResponse(setup_return_url(revisit, "instance"), status_code=303)

        if step_name == "instance":
            clean_name = re.sub(r"\s+", " ", instance_name).strip()
            if not clean_name or len(clean_name) > 80 or any(ord(character) < 32 for character in clean_name):
                raise ValueError("Instance name must be 1-80 readable characters.")
            clean_url = normalize_base_url(public_base_url) or DEFAULT_APP_BASE_URL
            timezone_name = instance_timezone.strip()
            try:
                ZoneInfo(timezone_name)
            except ZoneInfoNotFoundError as error:
                raise ValueError("Choose a valid IANA timezone such as America/New_York or UTC.") from error
            if instance_language != "en":
                raise ValueError("English is the only interface language in this release.")
            old_url = app_base_url(db)
            if old_url != clean_url:
                for provider in db.scalars(select(OIDCProvider)):
                    provider.enabled = False
                    provider.last_tested_at = None
                    provider.last_test_status = "untested"
                    provider.last_test_message = "Public URL changed; test this provider again with the new callback URL."
                set_app_setting(db, "oidc_login_mode", "local")
            set_app_setting(db, "instance_name", clean_name)
            set_app_setting(db, "public_base_url", clean_url)
            set_app_setting(db, "instance_timezone", timezone_name)
            set_app_setting(db, "instance_language", "en")
            advance_setup(db, "authentication")
            audit(db, user, "settings", "instance", "setup.instance_saved", {}, {
                "name": clean_name, "public_base_url": clean_url, "timezone": timezone_name, "language": "en"
            })
            db.commit()
            apply_runtime_instance_settings(db)
            return RedirectResponse(setup_return_url(revisit, "authentication"), status_code=303)

        if step_name == "authentication":
            requested_mode = login_mode.strip().lower()
            if requested_mode not in OIDC_LOGIN_MODES:
                raise ValueError("Choose a supported login mode.")
            if provider_issuer_url.strip() or provider_client_id.strip() or provider_display_name.strip():
                issuer = normalize_issuer(provider_issuer_url)
                existing = db.scalar(select(OIDCProvider).where(OIDCProvider.issuer_url == issuer))
                if existing is None:
                    existing = OIDCProvider(created_by_id=user.id)
                    db.add(existing)
                update_oidc_provider(
                    db, existing,
                    display_name=provider_display_name,
                    issuer_url=issuer,
                    client_id=provider_client_id,
                    client_secret=provider_client_secret or None,
                    scopes=provider_scopes,
                    provisioning_mode=provider_provisioning_mode,
                    enabled=False,
                    default_role_id=existing.default_role_id,
                    admission_claim=existing.admission_claim or "",
                    admission_values=existing.admission_values or [],
                    sync_display_name_on_login=bool(existing.sync_display_name_on_login),
                    sync_email_on_login=bool(existing.sync_email_on_login),
                    sync_mappings_on_login=(existing.sync_mappings_on_login is not False),
                )
                db.flush()
                audit(db, user, "oidc_provider", existing.id, "setup.oidc_draft_saved", {}, {
                    "issuer": existing.issuer_url, "provisioning_mode": existing.provisioning_mode
                })
                if action == "save_provider":
                    db.commit()
                    return RedirectResponse(
                        setup_return_url(revisit, "authentication", "Provider draft saved. Test and enable it before selecting SSO sign-in."),
                        status_code=303,
                    )
            if requested_mode != "local" and not oidc_enabled_providers(db):
                raise ValueError("Test and enable an OpenID Connect provider before selecting SSO sign-in.")
            set_app_setting(db, "oidc_login_mode", requested_mode)
            advance_setup(db, "registration")
            audit(db, user, "settings", "oidc_login_mode", "setup.authentication_saved", {}, {"mode": requested_mode})
            db.commit()
            return RedirectResponse(setup_return_url(revisit, "registration"), status_code=303)

        if step_name == "registration":
            save_registration_settings(
                db,
                user,
                enabled=public_registration_enabled.strip().lower() in {"1", "true", "yes", "on"},
                verification_required=public_registration_verification_required.strip().lower() in {"1", "true", "yes", "on"},
                role_id=int(public_registration_role_id or "0"),
                verification_hours=int(public_registration_verification_hours or "24"),
                smtp_host=registration_smtp_host,
                smtp_port=int(registration_smtp_port or "587"),
                smtp_security=registration_smtp_security,
                smtp_username=registration_smtp_username,
                smtp_password=registration_smtp_password,
                smtp_from=registration_smtp_from,
                remove_smtp_password=remove_registration_smtp_password == "on",
                target_login_mode=oidc_login_mode(db),
            )
            if action == "test_email":
                db.flush()
                send_registration_test_email(db, test_email)
                audit(db, user, "settings", "registration_email", "setup.email_test_sent", {}, {"recipient": validate_mailbox(test_email)})
                db.commit()
                return RedirectResponse(
                    setup_return_url(revisit, "registration", "Test email sent successfully."), status_code=303
                )
            advance_setup(db, "modules")
            db.commit()
            return RedirectResponse(setup_return_url(revisit, "modules"), status_code=303)

        if step_name == "modules":
            if demo_config_form:
                demo_config = demo_mode.settings(db)
                if demo_enabled != demo_config.enabled:
                    demo_config.enabled = demo_enabled
                    demo_mode.save_settings(db, user, demo_config)
            advance_setup(db, "review")
            db.commit()
            return RedirectResponse(setup_return_url(revisit, "review"), status_code=303)

        if step_name == "review":
            required_checks = [item for item in setup_readiness(db) if item["label"] != "Puzzle modules"]
            if not all(item["ok"] for item in required_checks):
                raise ValueError("Resolve the failed readiness checks before finishing setup.")
            set_app_setting(db, SETUP_STATUS_KEY, "complete")
            set_app_setting(db, SETUP_STEP_KEY, "complete")
            set_app_setting(db, "setup_completed_at", utcnow().isoformat())
            set_app_setting(db, "setup_completed_by", str(user.id))
            audit(db, user, "settings", "setup", "setup.completed" if not revisit else "setup.rechecked", {}, {
                "readiness": {item["label"]: item["ok"] for item in setup_readiness(db)}
            })
            db.commit()
            return RedirectResponse("/admin?message=Setup%20checks%20complete.", status_code=303)
    except (OIDCError, TypeError, ValueError, smtplib.SMTPException, OSError) as error:
        db.rollback()
        return render_setup_page(
            request, db, user, revisit=revisit, step=step_name, error=str(error), status_code=400
        )

    raise HTTPException(422, "Unsupported setup action")


@app.get("/account/password", response_class=HTMLResponse)
@app.get("/account", response_class=HTMLResponse)
def account_password_page(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse(
        request,
        "account_password.html",
        {
            "request": request,
            "current_user": user,
            "error": request.query_params.get("error", ""),
            "message": request.query_params.get("message", ""),
            "activity": account_activity(db, user),
            "appearance_options": appearance_options(db),
            "appearance_preference": user.appearance_theme or "server",
            "appearance_default": appearance_default_slug(db),
            "native_enrollment_grace": (
                request.session.get("auth_method") == "local"
                and native_auth.policy_applies(db, user, after_grace=False)
                and not request.session.get("native_verified")
            ),
            "oidc_identities": [
                {
                    "identity": identity,
                    "provider": db.get(OIDCProvider, identity.provider_id),
                }
                for identity in db.scalars(
                    select(OIDCIdentity)
                    .where(OIDCIdentity.user_id == user.id)
                    .order_by(OIDCIdentity.created_at)
                )
            ],
            "oidc_link_providers": oidc_enabled_providers(db),
            "oidc_linked_provider_ids": {
                identity.provider_id
                for identity in db.scalars(select(OIDCIdentity).where(OIDCIdentity.user_id == user.id))
            },
        },
    )


@app.get("/api/account/stats")
def account_stats_api(request: Request, db: Session = Depends(get_db)):
    return account_activity(db, require_api_user(request, db))


@app.post("/account/password")
def account_password_update(
    request: Request,
    current_password: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if user.password_hash and native_auth.needs_native_proof(db, user) and not native_auth.recent_auth(request):
        return RedirectResponse("/account/password?error=Sign%20in%20locally%20again%20before%20changing%20your%20password.",
                                status_code=303)
    if not user.password_hash and not native_auth.recent_auth(request, request.session.get("auth_method", "local")):
        return RedirectResponse("/account/password?error=Sign%20in%20again%20before%20setting%20a%20password.",
                                status_code=303)
    if user.password_hash and not verify_password(current_password, user.password_hash):
        return RedirectResponse(url="/account/password?error=Current%20password%20is%20not%20correct.", status_code=303)
    if password != confirm_password:
        return RedirectResponse(url="/account/password?error=Passwords%20do%20not%20match.", status_code=303)
    error = password_error(password)
    if error:
        return RedirectResponse(url=f"/account/password?error={quote(error)}", status_code=303)
    user.password_hash = hash_password(password)
    user.must_change_password = False
    user.session_version = (user.session_version or 1) + 1
    db.commit()
    request.session["session_version"] = user.session_version
    return RedirectResponse(url="/account/password?message=Password%20updated.", status_code=303)


@app.post("/account/oidc/{identity_id}/unlink")
def account_oidc_unlink(identity_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    identity = db.get(OIDCIdentity, identity_id)
    if identity is None or identity.user_id != user.id:
        raise HTTPException(404, "Linked identity not found")
    identity_count = db.scalar(
        select(func.count()).select_from(OIDCIdentity).where(OIDCIdentity.user_id == user.id)
    ) or 0
    local_login_available = bool(user.password_hash) and (oidc_login_mode(db) != "oidc" or user.is_admin)
    if not local_login_available and identity_count <= 1:
        return RedirectResponse(
            url="/account?error=Add%20another%20sign-in%20method%20before%20removing%20your%20only%20single%20sign-on%20identity.",
            status_code=303,
        )
    audit(db, user, "user", user.id, "oidc.unlinked", {"provider_id": identity.provider_id}, {})
    db.delete(identity)
    db.commit()
    return RedirectResponse(url="/account?message=Single%20sign-on%20identity%20removed.", status_code=303)


@app.post("/account/appearance")
def account_appearance_update(
    request: Request,
    appearance_theme: str = Form("server"),
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    choices = {item["slug"] for item in appearance_options(db)} | {"server"}
    if appearance_theme not in choices:
        return RedirectResponse(url="/account?error=That%20appearance%20is%20not%20available.", status_code=303)
    user.appearance_theme = "" if appearance_theme == "server" else appearance_theme
    db.commit()
    return RedirectResponse(url="/account?message=Appearance%20updated.", status_code=303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    return library(request, db)


@app.get("/library", response_class=HTMLResponse)
def library(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    library_data = filtered_library(
        db, request, user, include_archived_for_admin=user.can("library.archived_view"), include_unplayed_totals=False,
    )
    active_chips = active_filter_chips(library_data["filters"], library_data["options"])
    for chip in active_chips:
        chip["remove_url"] = query_without(request, chip["param"], chip["value"])
    next_pairs = list(request.query_params.multi_items())
    next_pairs = [(key, value) for key, value in next_pairs if key != "limit"]
    next_pairs.append(("limit", str(library_data["next_limit"])))
    next_url = f"/library?{urlencode(next_pairs, doseq=True)}"
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "request": request,
            "puzzles": library_data["puzzles"],
            "demo_group_puzzles": server_demo.group_puzzles(db),
            "current_user": user,
            "progress_by_puzzle": library_data["progress_by_puzzle"],
            "previews_by_puzzle": library_data["previews_by_puzzle"],
            "preview_answers": library_preview_answers(db, user, library_data["previews_by_puzzle"]),
            "labels_by_type": library_data["labels_by_type"],
            "filters": library_data["filters"],
            "filter_options": library_data["options"],
            "active_chips": active_chips,
            "result_count": library_data["result_count"],
            "all_count": library_data["all_count"],
            "has_more": library_data["has_more"],
            "next_url": next_url,
            "library_return_to": quote(str(request.url.path) + (f"?{request.url.query}" if request.url.query else "")),
        },
        headers={"Cache-Control": "private, no-store"},
    )



COLLECTION_HEADERS = {"Cache-Control": "private, no-store"}


def render_collection(request, template, user, **context):
    return templates.TemplateResponse(
        request, template, {"current_user": user, "csrf": native_auth.csrf_token(request), **context},
        headers=COLLECTION_HEADERS,
    )


def authorized_collection_token(request: Request, db: Session) -> User:
    user = api_user_from_token(request, db)
    if user is None:
        raise HTTPException(401, "API token required")
    require_permission(user, "api.use")
    require_permission(user, "library.view")
    return user


def collection_api_user(
    request: Request, db: Session = Depends(get_db),
    bearer: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False)),
    api_token: str | None = Depends(APIKeyHeader(name="X-Puzzary-API-Token", auto_error=False)),
) -> User:
    if bearer is None and api_token is None:
        raise HTTPException(401, "API token required")
    return authorized_collection_token(request, db)


def collection_detail(db, request, user, item):
    visible = collections.eligible_entries(db, item, user, library_metadata(db))
    puzzles = [puzzle for _, puzzle in visible]
    previews = library_previews(db, request, user, puzzles)
    playable = [puzzle for puzzle in puzzles if can_view(user, puzzle, play=True) and previews[puzzle.id]["kind"] != "locked"]
    progress = progress_states(db, user, playable, include_unplayed_totals=False)
    url = f"/collections/{item.id}"
    entries = []
    for entry, puzzle in visible:
        module = get_puzzle_type(puzzle.puzzle_type)
        entries.append({
            "entry_id": entry.id, "puzzle_id": puzzle.id, "title": puzzle.title,
            "puzzle_type": puzzle.puzzle_type, "type_label": module.label,
            "preview": previews[puzzle.id], "progress": progress.get(puzzle.id),
            "play_url": f"/puzzles/{puzzle.id}?return_to={quote(url, safe='')}" if puzzle.id in progress else None,
        })
    next_entry = next((entry for status in ("in_progress", "not_started") for entry in entries
                       if entry["progress"] and entry["progress"]["status"] == status), None)
    summary = collections.summary(item, collections.has_cover(db, item))
    return summary | {
        "entries": entries,
        "bookmarked": collections.is_bookmarked(db, item, user),
        "completed": sum(state["status"] == "completed" for state in progress.values()),
        "playable_count": len(playable), "next_entry": next_entry,
    }


def collection_manager_detail(db, user, item):
    visible = {entry.id: puzzle for entry, puzzle in collections.eligible_entries(db, item, user, library_metadata(db))}
    return collections.summary(item, collections.has_cover(db, item)) | {
        "viewers": [viewer.display_name for viewer in item.viewers if viewer.is_active],
        "entries": [
            {"entry_id": entry.id, "title": visible[entry.id].title, "puzzle_id": visible[entry.id].id}
            if entry.id in visible else {"entry_id": entry.id, "title": None, "puzzle_id": None}
            for entry in item.entries
        ],
    }


@app.get("/collections", response_class=HTMLResponse)
def collection_library(request: Request, q: str = "", tag: str = "", scope: collections.CollectionFilter = "discover",
                       offset: int = 0, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    q, tag = q.strip()[:160], tag.strip()[:80]
    items, more = collections.list_collections(db, user, q=q, tag=tag, scope=scope, offset=max(offset, 0))
    parameters = {"q": q, "tag": tag, "scope": scope, "offset": max(offset, 0) + collections.PAGE_SIZE}
    return render_collection(request, "collections.html", user, items=items, q=q, tag=tag, scope=scope,
                             next_url=f"/collections?{urlencode(parameters)}" if more else None,
                             can_create=collections.can_create(user))


@app.get("/collections/new", response_class=HTMLResponse)
def new_collection_page(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not collections.can_create(user):
        raise HTTPException(403, "Puzzle metadata permission required")
    return render_collection(request, "collection_edit.html", user, item=None,
                             tags=db.scalars(select(PuzzleTag).order_by(PuzzleTag.name)).all())


@app.get("/collections/{collection_id}", response_class=HTMLResponse)
def collection_page(collection_id: str, request: Request, db: Session = Depends(get_db)):
    if not request.query_params and current_user(request, db) is None:
        item = db.get(PuzzleCollection, collection_id)
        preview = public_share_preview(request, db, "collections", item)
        if preview is not None:
            return render_public_share(request, collection_id, preview, kind="collections")
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id)
    return render_collection(request, "collection.html", user, item=collection_detail(db, request, user, item),
                             can_manage=collections.can_manage(user, item))


@app.get("/collections/{collection_id}/cover")
def collection_cover(collection_id: str, request: Request, db: Session = Depends(get_db)):
    user = authorized_collection_token(request, db) if api_token_from_request(request) else current_user(request, db)
    if user is None or not user.can("library.view"):
        raise HTTPException(404, "Cover not found", headers=COLLECTION_HEADERS)
    item = collections.collection_for(db, user, collection_id)
    if item.cover_image is None:
        raise HTTPException(404, "Cover not found", headers=COLLECTION_HEADERS)
    return Response(item.cover_image, media_type="image/webp",
                    headers=COLLECTION_HEADERS | {"X-Content-Type-Options": "nosniff"})


@app.get("/collections/{collection_id}/edit", response_class=HTMLResponse)
def edit_collection_page(collection_id: str, request: Request, q: str = "", offset: int = 0,
                         db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id, manage=True)
    q, offset = q.strip()[:160], max(offset, 0)
    choices, more = collections.puzzle_choices(db, item, q, offset)
    next_query = urlencode({"q": q, "offset": offset + collections.PAGE_SIZE})
    return render_collection(
        request, "collection_edit.html", user, item=collection_manager_detail(db, user, item), q=q,
        tags=db.scalars(select(PuzzleTag).order_by(PuzzleTag.name)).all(), choices=choices,
        next_url=f"/collections/{item.id}/edit?{next_query}#add-puzzle" if more else None,
    )


def collection_form_settings(
    title: str = Form(..., max_length=160), description: str = Form("", max_length=2000),
    visibility: collections.Visibility = Form("restricted"), tag_ids: list[int] = Form(default_factory=list),
    viewers: str = Form("", max_length=9000),
):
    try:
        return collections.CollectionSettings(
            title=title, description=description, visibility=visibility,
            tag_ids=tag_ids, viewers=viewers.splitlines() if visibility == "restricted" else [],
        )
    except ValidationError as error:
        raise WebFormError("Check the name, tags, and viewer list before saving.") from error


def collection_form_user(request, db, csrf):
    user = require_web_user(request, db)
    if not isinstance(user, RedirectResponse):
        native_auth.require_csrf(request, csrf)
    return user


@app.post("/collections")
@app.post("/collections/{collection_id}/edit")
def save_collection(request: Request, collection_id: str = "", csrf: str = Form(""),
                    settings: collections.CollectionSettings = Depends(collection_form_settings),
                    db: Session = Depends(get_db)):
    user = collection_form_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id, manage=True) if collection_id else None
    item = collections.collection_settings(db, user, settings, item)
    return RedirectResponse(f"/collections/{item.id}/edit", 303)


@app.post("/collections/{collection_id}/entries")
def change_collection_entry(collection_id: str, request: Request, csrf: str = Form(""),
                            action: Literal["add", "up", "down", "remove"] = Form(...),
                            puzzle: str = Form("", max_length=26), entry_id: int = Form(0),
                            db: Session = Depends(get_db)):
    user = collection_form_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id, manage=True)
    collections.change_entry(db, user, item, puzzle if action == "add" else entry_id, action)
    return RedirectResponse(f"/collections/{item.id}/edit#entries", 303)


@app.post("/collections/{collection_id}/cover")
def change_collection_cover(collection_id: str, request: Request, csrf: str = Form(""),
                            action: Literal["upload", "remove"] = Form(...), image: UploadFile | None = File(None),
                            db: Session = Depends(get_db)):
    user = collection_form_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id, manage=True)
    if action == "upload" and image is None:
        raise WebFormError("Choose a cover image.", field="image")
    collections.set_cover(db, user, item, image if action == "upload" else None)
    return RedirectResponse(f"/collections/{item.id}/edit#cover", 303)


@app.post("/collections/{collection_id}/delete")
def delete_collection_page(collection_id: str, request: Request, csrf: str = Form(""),
                           confirm: bool = Form(False), db: Session = Depends(get_db)):
    user = collection_form_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id, manage=True)
    if not confirm:
        raise WebFormError("Confirm that you want to delete this collection.", field="confirm")
    collections.remove_collection(db, user, item)
    return RedirectResponse("/collections?scope=managed", 303)


@app.post("/collections/{collection_id}/bookmark")
def collection_bookmark_page(collection_id: str, request: Request, csrf: str = Form(""),
                             saved: bool = Form(...), db: Session = Depends(get_db)):
    user = collection_form_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    item = collections.collection_for(db, user, collection_id)
    collections.set_bookmark(db, item, user, saved)
    return RedirectResponse(f"/collections/{item.id}", 303)


@app.get("/api/collections", tags=["Collections"])
def api_collections(response: Response, q: str = "", tag: str = "", scope: collections.CollectionFilter = "discover",
                    offset: int = 0, user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Discover public collections or browse collections shared with, bookmarked by, or managed by the caller."""
    response.headers.update(COLLECTION_HEADERS)
    offset = max(offset, 0)
    items, more = collections.list_collections(db, user, q=q.strip()[:160], tag=tag.strip()[:80], scope=scope, offset=offset)
    return {"items": items, "next_offset": offset + collections.PAGE_SIZE if more else None}


@app.get("/api/collections/{collection_id}", tags=["Collections"])
def api_collection(collection_id: str, request: Request, response: Response,
                   user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Read eligible collection entries and the caller's progress."""
    response.headers.update(COLLECTION_HEADERS)
    item = collections.collection_for(db, user, collection_id)
    return collection_detail(db, request, user, item)


@app.get("/api/collections/{collection_id}/edit", tags=["Collections"])
def api_collection_editor(collection_id: str, response: Response, q: str = "", offset: int = 0,
                          user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Read management settings and search for eligible puzzles to add."""
    response.headers.update(COLLECTION_HEADERS)
    item = collections.collection_for(db, user, collection_id, manage=True)
    offset = max(offset, 0)
    choices, more = collections.puzzle_choices(db, item, q.strip()[:160], offset)
    return collection_manager_detail(db, user, item) | {
        "choices": choices, "next_offset": offset + collections.PAGE_SIZE if more else None,
    }


@app.post("/api/collections", status_code=201, tags=["Collections"])
def api_create_collection(settings: collections.CollectionSettings, response: Response,
                          user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Create a named collection owned by the caller."""
    response.headers.update(COLLECTION_HEADERS)
    return collection_manager_detail(db, user, collections.collection_settings(db, user, settings))


@app.put("/api/collections/{collection_id}", tags=["Collections"])
def api_save_collection(collection_id: str, settings: collections.CollectionSettings, response: Response,
                        user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Replace collection settings, tags, and restricted viewer grants."""
    response.headers.update(COLLECTION_HEADERS)
    item = collections.collection_for(db, user, collection_id, manage=True)
    return collection_manager_detail(db, user, collections.collection_settings(db, user, settings, item))


@app.post("/api/collections/{collection_id}/entries", status_code=204, tags=["Collections"])
def api_add_collection_entry(collection_id: str, entry: collections.CollectionEntryInput,
                             user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Append a puzzle to a collection."""
    item = collections.collection_for(db, user, collection_id, manage=True)
    collections.change_entry(db, user, item, entry.puzzle_id, "add")
    return Response(status_code=204)


@app.patch("/api/collections/{collection_id}/entries/{entry_id}", status_code=204, tags=["Collections"])
def api_change_collection_entry(collection_id: str, entry_id: int, edit: collections.CollectionEntryEdit,
                                user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Move a collection entry up or down, or remove it."""
    item = collections.collection_for(db, user, collection_id, manage=True)
    collections.change_entry(db, user, item, entry_id, edit.action)
    return Response(status_code=204)


@app.put("/api/collections/{collection_id}/cover", status_code=204, tags=["Collections"])
@app.delete("/api/collections/{collection_id}/cover", status_code=204, tags=["Collections"])
def api_update_collection_cover(collection_id: str, request: Request, image: UploadFile | None = File(None),
                                user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Set a collection cover from an image upload or remove it."""
    item = collections.collection_for(db, user, collection_id, manage=True)
    if request.method == "PUT" and image is None:
        raise WebFormError("Choose a cover image.", field="image")
    collections.set_cover(db, user, item, image if request.method == "PUT" else None)
    return Response(status_code=204)


@app.put("/api/collections/{collection_id}/bookmark", status_code=204, tags=["Collections"])
@app.delete("/api/collections/{collection_id}/bookmark", status_code=204, tags=["Collections"])
def api_collection_bookmark(collection_id: str, request: Request, user: User = Depends(collection_api_user),
                            db: Session = Depends(get_db)):
    """Set or remove the caller's bookmark."""
    item = collections.collection_for(db, user, collection_id)
    collections.set_bookmark(db, item, user, request.method == "PUT")
    return Response(status_code=204)


@app.delete("/api/collections/{collection_id}", status_code=204, tags=["Collections"])
def api_delete_collection(collection_id: str, user: User = Depends(collection_api_user), db: Session = Depends(get_db)):
    """Delete a collection and its memberships while preserving the puzzles."""
    item = collections.collection_for(db, user, collection_id, manage=True)
    collections.remove_collection(db, user, item)
    return Response(status_code=204)



@app.get("/puzzles/{puzzle_id}/thumbnail")
def library_thumbnail(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db) or api_user_from_token(request, db)
    puzzle = db.get(Puzzle, puzzle_id, options=[
        library_metadata(db), defer(Puzzle.print_payload), defer(Puzzle.play_payload), defer(Puzzle.solution_payload),
    ]) if user else None
    if puzzle is None or not (
        can_discover(user, puzzle) or (puzzle.archived_at and can_view(user, puzzle) and not puzzle_is_unlisted(puzzle))
    ) or not puzzle_access_granted(request, puzzle):
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    try:
        authorize_request(request, db, user)
        require_series_access(db, puzzle, user)
    except HTTPException as error:
        if error.status_code not in {401, 403, 423}:
            raise
        return Response(status_code=404, headers={"Cache-Control": "no-store"})

    data = puzzle_preview_artwork(db, puzzle)
    if data is None and puzzle.puzzle_type in DIAGRAM_TYPES and get_puzzle_type(puzzle.puzzle_type):
        data = diagram(puzzle_preview(puzzle, {}))
    if data is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return library_thumbnail_response(request, data, thumbnail_version(data))


def puzzle_preview_artwork(db: Session, puzzle: Puzzle) -> bytes | None:
    """Resolve the same approved artwork for library and social previews."""
    options = LIBRARY_ARTWORK_OPTIONS.get(puzzle.puzzle_type)
    if options:
        settings = db.execute(select(*options, PuzzleThumbnail.image).select_from(Puzzle)
                              .outerjoin(PuzzleThumbnail).where(Puzzle.id == puzzle.id)).mappings().one_or_none()
        if settings is None or not library_artwork_visible(puzzle, settings):
            return None
        custom_image = settings["image"]
    else:
        custom_image = db.scalar(select(PuzzleThumbnail.image).where(PuzzleThumbnail.puzzle_id == puzzle.id))
    if custom_image is not None:
        return custom_image

    module = get_puzzle_type(puzzle.puzzle_type)
    artwork = None
    if module and options:
        field = "image" if puzzle.puzzle_type == "jigsaw" else "line_art"
        source = Puzzle.play_payload[field].as_string().label("source")
        settings = db.execute(select(*options, source).where(Puzzle.id == puzzle.id)).mappings().one_or_none()
        if settings is not None and library_artwork_visible(puzzle, settings):
            artwork = embedded_artwork(settings["source"])
    elif module and module.social_preview_artwork:
        artwork = puzzle_artwork(module.social_preview_artwork, public_play_payload(puzzle))

    if artwork is not None:
        version = thumbnail_version(artwork)
        data = thumbnail(artwork, version)
        if data is not None:
            return data
    return None


def library_thumbnail_response(request: Request, data: bytes, version: str) -> Response:
    etag = f'"{version}"'
    headers = {
        "Cache-Control": "private, no-cache", "ETag": etag,
        "Vary": "Cookie, Authorization", "X-Content-Type-Options": "nosniff",
    }
    matches = request.headers.get("if-none-match", "").split(",")
    if any(tag.strip().removeprefix("W/") in {etag, "*"} for tag in matches):
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="image/webp", headers=headers)


def puzzle_creation_url(mode: str = "", puzzle_type: str = "", **params: str) -> str:
    if mode:
        params["mode"] = mode
    if puzzle_type:
        params["puzzle_type"] = puzzle_type
    return f"/generate?{urlencode(params)}" if params else "/generate"


def render_puzzle_creation(
    request: Request, db: Session, user: User, *, manual_mode: bool = False,
    requested_type: str = "", manual_form_error: str = "",
):
    available = list_enabled_puzzle_types(db)
    can_generate = user.can("puzzles.generate") and any(item.supports_generator for item in available)
    can_create = user.can("puzzles.create")
    manual_mode = manual_mode or (can_create and not can_generate)
    puzzle_types = available if manual_mode or can_create else [
        item for item in available if item.supports_generator
    ]
    if not manual_mode and not can_generate:
        puzzle_types = []
    can_set_metadata = can_owned(user, "puzzles", "metadata", user.id)
    selected = next((item for item in puzzle_types if item.slug == requested_type), None)
    if selected is None and not manual_mode:
        selected = next((item for item in puzzle_types if item.supports_generator), None)
    generate_type = selected.slug if selected and selected.supports_generator else ""
    return templates.TemplateResponse(
        request, "generate.html", {
            "current_user": user,
            "admin_layout": user.admin_layout if user.admin_layout in {"old", "new"} else "new",
            "section": "generate",
            "selected_puzzle": None,
            "manual_mode": manual_mode,
            "generate_available": can_generate,
            "manual_available": can_create and bool(available),
            "requested_puzzle_type": selected.slug if selected else "",
            "generate_url": puzzle_creation_url(puzzle_type=generate_type),
            "manual_url": puzzle_creation_url("manual", selected.slug if selected else ""),
            "manual_form_error": manual_form_error,
            "word_banks": word_bank_options(db) if not manual_mode else [],
            "categories": db.scalars(select(PuzzleCategory).order_by(PuzzleCategory.name)).all()
            if can_set_metadata and not manual_mode else [],
            "can_set_metadata": can_set_metadata,
            "puzzle_types": puzzle_types,
            "generation_schemas": puzzle_type_generation_schemas(db),
        },
        status_code=422 if manual_form_error else 200,
    )


@app.get("/generate", response_class=HTMLResponse)
def generate_page(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    mode = request.query_params.get("mode", "")
    requested_type = request.query_params.get("puzzle_type", "").strip()
    requested_config = get_puzzle_type(requested_type)
    if (
        not mode and user.can("puzzles.create") and requested_config is not None
        and is_puzzle_type_enabled(db, requested_type) and not requested_config.supports_generator
    ):
        return RedirectResponse(puzzle_creation_url("manual", requested_type), status_code=303)
    return render_puzzle_creation(
        request, db, user, manual_mode=mode == "manual", requested_type=requested_type,
    )


def create_web_puzzle_record(db: Session, user: User, **values) -> Puzzle:
    try:
        payload = PuzzleGenerateRequest(**values)
    except ValidationError as error:
        location = error.errors()[0]["loc"]
        field = str(location[0]) if location else ""
        raise WebFormError("Enter a valid value for this puzzle setting.", field=field) from error
    try:
        return create_puzzle_record(payload, db, creator=user)
    except HTTPException as error:
        if isinstance(error, WebFormError) or error.status_code not in {400, 422}:
            raise
        raise WebFormError(
            "Could not generate a puzzle with these settings. Check the puzzle type, source, and difficulty.",
            status_code=error.status_code,
        ) from error


def generation_schedule(publish: str, archive: str | None) -> tuple[datetime | None, datetime | None]:
    publish_at = parse_local_datetime(publish, "Publication date/time")
    archive_at = parse_local_datetime(archive or "", "Auto-archive date/time")
    if archive_at and publish_at and archive_at <= publish_at:
        raise WebFormError("Auto-archive must be after scheduled publication.", field="auto_archive_at")
    return publish_at, archive_at


@app.post("/admin/generate", include_in_schema=False)
@app.post("/web/puzzles/generate")
async def web_generate_puzzle(
    request: Request,
    puzzle_type: str = Form("word_search"),
    bank_id: int = Form(0),
    bank_ids: list[int] = Form(default=[]),
    word_bank_slugs: list[str] = Form(default=[]),
    theme: str = Form(""),
    difficulty: str = Form("easy"),
    seed: str = Form(""),
    completion_message: str = Form(""),
    visibility: str = Form("public"),
    access_password: str = Form(""),
    category_id: int = Form(0),
    tag_ids: list[int] = Form(default=[]),
    excluded_tag_ids: list[int] = Form(default=[]),
    auto_archive_at: str | None = Form(None),
    publish_at: str = Form(""),
    offline_allowed: bool = Form(True),
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle_type_config = get_puzzle_type(puzzle_type)
    if puzzle_type_config is None or not puzzle_type_config.supports_generator or not is_puzzle_type_enabled(db, puzzle_type):
        raise WebFormError("Choose an available puzzle type.", field="puzzle_type", status_code=400)
    needs_word_bank = "word_bank" in puzzle_type_config.source_requirements
    selected_bank_ids = bank_ids or ([bank_id] if bank_id else [])
    banks = []
    if needs_word_bank:
        banks = word_banks_for_ids(db, selected_bank_ids) if selected_bank_ids else word_banks_for_slugs(db, word_bank_slugs)
        if not banks and not selected_bank_ids and theme:
            banks = word_banks_for_slugs(db, [theme])
        if not banks:
            raise WebFormError("Choose an available word bank.", field="word_bank_slugs", status_code=404)
    if category_id or tag_ids:
        require_owned(user, "puzzles", "metadata", user.id)
    if category_id and db.get(PuzzleCategory, category_id) is None:
        raise WebFormError("Choose an available category.", field="category_id", status_code=404)
    generation_theme = ""
    if banks:
        generation_theme = word_bank_source_theme(banks)
    elif puzzle_type_config.theme_mode != "none":
        generation_theme = slugify(theme) if theme.strip() else puzzle_type_config.label
    form = await request.form()
    if "auto_archive_at" in form:
        require_owned(user, "puzzles", "schedule", user.id)
    if publish_at.strip():
        require_owned(user, "puzzles", "publish", user.id)
        require_owned(user, "puzzles", "schedule", user.id)
    schedule_at, archive_at = generation_schedule(publish_at, auto_archive_at)
    try:
        completion_message = normalize_completion_message(completion_message)
    except ValueError as error:
        raise WebFormError(str(error), field="completion_message") from error
    puzzle = create_web_puzzle_record(
        db, user,
        puzzle_type=puzzle_type,
        theme=generation_theme,
        word_bank_slugs=[bank.slug for bank in banks],
        difficulty=difficulty,
        excluded_tag_ids=excluded_tag_ids,
        seed=seed or None,
        generation_options=generation_options_from_form(form),
        completion_message=completion_message,
        visibility="unlisted" if visibility == "unlisted" else "public",
        access_password=access_password,
        publish_at=schedule_at,
        offline_allowed=offline_allowed,
    )
    source_category = banks[0].category_id if len(banks) == 1 else None
    source_tags = list(banks[0].tags) if len(banks) == 1 else []
    puzzle.category_id = category_id or source_category
    puzzle.tags = tags_for_ids(db, tag_ids) if tag_ids else source_tags
    if "auto_archive_at" in form and not puzzle_is_draft(puzzle):
        puzzle.auto_archive_at = archive_at
    if puzzle_is_published(puzzle):
        puzzle_notifications.queue_puzzle_publication(db, puzzle)
    db.commit()
    location = f"/puzzles/{puzzle.id}" if can_view(user, puzzle, play=True) else puzzle_creation_url(
        puzzle_type=puzzle_type, message="Puzzle generated.",
    )
    return RedirectResponse(location, status_code=303)


@app.post("/web/users")
def web_create_user(request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return RedirectResponse(url="/admin/users", status_code=303)


def plugin_management_context(db: Session) -> dict:
    status = package_status()
    github_access = plugin_github_access(db)
    installed = []
    for package_data in status["installed"]:
        package = read_manifest(Path(package_data["path"]))
        try:
            configuration = plugin_settings_view(db, package)
            configuration_error = ""
        except ValueError as error:
            configuration = {
                "values": {field["name"]: field.get("default") for field in package.settings},
                "secret_configured": {
                    field["name"]: False for field in package.settings if field["type"] == "secret"
                },
            }
            configuration_error = str(error)
            status["errors"][f"{package.slug}:settings"] = configuration_error
        installed.append({
            **package_data,
            "configuration": configuration,
            "diagnostic": (
                configuration_error
                if configuration_error
                else
                "Restart required to load the installed version."
                if package_data.get("restart_required")
                else "Loaded and available."
                if package_data.get("loaded")
                else "Installed but not loaded; check plugin load errors."
            ),
        })
    status["installed"] = installed
    installed_by_slug = {package["slug"]: package for package in installed}
    rollback_by_slug = {package["slug"]: package for package in status["rollbacks"]}
    official_slugs = {plugin["slug"] for plugin in status["official_catalog"]["plugins"]}
    disabled = disabled_puzzle_type_slugs(db)
    official = []
    for catalog_plugin in status["official_catalog"]["plugins"]:
        slug = catalog_plugin["slug"]
        installed = installed_by_slug.get(slug)
        loaded = LOADED_PACKAGES.get(slug)
        package_type = catalog_plugin.get("package_type", "puzzle")
        registered = loaded is not None if package_type == "content" else get_puzzle_type(slug) is not None
        official.append({
            **catalog_plugin,
            "installed": installed,
            "rollback": rollback_by_slug.get(slug),
            "loaded_version": loaded.version if loaded else None,
            "package_type": package_type,
            "registered": registered,
            "enabled": package_type == "content" or slug not in disabled,
            "source": "GitHub package" if loaded else "Unavailable",
            "restart_required": bool(installed and installed.get("restart_required")),
            "update_available": bool(installed and installed.get("version") != catalog_plugin["version"]),
        })
    return {
        **status,
        "github_access_configured": github_access["configured"],
        "github_access": github_access,
        "official": official,
        "custom_installed": [
            {**package, "enabled": package["slug"] not in disabled}
            for package in status["installed"]
            if package["slug"] not in official_slugs
        ],
        "rollback_by_slug": rollback_by_slug,
        "registered_count": len(list_puzzle_types()),
        "external_count": len(LOADED_PACKAGES),
        "external_slugs": sorted(LOADED_PACKAGES),
    }


def setup_context(
    request: Request,
    db: Session,
    user: User,
    *,
    revisit: bool,
    step: str | None = None,
    error: str = "",
    message: str = "",
) -> dict:
    selected_step = step if step in SETUP_STEPS else setup_saved_step(db)
    providers = list(db.scalars(select(OIDCProvider).order_by(OIDCProvider.display_name, OIDCProvider.id)))
    plugins = plugin_management_context(db)
    return {
        "request": request,
        "current_user": user,
        "revisit": revisit,
        "step": selected_step,
        "steps": SETUP_STEPS,
        "step_number": SETUP_STEPS.index(selected_step) + 1,
        "csrf_token": setup_csrf_token(request),
        "error": error,
        "message": message or request.query_params.get("message", ""),
        "instance": {
            "name": app_setting(db, "instance_name", "Puzzary"),
            "public_base_url": app_base_url(db),
            "timezone": app_setting(db, "instance_timezone", PUZZARY_TIMEZONE),
            "language": app_setting(db, "instance_language", "en"),
        },
        "login_mode": oidc_login_mode(db),
        "oidc_callback_url": oidc_callback_url(db),
        "oidc_providers": [oidc_provider_payload(provider, db) for provider in providers],
        "registration": registration_settings_view(db),
        "readiness": setup_readiness(db),
        "plugins": plugins,
        "module_errors": plugins.get("errors", []),
        "demo_enabled": demo_mode.settings(db).enabled,
        "setup_status": app_setting(db, SETUP_STATUS_KEY, "pending"),
    }


def render_setup_page(
    request: Request,
    db: Session,
    user: User,
    *,
    revisit: bool,
    step: str | None = None,
    error: str = "",
    message: str = "",
    status_code: int = 200,
):
    return templates.TemplateResponse(
        request,
        "setup.html",
        setup_context(request, db, user, revisit=revisit, step=step, error=error, message=message),
        status_code=status_code,
    )


def admin_context(
    request: Request,
    db: Session,
    user: User,
    section: str,
    selected_word: DictionaryWord | None = None,
    selected_word_bank: WordBank | None = None,
    selected_tag: PuzzleTag | None = None,
    selected_puzzle: Puzzle | None = None,
    manual_form_error: str = "",
    selected_issue: PublishedIssue | None = None,
) -> dict:
    puzzle_search = request.query_params.get("q", "").strip()[:120] if section == "puzzles" else ""
    puzzle_type_filter = request.query_params.get("puzzle_type", "").strip()[:40] if section == "puzzles" else ""
    puzzle_status = request.query_params.get("status", "any") if section == "puzzles" else "any"
    if puzzle_status not in {"any", "published", "scheduled", "draft", "archived"}:
        puzzle_status = "any"
    puzzle_sort = request.query_params.get("sort", "created_desc") if section == "puzzles" else "created_desc"
    if puzzle_sort not in {"created_desc", "created_asc", "title_asc", "title_desc"}:
        puzzle_sort = "created_desc"
    page_text = request.query_params.get("page", "1")[:6]
    puzzle_page = max(1, int(page_text)) if page_text.isdigit() else 1
    size_text = request.query_params.get("page_size", "25")
    puzzle_page_size = int(size_text) if size_text in {"10", "25", "50", "100"} else 25
    puzzle_statement = select(Puzzle)
    puzzle_conditions = []
    now = utcnow()
    draft_value = func.coalesce(Puzzle.puzzle_metadata["draft"].as_boolean(), False)
    if section == "puzzles":
        permissions = effective_permissions(user)
        has_any_scope = any(
            permission.startswith("puzzles.") and permission.endswith(".any")
            for permission in permissions
        )
        if not has_any_scope:
            access_conditions = []
            if any(
                permission.startswith("puzzles.") and permission.endswith(".own")
                for permission in permissions
            ):
                access_conditions.append(Puzzle.created_by_id == user.id)
            if "library.view" in permissions:
                access_conditions.append(
                    (Puzzle.archived_at.is_(None)) & (draft_value.is_(False))
                    & or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= now)
                )
            if "library.archived_view" in permissions:
                access_conditions.append(Puzzle.archived_at.is_not(None))
            puzzle_conditions.append(or_(*access_conditions) if access_conditions else Puzzle.id == "")
    if puzzle_search:
        match = f"%{puzzle_search}%"
        puzzle_conditions.append(or_(
            Puzzle.title.ilike(match), Puzzle.id.ilike(match), Puzzle.theme.ilike(match),
            Puzzle.puzzle_type.ilike(match), Puzzle.difficulty.ilike(match),
        ))
    if puzzle_type_filter:
        puzzle_conditions.append(Puzzle.puzzle_type == puzzle_type_filter)
    if puzzle_status == "archived":
        puzzle_conditions.append(Puzzle.archived_at.is_not(None))
    elif puzzle_status == "draft":
        puzzle_conditions.extend((Puzzle.archived_at.is_(None), draft_value.is_(True)))
    elif puzzle_status == "scheduled":
        puzzle_conditions.extend((Puzzle.archived_at.is_(None), draft_value.is_(False), Puzzle.publish_at > now))
    elif puzzle_status == "published":
        puzzle_conditions.extend((
            Puzzle.archived_at.is_(None), draft_value.is_(False),
            or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= now),
        ))
    if puzzle_conditions:
        puzzle_statement = puzzle_statement.where(*puzzle_conditions)
    order = {
        "created_desc": (desc(Puzzle.created_at), desc(Puzzle.id)),
        "created_asc": (Puzzle.created_at, Puzzle.id),
        "title_asc": (Puzzle.title, Puzzle.id),
        "title_desc": (desc(Puzzle.title), desc(Puzzle.id)),
    }[puzzle_sort]
    puzzle_total = (
        db.scalar(select(func.count(Puzzle.id)).where(*puzzle_conditions)) or 0
        if section in {"dashboard", "puzzles"} else 0
    )
    if section == "puzzles":
        puzzle_page = min(puzzle_page, max(1, math.ceil(puzzle_total / puzzle_page_size)))
        puzzle_statement = puzzle_statement.options(
            defer(Puzzle.print_payload), defer(Puzzle.play_payload), defer(Puzzle.solution_payload),
            selectinload(Puzzle.tags), joinedload(Puzzle.category), selectinload(Puzzle.guest_links),
        ).order_by(*order).offset((puzzle_page - 1) * puzzle_page_size).limit(puzzle_page_size)
    elif section == "dashboard":
        puzzle_statement = puzzle_statement.options(
            defer(Puzzle.print_payload), defer(Puzzle.play_payload), defer(Puzzle.solution_payload),
            joinedload(Puzzle.word_bank).load_only(WordBank.name),
        ).order_by(desc(Puzzle.created_at), desc(Puzzle.id)).limit(100)
    puzzles = db.scalars(puzzle_statement).all() if section in {"dashboard", "puzzles"} else []
    puzzles = [p for p in puzzles if can_view(user, p) or can_owned(user, 'puzzles', 'edit', p.created_by_id)]
    if section == "dashboard":
        total, archived = db.execute(select(func.count(Puzzle.id), func.count(Puzzle.archived_at))).one()
        puzzle_totals = {"all": total, "live": total - archived, "archived": archived}
    else:
        puzzle_totals = {"all": puzzle_total, "live": 0, "archived": 0}
    needs_word_banks = section in {"dashboard", "word_banks", "puzzle_edit"}
    all_word_banks = db.scalars(select(WordBank).order_by(WordBank.name)).all() if needs_word_banks else []
    word_banks = [bank for bank in all_word_banks if bank.archived_at is None]
    categories = db.scalars(select(PuzzleCategory).order_by(PuzzleCategory.name)).all() if section in {
        "puzzles", "puzzle_edit", "word_banks", "word_bank_detail"
    } else []
    tag_statement = select(PuzzleTag).order_by(PuzzleTag.tag_type, PuzzleTag.name)
    page_value = request.query_params.get("page", "1")[:6]
    list_page = max(1, int(page_value)) if page_value.isdigit() else 1
    tag_search = request.query_params.get("q", "").strip()[:120]
    tag_type_filter = request.query_params.get("type", "").strip()[:80]
    tag_total = 0
    tag_type_counts = {}
    if section == "tags":
        count_statement = select(func.count(PuzzleTag.id))
        tag_type_counts = dict(db.execute(select(PuzzleTag.tag_type, func.count()).group_by(PuzzleTag.tag_type)).all())
        conditions = []
        if tag_search:
            conditions.append(PuzzleTag.name.icontains(tag_search, autoescape=True))
        if tag_type_filter:
            conditions.append(PuzzleTag.tag_type == tag_type_filter)
        tag_total = db.scalar(count_statement.where(*conditions)) or 0
        list_page = min(list_page, max(1, (tag_total + 199) // 200))
        tag_statement = tag_statement.where(*conditions).offset((list_page - 1) * 200).limit(200)
    tags = db.scalars(tag_statement).all() if section == "tags" else [selected_tag] if selected_tag else []
    tag_groups: dict[str, list[PuzzleTag]] = {}
    tag_usage = tag_usage_counts(db, tags)
    tag_relationships = {}
    relationship_last_page = 1
    if selected_tag is not None:
        usage = tag_usage[selected_tag.id]
        relationship_last_page = max(1, math.ceil(max(usage[kind] for kind in (
            "words", "definitions", "word_banks", "puzzles",
        )) / 50))
        list_page = min(list_page, relationship_last_page)
        tag_relationships = tag_relationship_page(db, selected_tag.id, (list_page - 1) * 50, 50)
    for tag in tags:
        tag_groups.setdefault(tag.tag_type or "General", []).append(tag)
    needs_activity = user.can("activity.view")
    activity_events = db.scalars(
        select(PuzzleActivityEvent)
        .options(selectinload(PuzzleActivityEvent.puzzle), selectinload(PuzzleActivityEvent.user))
        .order_by(desc(PuzzleActivityEvent.created_at), desc(PuzzleActivityEvent.id))
        .limit(50)
    ).all() if needs_activity and section == "activity" else []
    attempts = db.scalars(select(PuzzleAttempt).options(joinedload(PuzzleAttempt.puzzle).load_only(Puzzle.title))
                          .order_by(desc(PuzzleAttempt.created_at)).limit(5 if section == "dashboard" else 20)
                          ).all() if needs_activity and section in {"dashboard", "activity"} else []
    progress_rows = db.scalars(select(PuzzleProgress).order_by(desc(PuzzleProgress.updated_at)).limit(20)
                               ).all() if needs_activity and section == "activity" else []
    photos = db.scalars(select(PuzzlePhoto).options(joinedload(PuzzlePhoto.puzzle).load_only(Puzzle.title))
                        .order_by(desc(PuzzlePhoto.created_at)).limit(3 if section == "dashboard" else 20)
                        ).all() if needs_activity and section in {"dashboard", "activity"} else []
    dictionary_words = []
    dictionary_page = list_page
    dictionary_search = request.query_params.get("q", "").strip()[:80]
    dictionary_total = 0
    if section == "dictionary":
        statement = dictionary_statement(include_properties=False)
        count_statement = select(func.count(DictionaryWord.id))
        if dictionary_search:
            match = DictionaryWord.display_text.icontains(dictionary_search, autoescape=True) | DictionaryWord.word.icontains(dictionary_search, autoescape=True)
            statement = statement.where(match)
            count_statement = count_statement.where(match)
        dictionary_total = db.scalar(count_statement) or 0
        dictionary_page = min(dictionary_page, max(1, (dictionary_total + 99) // 100))
        statement = statement.offset((dictionary_page - 1) * 100).limit(100)
        dictionary_words = db.scalars(statement).all()
    recent_words = db.scalars(select(DictionaryWord).options(
        selectinload(DictionaryWord.definitions).load_only(DictionaryDefinition.archived_at),
    ).order_by(desc(DictionaryWord.created_at)).limit(8)).all() if section == "dashboard" else []
    recent_word_banks = db.scalars(select(WordBank).order_by(desc(WordBank.created_at)).limit(8)).all() if section == "dashboard" else []
    dictionary_import_sources = db.scalars(select(DictionaryImportSource).order_by(DictionaryImportSource.name)).all() if section == "dictionary" else []
    admin_users = db.scalars(select(User).where(
        User.registration_source.is_distinct_from(DELETED_USER_SOURCE),
    ).order_by(User.display_name)).all() if section == "users" else []
    if not user.can('users.view'):
        admin_users = []
    bank_counts = word_bank_entry_counts(db, all_word_banks) if section in {"dashboard", "word_banks"} else {}
    bank_entries = []
    bank_entry_count = 0
    bank_last_page = 1
    if selected_word_bank is not None:
        bank_entry_count = word_bank_entry_counts(db, [selected_word_bank])[selected_word_bank.id]
        bank_last_page = max(1, math.ceil(bank_entry_count / 50))
        list_page = min(list_page, bank_last_page)
        bank_entries = admin_bank_entry_page(db, selected_word_bank, (list_page - 1) * 50, 50)
    dashboard_review = dashboard_review_context(db, puzzles, all_word_banks, bank_counts) if section == "dashboard" else {}
    series = db.scalars(select(PuzzleSeries).order_by(desc(PuzzleSeries.updated_at), PuzzleSeries.title)).all() if section == "series" else []
    series = [item for item in series if series_admin_bypass(user, item)]
    effective_base_url = app_base_url(db)
    transport_warnings = list(TRANSPORT_CONFIG.warnings)
    if effective_base_url.lower().startswith("https://") and not TRANSPORT_CONFIG.secure_cookies:
        transport_warnings.append(
            "The public URL is HTTPS but session cookies are not Secure. Set APP_BASE_URL to this HTTPS origin or PUZZARY_SECURE_COOKIES=true, then restart Puzzary."
        )
    if (TRANSPORT_CONFIG.native_tls or TRANSPORT_CONFIG.https_redirect) and not effective_base_url.lower().startswith("https://"):
        transport_warnings.append("TLS or HTTPS redirect is enabled, but the saved public base URL still uses HTTP.")
    settings_context = {}
    oidc_roles = []
    oidc_safe_roles = []
    oidc_account_groups = []
    oidc_claim_preview = None
    if section == "settings":
        settings_context = {
            "public_base_url": effective_base_url,
            "default_base_url": DEFAULT_APP_BASE_URL,
            "oidc_login_mode": oidc_login_mode(db),
            "oidc_callback_url": oidc_callback_url(db),
            "oidc_providers": [
                oidc_provider_payload(provider, db)
                for provider in db.scalars(select(OIDCProvider).order_by(OIDCProvider.display_name, OIDCProvider.id))
            ],
            "registration": registration_settings_view(db),
            "disabled_puzzle_types": sorted(disabled_puzzle_type_slugs(db)),
            "transport": {
                "native_tls": TRANSPORT_CONFIG.native_tls,
                "trusted_proxy_count": len(TRANSPORT_CONFIG.trusted_proxies),
                "https_redirect": TRANSPORT_CONFIG.https_redirect,
                "secure_cookies": TRANSPORT_CONFIG.secure_cookies,
                "warnings": transport_warnings,
            },
        }
        oidc_roles = db.scalars(select(PermissionRole).order_by(PermissionRole.name)).all()
        oidc_safe_roles = [role for role in oidc_roles if set(role.permissions or []) <= PLAYER]
        oidc_account_groups = db.scalars(select(AccountGroup).order_by(AccountGroup.name)).all()
        oidc_claim_preview = request.session.pop("oidc_claim_preview", None)
    needs_generation = section == "puzzle_edit"
    issue_editor = section == "publishing" and (
        (selected_issue is not None and not selected_issue.published_at)
        or (selected_issue is None and request.query_params.get("new"))
    )
    publishing_choices = admin_puzzle_choices(db, user, "publishing") if issue_editor else {}
    issue_puzzle_ids = [module["puzzle_id"] for module in selected_issue.modules
                        if module.get("kind") == "puzzle" and module.get("puzzle_id")] if selected_issue and issue_editor else []
    return {
        "request": request,
        "current_user": user,
        "admin_layout": user.admin_layout if user.admin_layout in {"old", "new"} else "new",
        "section": section,
        "now_utc": utcnow(),
        "issues": [i for i in db.scalars(select(PublishedIssue).options(defer(PublishedIssue.snapshot))
                                        .order_by(desc(PublishedIssue.created_at))) if can_owned(user,'issues','edit',i.created_by_id)]
        if section == "publishing" and not selected_issue and not issue_editor else [],
        "series": series,
        "selected_series": None,
        "selected_issue": selected_issue,
        "publishing_choices": publishing_choices,
        "publishing_puzzle_data": publishing_choices.get("items", []) + (
            admin_puzzle_choices(db, user, "publishing", ids=issue_puzzle_ids)["items"] if issue_puzzle_ids else []
        ),
        "app_settings": settings_context,
        "oidc_roles": oidc_roles,
        "oidc_safe_roles": oidc_safe_roles,
        "oidc_account_groups": oidc_account_groups,
        "oidc_claim_preview": oidc_claim_preview,
        "puzzles": puzzles,
        "puzzle_total": puzzle_total,
        "puzzle_page": puzzle_page,
        "puzzle_page_size": puzzle_page_size,
        "puzzle_has_more": puzzle_page * puzzle_page_size < puzzle_total,
        "puzzle_search": puzzle_search,
        "puzzle_type_filter": puzzle_type_filter,
        "puzzle_status_filter": puzzle_status,
        "puzzle_sort": puzzle_sort,
        "puzzle_totals": puzzle_totals,
        "live_puzzles": [puzzle for puzzle in puzzles if puzzle.archived_at is None],
        "archived_puzzles": [puzzle for puzzle in puzzles if puzzle.archived_at is not None],
        "all_word_banks": all_word_banks,
        "word_banks": word_banks,
        "word_bank_entries": bank_entries,
        "bank_entry_count": bank_entry_count,
        "bank_last_page": bank_last_page,
        "word_bank_counts": bank_counts,
        "dictionary_page": dictionary_page,
        "dictionary_search": dictionary_search,
        "dictionary_total": dictionary_total,
        "dictionary_has_more": dictionary_page * 100 < dictionary_total,
        "categories": categories,
        "tags": tags,
        "tag_groups": tag_groups,
        "tag_usage": tag_usage,
        "tag_relationships": tag_relationships,
        "relationship_last_page": relationship_last_page,
        "tag_page": list_page,
        "tag_search": tag_search,
        "tag_type_filter": tag_type_filter,
        "tag_type_counts": tag_type_counts,
        "tag_total": tag_total,
        "tag_has_more": list_page * 200 < tag_total,
        "attempts": attempts,
        "activity_events": activity_events,
        "progress_rows": progress_rows,
        "photos": photos,
        "dictionary_words": dictionary_words,
        "recent_words": recent_words,
        "recent_word_banks": recent_word_banks,
        "dictionary_import_sources": dictionary_import_sources,
        "admin_users": admin_users,
        "user_invite_base_url": effective_base_url if section == "users" else "",
        "user_invite_email_available": section == "users" and user.can("users.create")
        and registration_mail_ready(db) and registration_public_url_safe(db),
        "dashboard_review": dashboard_review,
        "core_updates": core_updates.update_status(db) if section == "dashboard" and user.can("settings.manage") else None,
        "selected_word": selected_word,
        "selected_word_bank": selected_word_bank,
        "selected_tag": selected_tag,
        "selected_puzzle": selected_puzzle,
        "manual_form_error": manual_form_error,
        "puzzle_import_request_id": secrets.token_urlsafe(18),
        "puzzle_types": list_enabled_puzzle_types(db) if needs_generation else [],
        "all_puzzle_types": list_puzzle_types(),
        "generation_schemas": puzzle_type_generation_schemas(db) if needs_generation else {},
        "plugin_management": plugin_management_context(db) if section == "plugins" else {},
    }


def render_admin(
    request: Request,
    db: Session,
    section: str,
    selected_word: DictionaryWord | None = None,
    selected_word_bank: WordBank | None = None,
    selected_tag: PuzzleTag | None = None,
    selected_puzzle: Puzzle | None = None,
    manual_form_error: str = "",
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    context = admin_context(
        request, db, user, section, selected_word, selected_word_bank, selected_tag, selected_puzzle, manual_form_error,
    )
    if section == "puzzle_edit" and selected_puzzle is not None:
        context["thumbnail_exists"] = db.scalar(select(PuzzleThumbnail.puzzle_id).where(
            PuzzleThumbnail.puzzle_id == selected_puzzle.id,
        )) is not None
        context["thumbnail_csrf"] = native_auth.csrf_token(request)
    return templates.TemplateResponse(request, "admin.html", context)


def admin_puzzle_choices(db, user, purpose, query="", offset=0, ids=None):
    page_size = 30
    meta = Puzzle.puzzle_metadata
    statement = select(Puzzle).options(load_only(
        Puzzle.title, Puzzle.puzzle_type, Puzzle.archived_at, Puzzle.publish_at,
        Puzzle.puzzle_metadata, Puzzle.access_password_hash, Puzzle.created_by_id,
    )).where(Puzzle.archived_at.is_(None), func.coalesce(meta["draft"].as_boolean(), False).is_(False))
    if not user.can("puzzles.edit.any"):
        visible = []
        if user.can("puzzles.edit.own"):
            visible.append(Puzzle.created_by_id == user.id)
        if user.can("library.view"):
            visible.append(or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= utcnow()))
            if user.can("puzzles.drafts.any"):
                visible.append(Puzzle.publish_at > utcnow())
            elif user.can("puzzles.drafts.own"):
                visible.append((Puzzle.publish_at > utcnow()) & (Puzzle.created_by_id == user.id))
        statement = statement.where(or_(*visible) if visible else Puzzle.id == "")
    if purpose == "publishing":
        printable = [p.slug for p in list_puzzle_types() if p.supports_print and not p.digital_only]
        statement = statement.where(
            or_(Puzzle.publish_at.is_(None), Puzzle.publish_at <= utcnow()),
            Puzzle.puzzle_type.in_(printable),
            or_(Puzzle.access_password_hash.is_(None), Puzzle.access_password_hash == ""),
            func.coalesce(meta["hidden"].as_boolean(), False).is_(False),
            func.lower(func.coalesce(meta["visibility"].as_string(), "")).not_in(("hidden", "unlisted", "private")),
        )
    if query:
        statement = statement.where(or_(
            Puzzle.title.icontains(query, autoescape=True), Puzzle.puzzle_type.icontains(query, autoescape=True),
            Puzzle.id.icontains(query, autoescape=True),
        ))
    if ids is not None:
        statement = statement.where(Puzzle.id.in_(ids))
    rows = db.scalars(statement.order_by(desc(Puzzle.created_at), desc(Puzzle.id))
                      .offset(offset).limit(page_size + 1)).all()
    items = []
    for puzzle in rows[:page_size]:
        if can_view(user, puzzle) or can_owned(user, "puzzles", "edit", puzzle.created_by_id):
            state = puzzle_publication_state(puzzle)
            if state not in {"published", "scheduled"}:
                continue
            if purpose == "publishing" and (state != "published" or puzzle_is_unlisted(puzzle)):
                continue
            label = f"{puzzle.title} / {puzzle.puzzle_type}"
            if state == "scheduled":
                label = f"{label} / scheduled {local_datetime_label(puzzle.publish_at)}"
            items.append({"id": puzzle.id, "title": puzzle.title, "puzzle_type": puzzle.puzzle_type, "label": label})
    return {"items": items, "has_more": len(rows) > page_size, "offset": offset}


@app.get("/admin/puzzle-options")
def admin_puzzle_options(request: Request, purpose: Literal["series", "publishing"],
                         q: str = "", offset: int = 0, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        raise HTTPException(401, "Sign in again to search puzzles.")
    return admin_puzzle_choices(db, user, purpose, q.strip()[:120], min(1_000_000, max(0, offset)))


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "dashboard")


@app.post("/admin/layout")
def admin_layout_preference(
    request: Request,
    layout: str = Form(...),
    return_to: str = Form("/admin"),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if layout not in {"old", "new"}:
        raise HTTPException(422, "Choose the old or new admin layout")
    user.admin_layout = layout
    db.commit()
    parsed = urlparse(return_to)
    destination = parsed.path if not parsed.scheme and not parsed.netloc and parsed.path.startswith("/admin") else "/admin"
    if parsed.query:
        destination += f"?{parsed.query}"
    return RedirectResponse(destination, status_code=303)


@app.get("/admin/puzzles", response_class=HTMLResponse)
def admin_puzzles_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "puzzles")


def managed_series(db: Session, user, series_id: str) -> PuzzleSeries:
    series = db.get(PuzzleSeries, series_id)
    if series is None:
        raise HTTPException(404, "Puzzle series not found")
    if not series_admin_bypass(user, series):
        raise HTTPException(403, "Puzzle metadata permission required")
    return series


def write_series_positions(db: Session, entries: list[PuzzleSeriesEntry]) -> None:
    for position, entry in enumerate(entries, start=1):
        entry.position = -position
    db.flush()
    for position, entry in enumerate(entries, start=1):
        entry.position = position


@app.get("/admin/series", response_class=HTMLResponse)
def admin_series_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "series")


@app.get("/admin/series/{series_id}", response_class=HTMLResponse)
def admin_series_detail(series_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    series = managed_series(db, user, series_id)
    context = admin_context(request, db, user, "series")
    context["selected_series"] = series
    context["series_choices"] = admin_puzzle_choices(db, user, "series")
    return templates.TemplateResponse(request, "admin.html", context)


@app.post("/admin/series")
def admin_create_series(
    request: Request,
    title: str = Form(...),
    description: str = Form(""),
    require_previous: bool = Form(False),
    group_progression: str = Form("shared"),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not (user.can("puzzles.metadata.own") or user.can("puzzles.metadata.any")):
        raise HTTPException(403, "Puzzle metadata permission required")
    clean_title = title.strip()
    if not clean_title or len(clean_title) > 160:
        raise HTTPException(422, "Enter a series title of at most 160 characters")
    if group_progression not in {"shared", "individual"}:
        raise HTTPException(422, "Choose shared or individual Group Solve progression")
    series = PuzzleSeries(
        id=uuid.uuid4().hex[:24], title=clean_title, description=description.strip()[:2000],
        require_previous=require_previous, group_progression=group_progression, created_by_id=user.id,
    )
    db.add(series)
    audit(db, user, "puzzle_series", series.id, "series.created", {}, {
        "title": series.title, "require_previous": require_previous, "group_progression": group_progression,
    })
    db.commit()
    return RedirectResponse(f"/admin/series/{series.id}", status_code=303)


@app.post("/admin/series/{series_id}")
def admin_update_series(
    series_id: str,
    request: Request,
    title: str = Form(...),
    description: str = Form(""),
    require_previous: bool = Form(False),
    group_progression: str = Form("shared"),
    public_share_preview: bool | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    series = managed_series(db, user, series_id)
    clean_title = title.strip()
    if not clean_title or len(clean_title) > 160 or group_progression not in {"shared", "individual"}:
        raise HTTPException(422, "Enter a valid title and Group Solve progression")
    before = {"title": series.title, "require_previous": series.require_previous, "group_progression": series.group_progression}
    series.title = clean_title
    series.description = description.strip()[:2000]
    series.require_previous = require_previous
    series.group_progression = group_progression
    if public_share_preview is not None:
        require_owned(user, "puzzles", "publish", series.created_by_id)
        series.public_share_preview = public_share_preview
    audit(db, user, "puzzle_series", series.id, "series.updated", before, {
        "title": series.title, "require_previous": require_previous, "group_progression": group_progression,
    })
    db.commit()
    return RedirectResponse(f"/admin/series/{series.id}", status_code=303)


@app.post("/admin/series/{series_id}/entries")
def admin_add_series_entry(
    series_id: str,
    request: Request,
    puzzle_id: str = Form(...),
    completion_message: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    series = managed_series(db, user, series_id)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None or puzzle.archived_at is not None or puzzle_publication_state(puzzle) not in {"scheduled", "published"}:
        raise HTTPException(409, "Only scheduled or published active puzzles can be added to a series")
    require_owned(user, "puzzles", "metadata", puzzle.created_by_id)
    if any(entry.puzzle_id == puzzle.id for entry in series.entries):
        raise HTTPException(409, "That puzzle is already in this series")
    entry = PuzzleSeriesEntry(
        series_id=series.id, puzzle_id=puzzle.id,
        position=max((item.position for item in series.entries), default=0) + 1,
        completion_message=completion_message.strip()[:500],
    )
    db.add(entry)
    audit(db, user, "puzzle_series", series.id, "series.entry_added", {}, {"puzzle_id": puzzle.id})
    db.commit()
    return RedirectResponse(f"/admin/series/{series.id}", status_code=303)


@app.post("/admin/series/{series_id}/entries/{entry_id}")
def admin_update_series_entry(
    series_id: str,
    entry_id: int,
    request: Request,
    action: str = Form("save"),
    completion_message: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    series = managed_series(db, user, series_id)
    entry = next((item for item in series.entries if item.id == entry_id), None)
    if entry is None:
        raise HTTPException(404, "Series entry not found")
    ordered = sorted(series.entries, key=lambda item: (item.position, item.id))
    index = ordered.index(entry)
    if action == "remove":
        db.delete(entry)
        ordered.remove(entry)
        db.flush()
    elif action in {"up", "down"}:
        target = index - 1 if action == "up" else index + 1
        if 0 <= target < len(ordered):
            ordered[index], ordered[target] = ordered[target], ordered[index]
    elif action == "save":
        entry.completion_message = completion_message.strip()[:500]
    else:
        raise HTTPException(422, "Unknown series entry action")
    write_series_positions(db, ordered)
    audit(db, user, "puzzle_series", series.id, f"series.entry_{action}", {}, {"puzzle_id": entry.puzzle_id})
    db.commit()
    return RedirectResponse(f"/admin/series/{series.id}", status_code=303)


@app.post("/admin/series/{series_id}/archive")
def admin_archive_series(series_id: str, request: Request, restore: bool = Form(False), db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    series = managed_series(db, user, series_id)
    series.archived_at = None if restore else utcnow()
    audit(db, user, "puzzle_series", series.id, "series.restored" if restore else "series.archived", {}, {})
    db.commit()
    return RedirectResponse("/admin/series", status_code=303)


@app.get("/admin/puzzles/manual", include_in_schema=False)
def admin_manual_puzzle_page(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return RedirectResponse(
        puzzle_creation_url("manual", request.query_params.get("puzzle_type", "").strip()), status_code=303,
    )


@app.get("/admin/puzzles/{puzzle_id}/edit", response_class=HTMLResponse)
def admin_edit_puzzle_page(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    return render_admin(request, db, "puzzle_edit", selected_puzzle=puzzle)


def revision_header(revision, editor_name):
    return {
        "number": revision.number,
        "state": revision.state,
        "editor": editor_name,
        "timestamp": revision.created_at.isoformat(),
        "note": revision.note,
        "restored_from": revision.restored_from,
        "play_version": revision.play_version,
    }


def revision_history(db, puzzle_id, before):
    query = select(PuzzleRevision, User.display_name).outerjoin(
        User, User.id == PuzzleRevision.editor_id,
    ).where(PuzzleRevision.puzzle_id == puzzle_id)
    if before is not None:
        query = query.where(PuzzleRevision.number < before)
    entries = db.execute(query.order_by(PuzzleRevision.number.desc()).limit(31)).all()
    items = [revision_header(revision, editor) for revision, editor in entries[:30]]
    return items, items[-1]["number"] if len(entries) > 30 else None


def get_puzzle_revision(db, puzzle_id, number):
    revision = db.get(PuzzleRevision, (puzzle_id, number))
    if revision is None:
        raise HTTPException(404, "Puzzle revision not found")
    return revision


def revision_detail(db, puzzle, number, compare):
    revision = get_puzzle_revision(db, puzzle.id, number)
    after = revisions.unpack(revision)
    previous = get_puzzle_revision(db, puzzle.id, compare) if compare is not None else db.scalar(
        select(PuzzleRevision).where(PuzzleRevision.puzzle_id == puzzle.id, PuzzleRevision.number < number)
        .order_by(PuzzleRevision.number.desc()).limit(1)
    )
    editor = db.get(User, revision.editor_id) if revision.editor_id is not None else None
    detail = revision_header(revision, editor.display_name if editor else None)
    head = after if number == puzzle.revision_number else revisions.unpack(
        get_puzzle_revision(db, puzzle.id, puzzle.revision_number)
    )
    detail.update(
        preview={key: after[key] for key in ("title", "puzzle_type", "theme", "difficulty", "prompt", "hints")},
        compared_to=previous.number if previous else None,
        changes=revisions.revision_changes(revisions.unpack(previous), after) if previous else [],
        changes_gameplay=not revisions.gameplay_compatible(head, after),
    )
    return detail, after


def can_restore_puzzle(user, puzzle):
    return puzzle_is_draft(puzzle) or can_owned(user, "puzzles", "publish", puzzle.created_by_id)


def render_revision_history(request, db, user, puzzle_id, number=None, compare=None, before=None):
    puzzle = db.get(Puzzle, puzzle_id)
    history, next_before = revision_history(db, puzzle_id, before)
    detail, diagram_uri = None, ""
    if number is not None:
        detail, snapshot = revision_detail(db, puzzle, number, compare)
        kind = snapshot["puzzle_type"]
        if kind in DIAGRAM_TYPES:
            preview = extra_preview(kind, snapshot["play_payload"] or {})
        elif kind in {"crossword", "cross_equations", "sudoku", "word_search", "word_pyramid"}:
            preview = puzzle_preview(SimpleNamespace(id=puzzle.id, **snapshot), {})
        else:
            preview = None
        if preview:
            diagram_uri = "data:image/webp;base64," + base64.b64encode(diagram(preview)).decode("ascii")
    return templates.TemplateResponse(request, "puzzle_revisions.html", {
        "current_user": user, "puzzle": puzzle, "publication_state": puzzle_publication_state(puzzle),
        "history": history, "next_before": next_before, "detail": detail, "diagram_uri": diagram_uri,
        "can_restore": can_restore_puzzle(user, puzzle), "csrf": native_auth.csrf_token(request),
    }, headers={"Cache-Control": "private, no-store"})


@app.get("/admin/puzzles/{puzzle_id}/revisions")
def admin_puzzle_revisions(puzzle_id: str, request: Request, before: int | None = None,
                           db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return render_revision_history(request, db, user, puzzle_id, before=before)


@app.get("/admin/puzzles/{puzzle_id}/revisions/{number}")
def admin_puzzle_revision_preview(puzzle_id: str, number: int, request: Request, compare: int | None = None,
                                  db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return render_revision_history(request, db, user, puzzle_id, number, compare)


def restore_puzzle_revision(db, user, puzzle_id, number, expected_head, change_note):
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    require_owned(user, "puzzles", "edit", puzzle.created_by_id)
    if not can_restore_puzzle(user, puzzle):
        raise HTTPException(403, "Publishing permission is required to restore a non-draft puzzle.")
    if expected_head != puzzle.revision_number:
        raise HTTPException(409, "The puzzle was edited. Reopen the revision preview before restoring.")
    revision = get_puzzle_revision(db, puzzle_id, number)
    revisions.restore(db, puzzle, revision, user.id, change_note)
    if not puzzle_is_draft(puzzle):
        error = manual_puzzle_publish_error(db, puzzle)
        if error:
            raise HTTPException(422, f"This revision cannot be used for a published puzzle. {error}")
    audit(db, user, "puzzle", puzzle_id, "puzzle.revision_restored",
          {"revision": expected_head}, {"revision": expected_head + 1, "restored_from": number})
    db.commit()
    return puzzle.revision_number


@app.post("/admin/puzzles/{puzzle_id}/revisions/{number}/restore")
def admin_restore_puzzle_revision(
    puzzle_id: str, number: int, request: Request, csrf: str = Form(""),
    expected_head: int = Form(...), change_note: str = Form(""), db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    native_auth.require_csrf(request, csrf)
    head = restore_puzzle_revision(db, user, puzzle_id, number, expected_head, change_note)
    return RedirectResponse(f"/admin/puzzles/{puzzle_id}/revisions/{head}", status_code=303)


@app.get("/api/admin/puzzles/{puzzle_id}/revisions")
def api_puzzle_revisions(puzzle_id: str, request: Request, before: int | None = None,
                         db: Session = Depends(get_db)):
    require_admin_api(request, db)
    items, next_before = revision_history(db, puzzle_id, before)
    return JSONResponse({"revisions": items, "next_before": next_before}, headers={"Cache-Control": "private, no-store"})


@app.get("/api/admin/puzzles/{puzzle_id}/revisions/{number}")
def api_puzzle_revision_preview(puzzle_id: str, number: int, request: Request, compare: int | None = None,
                                db: Session = Depends(get_db)):
    require_admin_api(request, db)
    detail, _ = revision_detail(db, db.get(Puzzle, puzzle_id), number, compare)
    return JSONResponse(detail, headers={"Cache-Control": "private, no-store"})


@app.post("/api/admin/puzzles/{puzzle_id}/revisions/{number}/restore")
def api_restore_puzzle_revision(
    puzzle_id: str, number: int, payload: PuzzleRevisionRestore, request: Request, db: Session = Depends(get_db),
):
    user = require_admin_api(request, db)
    if not getattr(request.state, "puzzary_api_authenticated", False):
        native_auth.require_csrf(request, request.headers.get("X-Puzzary-CSRF", ""))
    head = restore_puzzle_revision(db, user, puzzle_id, number, payload.expected_head, payload.change_note)
    return {"revision": head, "restored_from": number}


def save_puzzle_thumbnail(db: Session, puzzle_id: str, upload: UploadFile) -> None:
    artwork = upload.file.read(MAX_ARTWORK_BYTES + 1)
    if len(artwork) > MAX_ARTWORK_BYTES:
        raise WebFormError("Choose an image no larger than 8 MB.", field="image", status_code=413)
    image = thumbnail(artwork, thumbnail_version(artwork))
    if image is None:
        raise WebFormError("Choose a valid PNG, JPEG, or WebP image with at most 16 megapixels.", field="image")
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(PuzzleThumbnail).values(puzzle_id=puzzle_id, image=image)
    db.execute(statement.on_conflict_do_update(index_elements=[PuzzleThumbnail.puzzle_id], set_={"image": image}))
    db.commit()


def remove_puzzle_thumbnail(db: Session, puzzle_id: str) -> None:
    db.execute(delete(PuzzleThumbnail).where(PuzzleThumbnail.puzzle_id == puzzle_id))
    db.commit()


@app.get("/admin/puzzles/{puzzle_id}/thumbnail")
def admin_puzzle_thumbnail(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    image = db.scalar(select(PuzzleThumbnail.image).where(PuzzleThumbnail.puzzle_id == puzzle_id))
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if image is None:
        return Response(status_code=404, headers=headers)
    return Response(image, media_type="image/webp", headers=headers)


@app.post("/admin/puzzles/{puzzle_id}/thumbnail")
def admin_save_puzzle_thumbnail(
    puzzle_id: str, request: Request, csrf: str = Form(""), thumbnail_action: str = Form("save"),
    image: UploadFile | None = File(None), db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    native_auth.require_csrf(request, csrf)
    if thumbnail_action == "remove":
        remove_puzzle_thumbnail(db, puzzle_id)
        return RedirectResponse(f"/admin/puzzles/{puzzle_id}/edit?message=Thumbnail+removed#library-thumbnail", status_code=303)
    if thumbnail_action != "save" or image is None:
        raise WebFormError("Choose a PNG, JPEG, or WebP image.", field="image")
    save_puzzle_thumbnail(db, puzzle_id, image)
    return RedirectResponse(f"/admin/puzzles/{puzzle_id}/edit?message=Thumbnail+saved#library-thumbnail", status_code=303)


def require_thumbnail_api_editor(request: Request, db: Session, puzzle_id: str) -> None:
    user = api_user_from_token(request, db)
    if user is None:
        raise HTTPException(401, "API token required")
    require_permission(user, "api.use")
    puzzle = db.get(Puzzle, puzzle_id, options=[load_only(Puzzle.id, Puzzle.created_by_id)])
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    require_owned(user, "puzzles", "edit", puzzle.created_by_id)


@app.put("/api/puzzles/{puzzle_id}/thumbnail")
def api_set_puzzle_thumbnail(puzzle_id: str, request: Request, image: UploadFile = File(...), db: Session = Depends(get_db)):
    require_thumbnail_api_editor(request, db, puzzle_id)
    save_puzzle_thumbnail(db, puzzle_id, image)
    return {"thumbnail_url": f"/puzzles/{puzzle_id}/thumbnail"}


@app.delete("/api/puzzles/{puzzle_id}/thumbnail", status_code=204)
def api_remove_puzzle_thumbnail(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    require_thumbnail_api_editor(request, db, puzzle_id)
    remove_puzzle_thumbnail(db, puzzle_id)
    return Response(status_code=204)


@app.get("/admin/generate", include_in_schema=False)
def admin_generate_page(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return RedirectResponse(
        puzzle_creation_url(
            request.query_params.get("mode", ""), request.query_params.get("puzzle_type", "").strip(),
        ),
        status_code=303,
    )


@app.get("/admin/word-banks", response_class=HTMLResponse)
def admin_word_banks_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "word_banks")


@app.get("/admin/word-banks/{bank_id}", response_class=HTMLResponse)
def admin_word_bank_detail_page(bank_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = db.get(WordBank, bank_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    return templates.TemplateResponse(
        request,
        "admin.html",
        admin_context(request, db, user, "word_bank_detail", selected_word_bank=bank),
    )


@app.get("/admin/dictionary", response_class=HTMLResponse)
def admin_dictionary_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "dictionary")


@app.get("/admin/dictionary/{word_id}", response_class=HTMLResponse)
def admin_dictionary_word_page(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    return templates.TemplateResponse(
        request,
        "admin.html",
        admin_context(request, db, user, "word_detail", word),
    )


@app.get("/admin/taxonomy", response_class=HTMLResponse)
def admin_taxonomy_page(request: Request, db: Session = Depends(get_db)):
    return RedirectResponse(url="/admin/tags", status_code=303)


@app.get("/admin/tags", response_class=HTMLResponse)
def admin_tags_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "tags")


@app.get("/api/admin/tags")
def admin_tag_search(
    request: Request,
    q: str = "",
    page: int = 1,
    limit: int = 20,
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        raise HTTPException(401, "Sign in to search tags")
    page = max(1, page)
    limit = max(1, min(50, limit))
    search = q.strip()[:120]
    conditions = [PuzzleTag.tag_type != "Clue"]
    if search:
        conditions.append(or_(
            PuzzleTag.name.icontains(search, autoescape=True),
            PuzzleTag.tag_type.icontains(search, autoescape=True),
            PuzzleTag.slug.icontains(search, autoescape=True),
        ))
    total = db.scalar(select(func.count(PuzzleTag.id)).where(*conditions)) or 0
    tags = db.scalars(
        select(PuzzleTag).where(*conditions).order_by(PuzzleTag.tag_type, PuzzleTag.name)
        .offset((page - 1) * limit).limit(limit)
    ).all()
    return {
        "items": [serialize_tag(tag) for tag in tags],
        "page": page,
        "total": total,
        "has_more": page * limit < total,
    }


@app.get("/admin/tags/{tag_id}", response_class=HTMLResponse)
def admin_tag_detail_page(tag_id: int, request: Request, db: Session = Depends(get_db)):
    tag = db.get(PuzzleTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    return render_admin(request, db, "tag_detail", selected_tag=tag)


@app.get("/admin/activity", response_class=HTMLResponse)
def admin_activity_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "activity")


@app.get("/admin/publishing", response_class=HTMLResponse)
def admin_publishing_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "publishing")


@app.get("/admin/users", response_class=HTMLResponse)
def admin_users_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "users")


@app.get("/admin/settings", response_class=HTMLResponse)
def admin_settings_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "settings")


@app.get("/admin/plugins", response_class=HTMLResponse)
def admin_plugins_page(request: Request, db: Session = Depends(get_db)):
    return render_admin(request, db, "plugins")


def install_plugin_for_user(db: Session, user: User, url: str, sha256: str) -> dict:
    require_permission(user, "plugins.manage")
    _target, manifest = install_plugin_release(url, sha256, plugin_root(), plugin_github_token(db))
    audit(db, user, "plugin", str(manifest["slug"]), "plugin.installed", {}, {
        "version": str(manifest.get("version", "")),
        "restart_required": True,
    })
    db.commit()
    return manifest


async def install_uploaded_plugin_for_user(
    db: Session,
    user: User,
    upload: UploadFile,
    sha256: str,
) -> dict:
    require_permission(user, "plugins.manage")
    if not (upload.filename or "").lower().endswith(".zip"):
        raise ValueError("Local plugin package must be a ZIP file.")
    with tempfile.TemporaryDirectory(prefix="puzzary-plugin-upload-") as temporary:
        archive = Path(temporary) / "package.zip"
        total = 0
        with archive.open("wb") as output:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise ValueError("Plugin archive exceeds the 100 MB limit.")
                output.write(chunk)
        _target, manifest = install_plugin_archive(
            archive,
            sha256,
            plugin_root(),
            source_url=f"local upload: {Path(upload.filename or 'package.zip').name}",
        )
    audit(db, user, "plugin", str(manifest["slug"]), "plugin.installed", {}, {
        "version": str(manifest.get("version", "")),
        "source": "local_upload",
        "restart_required": True,
    })
    db.commit()
    return manifest


def installed_plugin_package(slug: str):
    target = plugin_root() / slug
    if not target.is_dir():
        raise ValueError(f"No installed package exists for {slug}.")
    return read_manifest(target)


def save_plugin_configuration_for_user(
    db: Session,
    user: User,
    slug: str,
    submitted: dict,
) -> dict:
    require_permission(user, "plugins.manage")
    package = installed_plugin_package(slug)
    if not package.settings:
        raise ValueError(f"{package.name} does not declare configurable settings.")
    previous = plugin_settings_for_package(db, package)
    values = validate_plugin_settings(package, submitted, previous)
    save_plugin_settings(db, slug, values)
    audit(db, user, "plugin", slug, "plugin.settings.saved", {
        "configured_keys": sorted(key for key, value in previous.items() if value not in ("", None, False)),
    }, {
        "configured_keys": sorted(key for key, value in values.items() if value not in ("", None, False)),
    })
    db.commit()
    return plugin_settings_view(db, package)


def uninstall_plugin_for_user(db: Session, user: User, slug: str) -> dict:
    require_permission(user, "plugins.manage")
    _rollback, manifest = uninstall_plugin_package(slug, plugin_root())
    audit(db, user, "plugin", slug, "plugin.uninstalled", {
        "version": str(manifest.get("version", "")),
    }, {
        "installed": False,
        "settings_preserved": True,
        "data_preserved": True,
        "rollback_available": True,
        "restart_required": True,
    })
    db.commit()
    return manifest


def restore_plugin_for_user(db: Session, user: User, slug: str) -> dict:
    require_permission(user, "plugins.manage")
    _target, manifest = restore_plugin_rollback(slug, plugin_root())
    audit(db, user, "plugin", slug, "plugin.rollback_restored", {}, {
        "version": str(manifest.get("version", "")),
        "restart_required": True,
    })
    db.commit()
    return manifest


def official_plugin_entry(slug: str) -> dict:
    entry = next((plugin for plugin in official_plugin_catalog()["plugins"] if plugin["slug"] == slug), None)
    if entry is None:
        raise ValueError(f"Unknown official plugin: {slug}")
    return entry


@app.post("/admin/plugins/install")
def admin_install_plugin(
    request: Request,
    url: str = Form(""),
    sha256: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        manifest = install_plugin_for_user(db, user, url.strip(), sha256.strip())
    except (ValueError, OSError) as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    message = f"{manifest.get('name', manifest['slug'])} {manifest.get('version', '')} installed. Restart Puzzary to activate it."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/install-upload")
async def admin_upload_plugin(
    request: Request,
    package: UploadFile = File(...),
    sha256: str = Form(""),
    trust_package: bool = Form(False),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if not trust_package:
        return RedirectResponse(url="/admin/plugins?error=Confirm%20that%20you%20trust%20the%20package%20source.", status_code=303)
    try:
        manifest = await install_uploaded_plugin_for_user(db, user, package, sha256.strip())
    except (ValueError, OSError) as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    message = f"{manifest.get('name', manifest['slug'])} {manifest.get('version', '')} installed. Restart Puzzary to activate it."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/github-access")
def admin_save_plugin_github_access(
    request: Request,
    github_token: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "plugins.manage")
    try:
        save_plugin_github_token(db, user, github_token)
    except ValueError as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    return RedirectResponse(
        url="/admin/plugins?message=Private%20GitHub%20credential%20saved.%20It%20will%20not%20be%20shown%20again.",
        status_code=303,
    )


@app.post("/admin/plugins/github-access/test")
def admin_test_plugin_github_access(request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "plugins.manage")
    try:
        result = check_plugin_github_token(db, user)
    except ValueError as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    message = f"Private GitHub access verified for {result['repository']}."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/github-access/remove")
def admin_remove_plugin_github_access(request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "plugins.manage")
    remove_plugin_github_token(db, user)
    message = "Saved private GitHub credential removed."
    if plugin_github_access(db)["environment_fallback"]:
        message += " The server environment fallback remains active."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/install-official")
def admin_install_official_plugins(
    request: Request,
    slug: str = Form("all"),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    installed = []
    try:
        catalog = official_plugin_catalog()["plugins"]
        selected = catalog if slug == "all" else [official_plugin_entry(slug)]
        for plugin in selected:
            installed.append(install_plugin_for_user(db, user, plugin["url"], plugin["sha256"]))
    except (ValueError, OSError) as error:
        detail = f"Installed {len(installed)} module(s), then stopped: {error}" if installed else str(error)
        return RedirectResponse(url=f"/admin/plugins?error={quote(detail)}", status_code=303)
    message = f"Installed {len(installed)} official module(s). Restart Puzzary to activate them."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/status")
def admin_update_plugin_status(
    request: Request,
    disabled_puzzle_types: list[str] = Form(default=[]),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "plugins.manage")
    registered = {puzzle_type.slug for puzzle_type in list_puzzle_types()}
    requested_disabled = set(disabled_puzzle_types)
    if not requested_disabled <= registered:
        return RedirectResponse(url="/admin/plugins?error=Unknown%20module%20selection.", status_code=303)
    previous_disabled = disabled_puzzle_type_slugs(db)
    set_disabled_puzzle_type_slugs(db, sorted(requested_disabled))
    for slug in sorted(previous_disabled ^ requested_disabled):
        enabled = slug not in requested_disabled
        audit(
            db,
            user,
            "plugin",
            slug,
            "plugin.enabled" if enabled else "plugin.disabled",
            {"enabled": not enabled},
            {"enabled": enabled},
        )
    db.commit()
    return RedirectResponse(url="/admin/plugins?message=Module%20status%20saved.", status_code=303)


@app.post("/admin/plugins/{slug}/status")
def admin_update_single_plugin_status(
    slug: str,
    request: Request,
    enabled: bool = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "plugins.manage")
    registered = {puzzle_type.slug for puzzle_type in list_puzzle_types()}
    if slug not in registered:
        return RedirectResponse(url="/admin/plugins?error=Unknown%20module.", status_code=303)
    disabled = disabled_puzzle_type_slugs(db)
    before = slug not in disabled
    if enabled:
        disabled.discard(slug)
    else:
        disabled.add(slug)
    set_disabled_puzzle_type_slugs(db, sorted(disabled))
    if before != enabled:
        audit(
            db,
            user,
            "plugin",
            slug,
            "plugin.enabled" if enabled else "plugin.disabled",
            {"enabled": before},
            {"enabled": enabled},
        )
    db.commit()
    state = "enabled" if enabled else "disabled"
    return RedirectResponse(url=f"/admin/plugins?message=Module%20{quote(state)}.", status_code=303)


@app.post("/admin/plugins/{slug}/rollback")
def admin_restore_plugin_rollback(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        manifest = restore_plugin_for_user(db, user, slug)
    except (ValueError, OSError) as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    message = f"Restored {manifest.get('name', slug)} {manifest.get('version', '')}. Restart Puzzary to activate it."
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.post("/admin/plugins/{slug}/settings")
async def admin_save_plugin_settings(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        package = installed_plugin_package(slug)
        form = await request.form()
        submitted = {field["name"]: form.get(field["name"], "") for field in package.settings}
        save_plugin_configuration_for_user(db, user, slug, submitted)
    except (ValueError, OSError) as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    return RedirectResponse(url=f"/admin/plugins?message={quote(package.name + ' settings saved.')}", status_code=303)


@app.post("/admin/plugins/{slug}/uninstall")
def admin_uninstall_plugin(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        manifest = uninstall_plugin_for_user(db, user, slug)
    except (ValueError, OSError) as error:
        return RedirectResponse(url=f"/admin/plugins?error={quote(str(error))}", status_code=303)
    message = (
        f"{manifest.get('name', slug)} uninstalled. Its settings, puzzle data, and a recoverable rollback were preserved. "
        "Restart Puzzary to finish."
    )
    return RedirectResponse(url=f"/admin/plugins?message={quote(message)}", status_code=303)


@app.get("/admin/themes", response_class=HTMLResponse)
def admin_themes_page(request: Request, edit: str = "", db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    themes = list(db.scalars(select(AppearanceTheme).order_by(AppearanceTheme.name, AppearanceTheme.slug)))
    selected = db.get(AppearanceTheme, edit) if edit else None
    return templates.TemplateResponse(request, "admin_themes.html", {
        "request":request, "current_user":user, "themes":themes, "builtins":appearance_options(db)[:3],
        "default_theme":appearance_default_slug(db), "selected_theme":selected,
        "selected_manifest":json.dumps(selected.manifest if selected else {}, indent=2),
        "theme_styles":{theme.slug:appearance_package_style(theme.manifest) for theme in themes},
    })


def save_appearance_theme(db: Session, user: User, manifest: dict) -> AppearanceTheme:
    theme = db.get(AppearanceTheme, manifest["slug"])
    before = theme.manifest if theme else {}
    if theme is None:
        theme = AppearanceTheme(slug=manifest["slug"], name=manifest["name"], manifest=manifest)
        db.add(theme)
    theme.name = manifest["name"]
    theme.version = manifest["version"]
    theme.author = manifest["author"]
    theme.description = manifest["description"]
    theme.manifest = manifest
    theme.enabled = True
    audit(db, user, "appearance_theme", theme.slug, "theme.saved", before, manifest)
    db.commit()
    return theme


@app.post("/admin/themes/create")
def admin_create_theme(
    request: Request,
    manifest_json: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        manifest = decode_package(manifest_json.encode("utf-8"))
        theme = save_appearance_theme(db, user, manifest)
    except ValueError as error:
        return RedirectResponse(url=f"/admin/themes?error={quote(str(error))}", status_code=303)
    return RedirectResponse(url=f"/admin/themes?message={quote(f'{theme.name} saved.')}", status_code=303)


@app.post("/admin/themes/import")
def admin_import_theme(
    request: Request,
    package: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        manifest = decode_package(package.file.read(65537))
        theme = save_appearance_theme(db, user, manifest)
    except ValueError as error:
        return RedirectResponse(url=f"/admin/themes?error={quote(str(error))}", status_code=303)
    return RedirectResponse(url=f"/admin/themes?message={quote(f'{theme.name} installed.')}", status_code=303)


@app.get("/admin/themes/{slug}/export")
def admin_export_theme(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    theme = db.get(AppearanceTheme, slug)
    if theme is None:
        raise HTTPException(404, "Theme not found")
    return Response(
        json.dumps(theme.manifest, indent=2) + "\n",
        media_type="application/json",
        headers={"Content-Disposition":f'attachment; filename="{theme.slug}.puzzary-theme.json"'},
    )


@app.post("/admin/themes/{slug}/toggle")
def admin_toggle_theme(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    theme = db.get(AppearanceTheme, slug)
    if theme is None:
        raise HTTPException(404, "Theme not found")
    theme.enabled = not theme.enabled
    if not theme.enabled and appearance_default_slug(db) == slug:
        set_app_setting(db, "appearance_default", "system")
    audit(db, user, "appearance_theme", slug, "theme.enabled" if theme.enabled else "theme.disabled", {}, {})
    db.commit()
    return RedirectResponse(url="/admin/themes?message=Theme%20status%20updated.", status_code=303)


@app.post("/admin/themes/{slug}/default")
def admin_default_theme(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    valid = slug in BUILTIN_SLUGS or db.scalar(select(AppearanceTheme).where(AppearanceTheme.slug == slug, AppearanceTheme.enabled == True)) is not None  # noqa: E712
    if not valid:
        raise HTTPException(409, "Enable the theme before making it the default")
    set_app_setting(db, "appearance_default", slug)
    audit(db, user, "appearance_theme", slug, "theme.default", {}, {"default":slug})
    db.commit()
    return RedirectResponse(url="/admin/themes?message=Default%20appearance%20updated.", status_code=303)


@app.post("/admin/themes/{slug}/delete")
def admin_delete_theme(slug: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    theme = db.get(AppearanceTheme, slug)
    if theme is None:
        raise HTTPException(404, "Theme not found")
    if appearance_default_slug(db) == slug:
        set_app_setting(db, "appearance_default", "system")
    audit(db, user, "appearance_theme", slug, "theme.deleted", theme.manifest, {})
    db.delete(theme)
    db.commit()
    return RedirectResponse(url="/admin/themes?message=Theme%20removed.%20Affected%20users%20now%20use%20the%20server%20default.", status_code=303)


@app.post("/admin/settings")
def admin_update_settings(
    request: Request,
    public_base_url: str | None = Form(None),
    oidc_login_mode_value: str | None = Form(None, alias="oidc_login_mode"),
    public_registration_enabled_value: str | None = Form(None, alias="public_registration_enabled"),
    public_registration_verification_required_value: str | None = Form(
        None, alias="public_registration_verification_required"
    ),
    public_registration_role_id: str | None = Form(None),
    public_registration_verification_hours: str | None = Form(None),
    registration_smtp_host: str | None = Form(None),
    registration_smtp_port: str | None = Form(None),
    registration_smtp_security: str | None = Form(None),
    registration_smtp_username: str | None = Form(None),
    registration_smtp_password: str = Form(""),
    registration_smtp_from: str | None = Form(None),
    remove_registration_smtp_password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        base_url = app_base_url(db) if public_base_url is None else normalize_base_url(public_base_url) or DEFAULT_APP_BASE_URL
    except ValueError as error:
        return RedirectResponse(url=f"/admin/settings?error={quote(str(error))}", status_code=303)
    base_url_changed = base_url != app_base_url(db)
    if base_url_changed:
        require_permission(user, 'settings.manage')
        for provider in db.scalars(select(OIDCProvider)):
            provider.enabled = False
            provider.last_tested_at = None
            provider.last_test_status = "untested"
            provider.last_test_message = "Public URL changed; test this provider again with the new callback URL."
        set_app_setting(db, "oidc_login_mode", "local")
    set_app_setting(db, "public_base_url", base_url)
    if oidc_login_mode_value is not None and not base_url_changed:
        require_permission(user, "settings.manage")
        login_mode = oidc_login_mode_value.strip().lower()
        if login_mode not in OIDC_LOGIN_MODES:
            return RedirectResponse(url="/admin/settings?error=Unknown%20login%20mode.", status_code=303)
        registration_will_remain_enabled = (
            public_registration_enabled(db)
            if public_registration_enabled_value is None
            else public_registration_enabled_value.strip().lower() in {"1", "true", "yes", "on"}
        )
        if login_mode == "oidc" and registration_will_remain_enabled:
            return RedirectResponse(
                url="/admin/settings?error=Disable%20public%20local-account%20registration%20before%20using%20single-sign-on-only%20mode.",
                status_code=303,
            )
        if login_mode != "local" and not oidc_enabled_providers(db):
            return RedirectResponse(
                url="/admin/settings?error=Enable%20a%20successfully%20tested%20OIDC%20provider%20before%20turning%20on%20single%20sign-on.",
                status_code=303,
            )
        set_app_setting(db, "oidc_login_mode", login_mode)
        audit(db, user, "settings", "oidc_login_mode", "oidc.login_mode", {}, {"mode": login_mode})
    if public_registration_enabled_value is not None:
        require_permission(user, "settings.manage")
        try:
            save_registration_settings(
                db,
                user,
                enabled=public_registration_enabled_value.strip().lower() in {"1", "true", "yes", "on"},
                verification_required=(public_registration_verification_required_value or "off").strip().lower()
                in {"1", "true", "yes", "on"},
                role_id=int(public_registration_role_id or "0"),
                verification_hours=int(public_registration_verification_hours or "24"),
                smtp_host=registration_smtp_host or "",
                smtp_port=int(registration_smtp_port or "587"),
                smtp_security=(registration_smtp_security or "starttls").strip().lower(),
                smtp_username=registration_smtp_username or "",
                smtp_password=registration_smtp_password,
                smtp_from=registration_smtp_from or "",
                remove_smtp_password=remove_registration_smtp_password == "on",
                target_login_mode=oidc_login_mode(db),
            )
        except (TypeError, ValueError) as error:
            db.rollback()
            return RedirectResponse(url=f"/admin/settings?error={quote(str(error))}", status_code=303)
    db.commit()
    return RedirectResponse(url="/admin/settings?message=Settings%20saved.", status_code=303)


@app.post("/admin/settings/oidc")
def admin_create_oidc_provider(
    request: Request,
    display_name: str = Form(""),
    issuer_url: str = Form(""),
    client_id: str = Form(""),
    client_secret: str = Form(""),
    scopes: str = Form("openid profile email"),
    provisioning_mode: str = Form("link_only"),
    default_role_id: int | None = Form(None),
    admission_claim: str = Form(""),
    admission_values: str = Form(""),
    sync_display_name_on_login: str = Form(""),
    sync_email_on_login: str = Form(""),
    sync_mappings_on_login: str = Form("on"),
    lifecycle_sync_enabled: str = Form(""),
    lifecycle_webhook_secret: str = Form(""),
    lifecycle_disable_local_access: str = Form("on"),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "settings.manage")
    provider = OIDCProvider(created_by_id=user.id)
    try:
        update_oidc_provider(
            db, provider,
            display_name=display_name,
            issuer_url=issuer_url,
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            provisioning_mode=provisioning_mode,
            default_role_id=default_role_id,
            admission_claim=admission_claim,
            admission_values=admission_values,
            sync_display_name_on_login=sync_display_name_on_login == "on",
            sync_email_on_login=sync_email_on_login == "on",
            sync_mappings_on_login=sync_mappings_on_login == "on",
            enabled=False,
            lifecycle_sync_enabled=lifecycle_sync_enabled == "on",
            lifecycle_webhook_secret=lifecycle_webhook_secret or None,
            lifecycle_disable_local_access=lifecycle_disable_local_access == "on",
        )
        duplicate = db.scalar(select(OIDCProvider.id).where(OIDCProvider.issuer_url == provider.issuer_url))
        if duplicate is not None:
            raise OIDCError("A provider with that issuer already exists.")
    except OIDCError as oidc_error:
        return RedirectResponse(url=f"/admin/settings?error={quote(str(oidc_error))}", status_code=303)
    db.add(provider)
    db.flush()
    audit(db, user, "oidc_provider", provider.id, "oidc.created", {}, {"issuer": provider.issuer_url})
    db.commit()
    return RedirectResponse(url="/admin/settings?message=Provider%20saved.%20Test%20it%20before%20enabling.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}")
def admin_update_oidc_provider(
    provider_id: int,
    request: Request,
    display_name: str = Form(""),
    issuer_url: str = Form(""),
    client_id: str = Form(""),
    client_secret: str = Form(""),
    scopes: str = Form("openid profile email"),
    provisioning_mode: str = Form("link_only"),
    default_role_id: int | None = Form(None),
    admission_claim: str = Form(""),
    admission_values: str = Form(""),
    sync_display_name_on_login: str = Form(""),
    sync_email_on_login: str = Form(""),
    sync_mappings_on_login: str = Form(""),
    enabled: str = Form(""),
    lifecycle_sync_enabled: str = Form(""),
    lifecycle_webhook_secret: str = Form(""),
    remove_lifecycle_webhook_secret: str = Form(""),
    lifecycle_disable_local_access: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    before = oidc_provider_payload(provider, db)
    try:
        update_oidc_provider(
            db, provider,
            display_name=display_name,
            issuer_url=issuer_url,
            client_id=client_id,
            client_secret=client_secret or None,
            scopes=scopes,
            provisioning_mode=provisioning_mode,
            default_role_id=default_role_id,
            admission_claim=admission_claim,
            admission_values=admission_values,
            sync_display_name_on_login=sync_display_name_on_login == "on",
            sync_email_on_login=sync_email_on_login == "on",
            sync_mappings_on_login=sync_mappings_on_login == "on",
            enabled=enabled == "on",
            lifecycle_sync_enabled=lifecycle_sync_enabled == "on",
            lifecycle_webhook_secret=lifecycle_webhook_secret or None,
            remove_lifecycle_webhook_secret=remove_lifecycle_webhook_secret == "on",
            lifecycle_disable_local_access=lifecycle_disable_local_access == "on",
        )
        duplicate = db.scalar(
            select(OIDCProvider.id).where(
                OIDCProvider.issuer_url == provider.issuer_url,
                OIDCProvider.id != provider.id,
            )
        )
        if duplicate is not None:
            raise OIDCError("A provider with that issuer already exists.")
    except OIDCError as oidc_error:
        db.rollback()
        return RedirectResponse(url=f"/admin/settings?error={quote(str(oidc_error))}", status_code=303)
    restore_local_login_if_no_oidc_provider(db)
    audit(db, user, "oidc_provider", provider.id, "oidc.updated", before, oidc_provider_payload(provider, db))
    db.commit()
    return RedirectResponse(url="/admin/settings?message=Single%20sign-on%20provider%20updated.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/delete")
def admin_delete_oidc_provider(provider_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    identity_count = db.scalar(
        select(func.count()).select_from(OIDCIdentity).where(OIDCIdentity.provider_id == provider.id)
    ) or 0
    if provider.enabled or identity_count:
        return RedirectResponse(
            url="/admin/settings?error=Disable%20the%20provider%20and%20remove%20its%20linked%20identities%20before%20deleting%20it.",
            status_code=303,
        )
    audit(db, user, "oidc_provider", provider.id, "oidc.deleted", oidc_provider_payload(provider, db), {})
    db.delete(provider)
    restore_local_login_if_no_oidc_provider(db)
    db.commit()
    return RedirectResponse(url="/admin/settings?message=Single%20sign-on%20provider%20deleted.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/mappings")
def admin_create_oidc_mapping(
    provider_id: int,
    request: Request,
    source_claim: str = Form(""),
    external_value: str = Form(""),
    target: str = Form(""),
    enabled: str = Form("on"),
    privileged_approved: str = Form(""),
    db: Session = Depends(get_db),
):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    try:
        target_role_id, target_group_id = oidc_mapping_target(target)
        save_oidc_claim_mapping(db, provider, actor, OIDCClaimMappingWrite(
            source_claim=source_claim,
            external_value=external_value,
            target_role_id=target_role_id,
            target_group_id=target_group_id,
            enabled=enabled == "on",
            privileged_approved=privileged_approved == "on",
        ))
        db.commit()
    except (OIDCError, ValueError) as error:
        db.rollback()
        return RedirectResponse(url=f"/admin/settings?error={quote(str(error))}", status_code=303)
    return RedirectResponse(url="/admin/settings?message=Claim%20mapping%20saved.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/mappings/{mapping_id}/delete")
def admin_delete_oidc_mapping(
    provider_id: int, mapping_id: int, request: Request, db: Session = Depends(get_db)
):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    mapping = db.scalar(select(OIDCClaimMapping).where(
        OIDCClaimMapping.id == mapping_id, OIDCClaimMapping.provider_id == provider_id
    ))
    if mapping is None:
        raise HTTPException(404, "Claim mapping not found")
    before = {"source_claim": mapping.source_claim, "external_value": mapping.external_value,
              "target_role_id": mapping.target_role_id, "target_group_id": mapping.target_group_id}
    audit(db, actor, "oidc_claim_mapping", mapping.id, "oidc.mapping.deleted", before, {})
    db.delete(mapping)
    db.commit()
    return RedirectResponse(url="/admin/settings?message=Claim%20mapping%20deleted.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/mappings/{mapping_id}")
def admin_update_oidc_mapping(
    provider_id: int,
    mapping_id: int,
    request: Request,
    source_claim: str = Form(""),
    external_value: str = Form(""),
    target: str = Form(""),
    enabled: str = Form(""),
    privileged_approved: str = Form(""),
    db: Session = Depends(get_db),
):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    provider = db.get(OIDCProvider, provider_id)
    mapping = db.scalar(select(OIDCClaimMapping).where(
        OIDCClaimMapping.id == mapping_id, OIDCClaimMapping.provider_id == provider_id
    ))
    if provider is None or mapping is None:
        raise HTTPException(404, "Claim mapping not found")
    try:
        target_role_id, target_group_id = oidc_mapping_target(target)
        save_oidc_claim_mapping(db, provider, actor, OIDCClaimMappingWrite(
            source_claim=source_claim, external_value=external_value,
            target_role_id=target_role_id, target_group_id=target_group_id,
            enabled=enabled == "on", privileged_approved=privileged_approved == "on",
        ), mapping)
        db.commit()
    except (OIDCError, ValueError) as error:
        db.rollback()
        return RedirectResponse(url=f"/admin/settings?error={quote(str(error))}", status_code=303)
    return RedirectResponse(url="/admin/settings?message=Claim%20mapping%20updated.", status_code=303)


@app.post("/admin/settings/oidc/{provider_id}/preview")
async def admin_preview_oidc_claims(provider_id: int, request: Request, db: Session = Depends(get_db)):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require_permission(actor, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    form = await request.form()
    try:
        claims = json.loads(str(form.get("claims_json", "{}")))
        if not isinstance(claims, dict):
            raise ValueError("Claims must be a JSON object")
        preview = oidc_claim_preview(provider, claims)
    except (ValueError, json.JSONDecodeError, OIDCError) as error:
        return RedirectResponse(url=f"/admin/settings?error={quote(str(error))}", status_code=303)
    # Preview input is intentionally not persisted or written to the audit log.
    request.session["oidc_claim_preview"] = preview
    return RedirectResponse(url="/admin/settings?message=Claim%20preview%20complete.", status_code=303)


def admin_invitation_redirect(user: User, token: str, message: str = "") -> RedirectResponse:
    name = "the new user" if user.registration_source == OPEN_NAME_INVITE_SOURCE else user.display_name
    fragment = urlencode({"setup_user": name, "setup_token": token, "setup_invite": "1", "user_id": user.id})
    query = "?" + urlencode({"message": message}) if message else ""
    return RedirectResponse(f"/admin/users{query}#{fragment}", status_code=303,
                            headers={"Cache-Control": "no-store"})


@app.post("/admin/users")
def admin_create_user(
    request: Request,
    display_name: str = Form(""),
    email: str = Form(""),
    is_admin: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    if is_admin == 'on': require_permission(user, 'roles.manage')
    try:
        new_user, setup_token = create_user_record(
            db, display_name, email, is_admin == "on", password, invited=not password.strip(),
        )
    except (WebFormError, IntegrityError) as error:
        db.rollback()
        failure = error if isinstance(error, WebFormError) else WebFormError(
            "That display name or email is already in use.", status_code=409,
        )
        if enhanced_form(request):
            raise failure
        return templates.TemplateResponse(request, "admin.html", {
            **admin_context(request, db, user, "users"),
            "create_user_error": failure.detail,
            "create_user_error_field": failure.field,
            "create_user_name": display_name,
            "create_user_email": email,
            "create_user_is_admin": is_admin == "on",
        }, status_code=failure.status_code, headers={"Cache-Control": "no-store"})
    audit(db, user, 'user', new_user.id, 'user.created', {}, {'display_name':new_user.display_name, 'roles':[r.id for r in new_user.roles]})
    db.commit()
    if setup_token:
        return admin_invitation_redirect(new_user, setup_token)
    return RedirectResponse(url="/admin/users?message=User%20created.", status_code=303)


@app.post("/admin/users/{user_id}/email-invitation")
def admin_email_user_invitation(
    user_id: int, request: Request, invite_token: str = Form(""), email: str = Form(""),
    db: Session = Depends(get_db),
):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    user = db.scalar(select(User).where(
        User.id == user_id, *pending_invite_filter(hash_secret(invite_token), utcnow()),
    ).with_for_update())
    if user is None:
        raise WebFormError("This invitation is invalid or expired. Create a new invitation link.", status_code=404)
    try:
        address, settings = password_setup_invite_settings(db, email)
        if user.email_normalized and user.email_normalized != address:
            raise WebFormError("Use the email address already assigned to this invitation.", field="email")
        user.email = address
        user.email_normalized = address
        db.flush()
        if not send_password_setup_invite(db, user, invite_token, settings):
            raise WebFormError("The invitation could not be emailed. Copy the link or try again.", status_code=502)
        audit(db, actor, "user", user.id, "registration.invite_emailed", {}, {})
        db.commit()
    except (WebFormError, IntegrityError) as error:
        db.rollback()
        failure = error if isinstance(error, WebFormError) else WebFormError(
            "That email address is already in use.", field="email", status_code=409,
        )
        if enhanced_form(request):
            raise failure
        return admin_invitation_redirect(user, invite_token, failure.detail)
    return RedirectResponse("/admin/users?message=Invitation%20sent.", status_code=303,
                            headers={"Cache-Control": "no-store"})


@app.post("/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    request: Request,
    display_name: str | None = Form(None),
    email: str | None = Form(None),
    is_admin: str | None = Form(None),
    is_active: str | None = Form(None),
    db: Session = Depends(get_db),
):
    admin = require_admin_user(request, db)
    if isinstance(admin, RedirectResponse):
        return admin
    lock_permissions(db)
    if not (admin.can('users.edit') or admin.can('users.disable')):
        raise HTTPException(403,'User editing or account status permission required')
    user = db.get(User, user_id)
    if user is None or user.is_deleted:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id != admin.id and user.can('roles.manage'): require_permission(admin,'roles.manage')
    requested_active = user.is_active if is_active is None else is_active == 'on'
    if requested_active != user.is_active: require_permission(admin, 'users.disable')
    if requested_active and user.registration_source in PENDING_INVITE_SOURCES:
        raise WebFormError("The user must accept their invitation before the account can be enabled.")
    if is_admin is not None: require_permission(admin, 'roles.manage')
    before = {'display_name':user.display_name, 'email':user.email, 'active':user.is_active, 'roles':[r.id for r in user.roles]}
    clean_name = user.display_name if display_name is None else display_name.strip()
    if not clean_name:
        return RedirectResponse(url="/admin/users?error=Display%20name%20is%20required.", status_code=303)
    clean_name_identity = normalized_identity(clean_name)
    existing_name = db.scalar(select(User).where(
        ((User.display_name == clean_name) | (User.display_name_normalized == clean_name_identity)),
        User.id != user.id,
    ))
    if existing_name:
        return RedirectResponse(url="/admin/users?error=That%20display%20name%20is%20already%20in%20use.", status_code=303)
    clean_email = user.email if email is None else normalized_email(email)
    if clean_name != user.display_name or clean_email != user.email:
        require_permission(admin,'users.edit')
    if clean_email:
        existing_email = db.scalar(select(User).where(
            ((User.email == clean_email) | (User.email_normalized == clean_email)),
            User.id != user.id,
        ))
        if existing_email:
            return RedirectResponse(url="/admin/users?error=That%20email%20is%20already%20in%20use.", status_code=303)
    user.display_name = clean_name
    user.display_name_normalized = clean_name_identity
    user.email = clean_email
    user.email_normalized = clean_email
    if clean_email != before["email"]:
        if user.registration_source in PENDING_INVITE_SOURCES:
            user.email_verified_at = None
            user.reset_token_hash = None
            user.reset_token_expires_at = None
        else:
            user.email_verified_at = utcnow() if clean_email else None
    if is_admin is not None:
        from app.models import PermissionRole
        user.roles = [db.scalar(select(PermissionRole).where(PermissionRole.name == ('Admin' if is_admin == 'on' else 'Player')))]
        user.permission_overrides = {}
        user.is_admin = is_admin == 'on'
    if user.is_active != requested_active:
        user.session_version = (user.session_version or 1) + 1
    user.is_active = requested_active
    if is_active is not None and not requested_active:
        # A deliberate Puzzary-side disable must never be undone later by an
        # external reactivation event.
        for linked_identity in db.scalars(select(OIDCIdentity).where(OIDCIdentity.user_id == user.id)):
            linked_identity.user_disabled_by_lifecycle = False
    protect_last_admin(db)
    audit(db, admin, 'user', user.id, 'user.updated', before, {'display_name':user.display_name, 'email':user.email, 'active':user.is_active, 'roles':[r.id for r in user.roles]})
    db.commit()
    return RedirectResponse(url=f"/admin/users/{user.id}?tab=profile&message=User%20updated.", status_code=303)


def user_delete_csrf_token(request: Request) -> str:
    token = request.session.get("user_delete_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["user_delete_csrf"] = token
    return token


def delete_user_account(db: Session, actor: User, user_id: int) -> None:
    lock_permissions(db)
    require_permission(actor, "roles.manage")
    require_permission(actor, "users.disable")
    if actor.id == user_id:
        raise WebFormError("You cannot delete the account you are signed in with.", status_code=409)
    user = db.get(User, user_id)
    if user is None or user.is_deleted:
        raise HTTPException(404, "User not found")

    # Retain the ID for authored puzzles, participation, and audit history.
    was_active = user.is_active
    user.display_name = unique_account_display_name(db, f"Deleted user {user.id}")
    user.display_name_normalized = None
    user.registration_source = DELETED_USER_SOURCE
    user.is_active = False
    user.is_admin = False
    user.permissions_initialized = True
    user.roles.clear()
    user.account_groups.clear()
    user.permission_overrides = {}
    user.email = None
    user.email_normalized = None
    user.email_verified_at = None
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.email_verification_sent_at = None
    user.pin_hash = None
    user.password_hash = None
    user.must_change_password = False
    user.reset_token_hash = None
    user.reset_token_expires_at = None
    user.api_token_hash = None
    user.api_token_prefix = ""
    user.api_token_last_used_at = None
    user.session_version = (user.session_version or 1) + 1
    db.execute(delete(PasswordRecoveryToken).where(PasswordRecoveryToken.user_id == user.id))
    native_auth.clear_credentials(db, user, include_profile=True)
    user.feed_tokens.clear()
    user.push_subscriptions.clear()
    user.notification_preference = None
    user.puzzle_notifications.clear()
    # Keep the external subject reserved so automatic provisioning cannot recreate its access.
    for identity in user.oidc_identities:
        identity.lifecycle_active = False
        identity.user_disabled_by_lifecycle = False
        identity.email = None
        identity.display_name = ""
        identity.claims = {}
        identity.managed_role_grants.clear()
        identity.managed_group_grants.clear()
    try:
        protect_last_admin(db)
    except HTTPException as error:
        db.rollback()
        raise WebFormError("Keep at least one active administrator before deleting this account.",
                           status_code=error.status_code) from error
    audit(db, actor, "user", user.id, "user.deleted", {"active": was_active}, {})
    db.commit()


@app.post("/admin/users/{user_id}/delete")
def admin_delete_user(
    user_id: int, request: Request, csrf_token: str = Form(""),
    confirmed: bool = Form(False), db: Session = Depends(get_db),
):
    actor = require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    expected = request.session.get("user_delete_csrf")
    if not expected or not csrf_token.isascii() or not hmac.compare_digest(expected, csrf_token):
        raise WebFormError("This form expired. Reload the account page and try again.", status_code=403)
    if not confirmed:
        raise WebFormError("Confirm that you want to delete this user.", field="confirmed")
    delete_user_account(db, actor, user_id)
    return RedirectResponse("/admin/users?message=User%20deleted.", status_code=303)


@app.delete("/api/users/{user_id}", status_code=204)
def api_delete_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    actor = require_admin_api(request, db)
    delete_user_account(db, actor, user_id)
    return Response(status_code=204)


@app.post("/admin/users/{user_id}/reset-password")
def admin_reset_user_password(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_admin_user(request, db)
    if isinstance(admin, RedirectResponse):
        return admin
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    token = issue_password_setup_token(db, user)
    audit(db, admin, 'user', user.id, 'password.reset', {}, {})
    db.commit()
    if user.registration_source in PENDING_INVITE_SOURCES:
        return admin_invitation_redirect(user, token)
    return RedirectResponse(
        url=f"/admin/users#setup_user={quote(user.display_name)}&setup_token={quote(token)}",
        status_code=303, headers={"Cache-Control": "no-store"},
    )


@app.post("/admin/users/{user_id}/revoke-sessions")
def admin_revoke_user_sessions(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_admin_user(request, db)
    if isinstance(admin, RedirectResponse):
        return admin
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    user.session_version = (user.session_version or 1) + 1
    audit(db, admin, 'user', user.id, 'sessions.revoked', {}, {})
    db.commit()
    return RedirectResponse(url="/admin/users?message=Sessions%20revoked.", status_code=303)


@app.post("/admin/users/{user_id}/oidc/{identity_id}/unlink")
def admin_unlink_oidc_identity(
    user_id: int,
    identity_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = require_admin_user(request, db)
    if isinstance(admin, RedirectResponse):
        return admin
    require_permission(admin, "users.edit")
    user = db.get(User, user_id)
    identity = db.get(OIDCIdentity, identity_id)
    if user is None or identity is None or identity.user_id != user.id:
        raise HTTPException(404, "Linked identity not found")
    identity_count = db.scalar(
        select(func.count()).select_from(OIDCIdentity).where(OIDCIdentity.user_id == user.id)
    ) or 0
    local_login_available = bool(user.password_hash) and (oidc_login_mode(db) != "oidc" or user.is_admin)
    if not local_login_available and identity_count <= 1:
        return RedirectResponse(
            url=f"/admin/users/{user.id}?tab=security&error=Add%20another%20sign-in%20method%20before%20removing%20the%20user%27s%20only%20single%20sign-on%20identity.",
            status_code=303,
        )
    audit(db, admin, "user", user.id, "oidc.unlinked", {"provider_id": identity.provider_id}, {})
    db.delete(identity)
    user.session_version = (user.session_version or 1) + 1
    db.commit()
    return RedirectResponse(
        url=f"/admin/users/{user.id}?tab=security&message=Single%20sign-on%20identity%20removed.",
        status_code=303,
    )


@app.post("/admin/puzzles/manual", include_in_schema=False)
@app.post("/web/puzzles/manual")
async def web_create_manual_puzzle(
    request: Request,
    puzzle_type: str = Form(...),
    title: str = Form(""),
    theme: str = Form("manual"),
    difficulty: str = Form("manual"),
    completion_message: str = Form(""),
    editor_mode: str = Form("raw"),
    prompt: str = Form(""),
    print_payload: str = Form("{}"),
    play_payload: str = Form("{}"),
    solution_payload: str = Form("{}"),
    metadata: str = Form("{}"),
    hints: str = Form(""),
    draft: str = Form("true"),
    visibility: str = Form("public"),
    access_password: str = Form(""),
    publish_at: str = Form(""),
    offline_allowed: bool = Form(True),
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        form = await request.form()
        if editor_mode == "helper":
            payload = build_manual_payload_from_helper(db, puzzle_type, title, theme, difficulty, completion_message, draft, form, visibility, access_password, False, publish_at, offline_allowed)
        else:
            payload = manual_payload_from_form(
                puzzle_type,
                title,
                theme,
                difficulty,
                completion_message,
                prompt,
                print_payload,
                play_payload,
                solution_payload,
                metadata,
                hints,
                draft,
                visibility,
                access_password,
                False,
                publish_at,
                offline_allowed,
            )
        puzzle = write_manual_puzzle(db, payload, user)
    except ValueError as error:
        db.rollback()
        if enhanced_form(request):
            raise WebFormError(str(error)) from error
        return render_puzzle_creation(
            request, db, user, manual_mode=True, requested_type=puzzle_type, manual_form_error=str(error),
        )
    if can_owned(user, "puzzles", "edit", puzzle.created_by_id):
        location = f"/admin/puzzles/{puzzle.id}/edit?message=Manual%20puzzle%20saved."
    else:
        location = puzzle_creation_url("manual", puzzle.puzzle_type, message="Manual puzzle saved.")
    return RedirectResponse(location, status_code=303)


@app.post("/admin/puzzles/{puzzle_id}/edit")
async def admin_update_manual_puzzle(
    puzzle_id: str,
    request: Request,
    puzzle_type: str = Form(...),
    title: str = Form(""),
    theme: str = Form("manual"),
    difficulty: str = Form("manual"),
    completion_message: str = Form(""),
    editor_mode: str = Form("raw"),
    prompt: str = Form(""),
    print_payload: str = Form("{}"),
    play_payload: str = Form("{}"),
    solution_payload: str = Form("{}"),
    metadata: str = Form("{}"),
    hints: str = Form(""),
    draft: str = Form("true"),
    visibility: str = Form("public"),
    access_password: str = Form(""),
    remove_access_password: bool = Form(False),
    publish_at: str = Form(""),
    offline_allowed: bool = Form(True),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    try:
        form = await request.form()
        revisions.set_context(db, user.id, form.get("change_note", ""))
        if editor_mode == "helper":
            payload = build_manual_payload_from_helper(db, puzzle_type, title, theme, difficulty, completion_message, draft, form, visibility, access_password, remove_access_password, publish_at, offline_allowed)
        else:
            payload = manual_payload_from_form(
                puzzle_type,
                title,
                theme,
                difficulty,
                completion_message,
                prompt,
                print_payload,
                play_payload,
                solution_payload,
                metadata,
                hints,
                draft,
                visibility,
                access_password,
                remove_access_password,
                publish_at,
                offline_allowed,
            )
        puzzle = write_manual_puzzle(db, payload, user, puzzle)
    except ValueError as error:
        db.rollback()
        if enhanced_form(request):
            raise WebFormError(str(error)) from error
        return render_admin(request, db, "puzzle_edit", selected_puzzle=puzzle, manual_form_error=str(error))
    return RedirectResponse(url=f"/admin/puzzles/{puzzle.id}/edit?message=Manual%20puzzle%20saved.", status_code=303)


@app.post("/admin/puzzles/{puzzle_id}/publish")
def admin_publish_manual_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    error = manual_puzzle_publish_error(db, puzzle)
    if error:
        return render_admin(request, db, "puzzle_edit", selected_puzzle=puzzle, manual_form_error=error)
    publish_puzzle_now(db, user, puzzle)
    db.commit()
    return RedirectResponse(url=f"/puzzles/{puzzle.id}", status_code=303)


@app.post("/admin/users/{user_id}/api-token")
def admin_issue_user_api_token(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_admin_user(request, db)
    if isinstance(admin, RedirectResponse):
        return admin
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    token = issue_api_token(db, user)
    audit(db, admin, 'user', user.id, 'api_token.rotated', {}, {})
    db.commit()
    return RedirectResponse(
        url=f"/admin/users?api_user={quote(user.display_name)}&api_token={quote(token)}",
        status_code=303,
    )


@app.post("/admin/puzzles/{puzzle_id}/archive")
def admin_archive_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is not None:
        puzzle.archived_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(url="/admin/puzzles", status_code=303)


@app.post("/admin/puzzles/{puzzle_id}/unarchive")
def admin_unarchive_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is not None:
        puzzle.archived_at = None
        if puzzle.auto_archive_at is not None and normalize_publish_at(puzzle.auto_archive_at) <= utcnow():
            puzzle.auto_archive_at = None
        db.commit()
    return RedirectResponse(url="/admin/puzzles", status_code=303)


@app.post("/admin/puzzles/{puzzle_id}/delete")
def admin_delete_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is not None:
        photo_paths = [photo.file_path for photo in puzzle.photos]
        puzzle.tags = []
        db.delete(puzzle)
        db.commit()
        for photo_path in photo_paths:
            delete_photo_file(photo_path)
        remove_empty_photo_directory(puzzle_id)
    return RedirectResponse(url="/admin/puzzles", status_code=303)


@app.post("/admin/activity/photos/{photo_id}/delete")
def admin_delete_photo(photo_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    photo = db.get(PuzzlePhoto, photo_id)
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo submission not found")
    file_path = photo.file_path
    puzzle_id = photo.puzzle_id
    db.delete(photo)
    db.commit()
    delete_photo_file(file_path)
    remove_empty_photo_directory(puzzle_id)
    return RedirectResponse(url="/admin/activity", status_code=303)


@app.post("/admin/puzzles/import")
async def admin_import_puzzles(
    request: Request,
    source_url: str = Form(""),
    source_text: str = Form(""),
    source_api_token: str = Form(""),
    dry_run: bool = Form(True),
    duplicate_policy: str = Form("skip"),
    import_request_id: str = Form(""),
    upload: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    context = admin_context(request, db, user, "puzzles")
    request_id = import_request_id.strip()
    status = 200
    try:
        if request_id and (len(request_id) > 80 or not re.fullmatch(r"[A-Za-z0-9_-]+", request_id)):
            status = 422
            raise ValueError("Import request identifier is invalid. Reload the page and try again.")
        uploaded_text = ""
        if upload is not None and upload.filename:
            content = await upload.read(1_000_001)
            if len(content) > 1_000_000:
                status = 400
                raise ValueError("Uploaded puzzle file is too large. Choose a file of 1 MB or less.")
            uploaded_text = content.decode("utf-8", errors="replace")
        items = parse_puzzle_import_items(
            source_text=uploaded_text or source_text,
            source_url=source_url,
            api_token=source_api_token,
        )
        result = import_portable_puzzles(
            db,
            items,
            creator=user,
            dry_run=dry_run,
            duplicate_policy=duplicate_policy,
            idempotency_key=request_id,
        )
    except ValueError as error:
        db.rollback()
        context.update({
            "import_source_text": source_text[:1_000_000],
            "import_duplicate_policy": duplicate_policy,
            "import_dry_run": dry_run,
        })
        result = {
            "dry_run": dry_run,
            "errors": [str(error)],
            "items": [],
            "processed": 0,
            "imported": 0,
            "skipped": 0,
        }
    context["puzzle_import_result"] = result
    return templates.TemplateResponse(request, "admin.html", context, status_code=status,
                                      headers={"Cache-Control": "no-store"})


@app.post("/admin/puzzles/{puzzle_id}/guest-links", response_class=HTMLResponse)
def admin_create_guest_link(
    puzzle_id: str,
    request: Request,
    label: str = Form(""),
    expires_at: str = Form(""),
    max_uses: int = Form(0),
    max_concurrent_guests: int = Form(0),
    allow_group_solve: bool = Form(False),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    require_owned(user, "puzzles", "metadata", puzzle.created_by_id)
    if not puzzle_guest_link_eligible(puzzle):
        raise HTTPException(409, "Publish and activate this puzzle before creating a guest link")
    expiry = parse_local_datetime(expires_at)
    if expiry is not None and expiry <= utcnow():
        raise HTTPException(422, "Guest link expiration must be in the future")
    if not 0 <= max_uses <= 100000 or not 0 <= max_concurrent_guests <= 1000:
        raise HTTPException(422, "Guest link limits are out of range")
    token = secrets.token_urlsafe(32)
    link = PuzzleGuestLink(
        id=uuid.uuid4().hex[:24], puzzle_id=puzzle.id, token_hash=hash_secret(token),
        token_encrypted=encrypt_secret(token, SESSION_SECRET),
        label=label.strip()[:120], created_by_id=user.id, expires_at=expiry,
        max_uses=max_uses, max_concurrent_guests=max_concurrent_guests,
        allow_group_solve=allow_group_solve,
    )
    db.add(link)
    audit(db, user, "puzzle_guest_link", link.id, "guest_link.created", {}, {
        "puzzle_id": puzzle.id, "expires_at": expiry.isoformat() if expiry else None,
        "max_uses": max_uses, "max_concurrent_guests": max_concurrent_guests,
        "allow_group_solve": allow_group_solve,
    })
    db.commit()
    context = admin_context(request, db, user, "puzzles")
    context["new_guest_link"] = {
        "id": link.id, "url": guest_share_url(request, db, token), "label": link.label or puzzle.title,
    }
    return templates.TemplateResponse(request, "admin.html", context, status_code=201, headers=PREVIEW_HEADERS)


@app.post("/admin/puzzles/{puzzle_id}/guest-links/{link_id}/revoke")
def admin_revoke_guest_link(puzzle_id: str, link_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    link = db.get(PuzzleGuestLink, link_id)
    if puzzle is None or link is None or link.puzzle_id != puzzle.id:
        raise HTTPException(404, "Guest link not found")
    require_owned(user, "puzzles", "metadata", puzzle.created_by_id)
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        audit(db, user, "puzzle_guest_link", link.id, "guest_link.revoked", {"revoked": False}, {"revoked": True})
        db.commit()
    return RedirectResponse("/admin/puzzles", status_code=303)


def guest_share_url(request, db, token):
    root = request.scope.get("root_path", "").rstrip("/")
    return f"{app_base_url(db)}{root}/share/{token}"


def guest_link_review(request, db, user, puzzle_id, link_id, guest_id, page):
    puzzle = db.get(Puzzle, puzzle_id)
    link = db.get(PuzzleGuestLink, link_id)
    if puzzle is None or link is None or link.puzzle_id != puzzle.id:
        raise HTTPException(404, "Guest link not found", headers=PREVIEW_HEADERS)
    require_owned(user, "puzzles", "metadata", puzzle.created_by_id)
    url = None
    active = guest_link_is_valid(link, puzzle)
    if active and link.token_encrypted:
        try:
            token = decrypt_secret(link.token_encrypted, SESSION_SECRET)
        except OIDCError:
            token = ""
        if token and secrets.compare_digest(hash_secret(token), link.token_hash):
            url = guest_share_url(request, db, token)
    data = {
        "puzzle_title": puzzle.title, "link_label": link.label or "Guest link",
        "url": url, "active": active, "use_count": link.use_count,
        "can_review_activity": user.can("activity.view"),
        "guests": [], "guest": None, "events": [], "more": False,
    }
    if not data["can_review_activity"]:
        if guest_id is not None:
            raise HTTPException(403, "Activity review permission required", headers=PREVIEW_HEADERS)
        return data

    def session_summary(guest, *, include_progress=False):
        summary = {"id": guest.id, "name": guest.display_name, "last_seen_at": guest.last_seen_at}
        if include_progress:
            summary.update(progress=guest.progress_payload, revision=guest.revision_number)
        return summary

    if guest_id is None:
        guests = db.scalars(select(PuzzleGuestSession).where(PuzzleGuestSession.link_id == link.id)
                            .options(defer(PuzzleGuestSession.progress_payload))
                            .order_by(PuzzleGuestSession.id.desc()).offset((page - 1) * 25).limit(26)).all()
        data["guests"] = [session_summary(guest) for guest in guests[:25]]
        data["more"] = len(guests) > 25
    else:
        guest = db.get(PuzzleGuestSession, guest_id)
        if guest is None or guest.link_id != link.id:
            raise HTTPException(404, "Guest session not found", headers=PREVIEW_HEADERS)
        events = db.scalars(select(PuzzleGuestActivity).where(PuzzleGuestActivity.session_id == guest.id)
                            .order_by(PuzzleGuestActivity.id.desc()).offset((page - 1) * 25).limit(26)).all()
        data["guest"] = session_summary(guest, include_progress=True)
        data["events"] = [
            {"kind": event.kind, "revision": event.revision_number, "details": event.details, "created_at": event.created_at}
            for event in events[:25]
        ]
        data["more"] = len(events) > 25
    return data


@app.get("/admin/puzzles/{puzzle_id}/guest-links/{link_id}")
@app.get("/api/admin/puzzles/{puzzle_id}/guest-links/{link_id}")
def admin_guest_link_review(puzzle_id: str, link_id: str, request: Request,
                            guest_id: int | None = None, page: int = Query(1, ge=1, le=100000),
                            db: Session = Depends(get_db)):
    is_api = request.scope["route"].path.startswith("/api/")
    if is_api:
        user = api_user_from_token(request, db) or current_user(request, db)
        if user is None:
            raise HTTPException(401, "API token required", headers=PREVIEW_HEADERS)
        authorize_request(request, db, user, administrative=True)
    else:
        user = require_admin_user(request, db)
        if isinstance(user, RedirectResponse):
            return user
    data = guest_link_review(request, db, user, puzzle_id, link_id, guest_id, page)
    if is_api:
        return JSONResponse(jsonable_encoder(data), headers=PREVIEW_HEADERS)
    return templates.TemplateResponse(request, "guest_link_review.html", {
        "current_user": user, "review": data, "page": page, "guest_id": guest_id,
        "review_url": str(request.url.path),
    }, headers=PREVIEW_HEADERS)


async def puzzle_metadata_form(request: Request):
    return await request.form()


@app.post("/admin/puzzles/{puzzle_id}/metadata")
def admin_update_puzzle_metadata(
    puzzle_id: str,
    request: Request,
    category_id: int = Form(0),
    tag_ids: list[int] = Form(default=[]),
    auto_archive_at: str | None = Form(None),
    publish_at: str | None = Form(None),
    completion_message: str = Form(""),
    visibility: str = Form("public"),
    access_password: str = Form(""),
    remove_access_password: bool = Form(False),
    offline_allowed: bool = Form(True),
    public_share_preview: bool | None = Form(None),
    return_to: str = Form("/admin/puzzles"),
    form=Depends(puzzle_metadata_form),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    revisions.set_context(db, user.id, form.get("change_note", ""))
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is not None:
        require_owned(user, 'puzzles', 'metadata', puzzle.created_by_id)
        if public_share_preview is not None:
            require_owned(user, "puzzles", "publish", puzzle.created_by_id)
            puzzle.public_share_preview = public_share_preview
        puzzle.category_id = category_id or None
        puzzle.tags = db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(tag_ids))).all() if tag_ids else []
        try:
            puzzle.completion_message = normalize_completion_message(completion_message)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        metadata = dict(puzzle.puzzle_metadata or {})
        if "visibility" in form:
            metadata["visibility"] = "unlisted" if visibility == "unlisted" else "public"
        metadata['offline_disabled'] = not offline_allowed
        puzzle.puzzle_metadata = metadata
        try:
            update_puzzle_access_password(puzzle, access_password, remove_access_password)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        was_scheduled = puzzle_is_scheduled(puzzle)
        if 'publish_at' in form:
            require_owned(user, 'puzzles', 'schedule', puzzle.created_by_id)
            require_owned(user, 'puzzles', 'publish', puzzle.created_by_id)
            submitted_publication = (publish_at or '').strip()
            if not was_scheduled or submitted_publication != local_datetime_value(puzzle.publish_at):
                schedule_puzzle(db, user, puzzle, submitted_publication)
        if 'auto_archive_at' in form:
            require_owned(user, 'puzzles', 'schedule', puzzle.created_by_id)
            archive_at = parse_local_datetime(auto_archive_at or '', "Archive date/time")
            if archive_at and puzzle_is_scheduled(puzzle) and archive_at <= utc_datetime(puzzle.publish_at):
                raise HTTPException(422, "Auto-archive must be after scheduled publication")
            if not (was_scheduled and puzzle_is_draft(puzzle)):
                puzzle.auto_archive_at = archive_at
        db.commit()
    parsed_return = urlparse(return_to)
    destination = parsed_return.path if not parsed_return.scheme and not parsed_return.netloc and parsed_return.path == "/admin/puzzles" else "/admin/puzzles"
    if parsed_return.query:
        destination += f"?{parsed_return.query}"
    return RedirectResponse(url=destination, status_code=303)


@app.post("/admin/word-banks")
def admin_create_word_bank(
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    mode: str = Form("manual"),
    category_id: int = Form(0),
    tag_ids: list[int] = Form(default=[]),
    description: str = Form(""),
    words: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = WordBank(
        name=name.strip(),
        slug=unique_slug(db, WordBank, slug or name),
        category_id=category_id or None,
        description=description.strip(),
        payload={"mode": mode if mode == "automatic" else "manual", "words": parse_words(words)},
    )
    bank.tags = db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(tag_ids))).all() if tag_ids else []
    db.add(bank)
    db.flush()
    sync_word_bank_words(db, bank, parse_words(words))
    db.commit()
    db.refresh(bank)
    return RedirectResponse(url=f"/admin/word-banks/{bank.id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}")
def admin_update_word_bank(
    bank_id: int,
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    mode: str = Form("manual"),
    category_id: int = Form(0),
    tag_ids: list[int] = Form(default=[]),
    description: str = Form(""),
    words: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = db.get(WordBank, bank_id)
    if bank is not None:
        bank.name = name.strip()
        bank.slug = unique_slug(db, WordBank, slug or name, bank.id)
        bank.category_id = category_id or None
        bank.description = description.strip()
        parsed_words = parse_words(words)
        selected_mode = mode if mode == "automatic" else "manual"
        bank.payload = {"mode": selected_mode, "words": parsed_words}
        bank.tags = db.scalars(select(PuzzleTag).where(PuzzleTag.id.in_(tag_ids))).all() if tag_ids else []
        if selected_mode == "manual" and parsed_words:
            sync_word_bank_words(db, bank, parsed_words)
        db.commit()
    return RedirectResponse(url=f"/admin/word-banks/{bank_id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}/words")
def admin_add_word_bank_word(
    bank_id: int,
    request: Request,
    word_definition: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    try:
        word_text, definition_text = word_definition.split(":", 1)
        word_id = int(word_text)
        definition_id = int(definition_text or 0)
    except ValueError:
        return RedirectResponse(url="/admin/word-banks", status_code=303)
    bank = db.get(WordBank, bank_id)
    word = db.get(DictionaryWord, word_id)
    definition = db.get(DictionaryDefinition, definition_id) if definition_id else None
    if bank is not None and word is not None:
        if definition is not None and definition.word_id != word.id:
            definition = None
        payload = bank.payload if isinstance(bank.payload, dict) else {}
        payload["mode"] = "manual"
        bank.payload = payload
        add_word_bank_link(db, bank, word, definition)
        db.commit()
    return RedirectResponse(url=f"/admin/word-banks/{bank_id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}/words/{link_id}/delete")
def admin_delete_word_bank_word(
    bank_id: int,
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    link = db.get(WordBankWord, link_id)
    if link is not None and link.word_bank_id == bank_id:
        db.delete(link)
        db.commit()
    return RedirectResponse(url=f"/admin/word-banks/{bank_id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}/archive")
def admin_archive_word_bank(bank_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = db.get(WordBank, bank_id)
    if bank is not None:
        bank.archived_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(url=f"/admin/word-banks/{bank_id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}/unarchive")
def admin_unarchive_word_bank(bank_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = db.get(WordBank, bank_id)
    if bank is not None:
        bank.archived_at = None
        db.commit()
    return RedirectResponse(url=f"/admin/word-banks/{bank_id}", status_code=303)


@app.post("/admin/word-banks/{bank_id}/delete")
def admin_delete_word_bank(bank_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    bank = db.get(WordBank, bank_id)
    if bank is not None:
        for puzzle in bank.puzzles:
            puzzle.word_bank_id = None
        bank.tags = []
        db.delete(bank)
        db.commit()
    return RedirectResponse(url="/admin/word-banks", status_code=303)


@app.post("/admin/dictionary")
def admin_create_dictionary_word(
    request: Request,
    word: str = Form(...),
    display_text: str = Form(""),
    clue: str = Form(""),
    part_of_speech: str = Form(""),
    tag_ids: list[int] = Form(default=[]),
    properties: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = get_or_create_word(db, word)
    if entry is not None:
        entry.display_text = display_text.strip() or normalize_word(word)
        entry.clue = clue.strip()
        entry.part_of_speech = part_of_speech.strip()
        entry.tags = tags_for_ids(db, tag_ids)
        entry.properties = {"notes": properties.strip()} if properties.strip() else {}
        ensure_definition_from_clue(db, entry)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{entry.id}" if entry is not None else "/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/import")
def admin_import_dictionary(
    request: Request,
    source_url: str = Form(...),
    source_type: str = Form("auto"),
    source_label: str = Form(""),
    source_api_token: str = Form(""),
    dry_run: bool = Form(True),
    tag_ids: list[int] = Form(default=[]),
    max_items: int = Form(500),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    context = admin_context(request, db, user, "dictionary")
    try:
        sources = fetch_dictionary_source(source_url, source_type, source_api_token)
        imported_words = parse_imported_words(sources)
        result = import_dictionary_words(
            db,
            imported_words,
            source_label=source_label or source_url,
            tag_ids=tag_ids,
            dry_run=dry_run,
            max_items=max_items,
        )
        result["source_count"] = len(sources)
        result["source_url"] = source_url
        result["source_type"] = source_type
    except ValueError as error:
        result = {
            "dry_run": dry_run,
            "source_url": source_url,
            "source_type": source_type,
            "errors": [str(error)],
        }
    context["dictionary_import_result"] = result
    return templates.TemplateResponse(request, "admin.html", context)


@app.post("/admin/dictionary/import-sources")
def admin_create_dictionary_import_source(
    request: Request,
    name: str = Form(...),
    source_url: str = Form(...),
    source_type: str = Form("puzzary"),
    source_label: str = Form(""),
    source_api_token: str = Form(""),
    sync_interval_hours: int = Form(24),
    max_items: int = Form(500),
    enabled: bool = Form(True),
    sync_now: bool = Form(False),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    source = DictionaryImportSource(
        name=name.strip(),
        source_url=source_url.strip(),
        source_type=source_type.strip() or "auto",
        source_label=source_label.strip(),
        source_api_token=source_api_token.strip(),
        sync_interval_hours=max(1, min(sync_interval_hours, 24 * 30)),
        max_items=max(1, min(max_items, 5000)),
        enabled=enabled,
    )
    schedule_next_dictionary_import(source, utcnow())
    db.add(source)
    db.commit()
    db.refresh(source)
    if sync_now:
        run_dictionary_import_source(db, source, dry_run=False)
    return RedirectResponse(url="/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/import-sources/{source_id}/sync")
def admin_sync_dictionary_import_source(source_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    source = db.get(DictionaryImportSource, source_id)
    if source is not None:
        run_dictionary_import_source(db, source, dry_run=False)
    return RedirectResponse(url="/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/import-sources/{source_id}/toggle")
def admin_toggle_dictionary_import_source(source_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    source = db.get(DictionaryImportSource, source_id)
    if source is not None:
        source.enabled = not source.enabled
        if source.enabled and source.next_sync_at is None:
            schedule_next_dictionary_import(source, utcnow())
        db.commit()
    return RedirectResponse(url="/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/import-sources/{source_id}/delete")
def admin_delete_dictionary_import_source(source_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    source = db.get(DictionaryImportSource, source_id)
    if source is not None:
        db.delete(source)
        db.commit()
    return RedirectResponse(url="/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/{word_id}")
def admin_update_dictionary_word(
    word_id: int,
    request: Request,
    display_text: str = Form(""),
    clue: str = Form(""),
    part_of_speech: str = Form(""),
    tag_ids: list[int] = Form(default=[]),
    properties: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        entry.display_text = display_text.strip() or entry.word
        entry.clue = clue.strip()
        entry.part_of_speech = part_of_speech.strip()
        entry.tags = tags_for_ids(db, tag_ids)
        entry.properties = {"notes": properties.strip()} if properties.strip() else {}
        ensure_definition_from_clue(db, entry)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/archive")
def admin_archive_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        entry.archived_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/unarchive")
def admin_unarchive_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        entry.archived_at = None
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/ban")
def admin_ban_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        entry.banned_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/unban")
def admin_unban_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        entry.banned_at = None
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/delete")
def admin_delete_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryWord, word_id)
    if entry is not None:
        linked_banks = [link.word_bank for link in entry.bank_links]
        for bank in linked_banks:
            payload_words = bank.payload.get("words", []) if isinstance(bank.payload, dict) else []
            if isinstance(payload_words, list):
                bank.payload = {"words": [word for word in payload_words if normalize_word(str(word)) != entry.word]}
        for definition in entry.definitions:
            definition.tags = []
        entry.tags = []
        entry.bank_links.clear()
        db.delete(entry)
        db.commit()
    return RedirectResponse(url="/admin/dictionary", status_code=303)


@app.post("/admin/dictionary/{word_id}/definitions")
def admin_create_dictionary_definition(
    word_id: int,
    request: Request,
    definition: str = Form(...),
    part_of_speech: str = Form(""),
    part_of_speech_tag: str = Form(""),
    clue_tag: str = Form(""),
    example: str = Form(""),
    tag_ids: list[int] = Form(default=[]),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    next_position = max((item.position for item in word.definitions), default=-1) + 1
    entry = DictionaryDefinition(
        definition=definition.strip(),
        part_of_speech=(part_of_speech_tag or part_of_speech).strip(),
        example=example.strip(),
        position=next_position,
        properties=properties_with_clues({}, clue_tag.splitlines()),
    )
    entry.tags = definition_tags_from_form(db, tag_ids, part_of_speech_tag or part_of_speech, clue_tag)
    word.definitions.append(entry)
    db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/definitions/{definition_id}")
def admin_update_dictionary_definition(
    word_id: int,
    definition_id: int,
    request: Request,
    definition: str = Form(...),
    part_of_speech: str = Form(""),
    part_of_speech_tag: str = Form(""),
    clue_tag: str = Form(""),
    example: str = Form(""),
    position: int = Form(0),
    tag_ids: list[int] = Form(default=[]),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryDefinition, definition_id)
    if entry is not None and entry.word_id == word_id:
        entry.definition = definition.strip()
        entry.part_of_speech = (part_of_speech_tag or part_of_speech).strip()
        entry.example = example.strip()
        entry.position = position
        entry.properties = properties_with_clues(entry.properties, clue_tag.splitlines())
        entry.tags = definition_tags_from_form(db, tag_ids, part_of_speech_tag or part_of_speech, clue_tag)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/definitions/{definition_id}/delete")
def admin_delete_dictionary_definition(
    word_id: int,
    definition_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryDefinition, definition_id)
    if entry is not None and entry.word_id == word_id:
        entry.tags = []
        db.delete(entry)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/definitions/{definition_id}/archive")
def admin_archive_dictionary_definition(
    word_id: int,
    definition_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryDefinition, definition_id)
    if entry is not None and entry.word_id == word_id:
        entry.archived_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionary/{word_id}/definitions/{definition_id}/unarchive")
def admin_unarchive_dictionary_definition(
    word_id: int,
    definition_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    entry = db.get(DictionaryDefinition, definition_id)
    if entry is not None and entry.word_id == word_id:
        entry.archived_at = None
        db.commit()
    return RedirectResponse(url=f"/admin/dictionary/{word_id}", status_code=303)


@app.post("/admin/dictionaries")
def admin_create_dictionary(
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
    words: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    dictionary = PuzzleDictionary(
        name=name.strip(),
        slug=unique_slug(db, PuzzleDictionary, slug or name),
        description=description.strip(),
        words=parse_words(words),
    )
    db.add(dictionary)
    db.commit()
    return RedirectResponse(url="/admin/word-banks", status_code=303)


@app.post("/admin/dictionaries/{dictionary_id}")
def admin_update_dictionary(
    dictionary_id: int,
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
    words: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    dictionary = db.get(PuzzleDictionary, dictionary_id)
    if dictionary is not None:
        dictionary.name = name.strip()
        dictionary.slug = unique_slug(db, PuzzleDictionary, slug or name, dictionary.id)
        dictionary.description = description.strip()
        dictionary.words = parse_words(words)
        db.commit()
    return RedirectResponse(url="/admin/word-banks", status_code=303)


@app.post("/admin/dictionaries/{dictionary_id}/delete")
def admin_delete_dictionary(dictionary_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    dictionary = db.get(PuzzleDictionary, dictionary_id)
    if dictionary is not None:
        db.delete(dictionary)
        db.commit()
    return RedirectResponse(url="/admin/word-banks", status_code=303)


@app.post("/admin/categories")
def admin_create_category(
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    db.add(PuzzleCategory(name=name.strip(), slug=unique_slug(db, PuzzleCategory, slug or name), description=description.strip()))
    db.commit()
    return RedirectResponse(url="/admin/tags", status_code=303)


@app.post("/admin/categories/{category_id}")
def admin_update_category(
    category_id: int,
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    category = db.get(PuzzleCategory, category_id)
    if category is not None:
        category.name = name.strip()
        category.slug = unique_slug(db, PuzzleCategory, slug or name, category.id)
        category.description = description.strip()
        db.commit()
    return RedirectResponse(url="/admin/tags", status_code=303)


@app.post("/admin/categories/{category_id}/delete")
def admin_delete_category(category_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    category = db.get(PuzzleCategory, category_id)
    if category is not None:
        for puzzle in category.puzzles:
            puzzle.category_id = None
        for bank in category.word_banks:
            bank.category_id = None
        db.delete(category)
        db.commit()
    return RedirectResponse(url="/admin/tags", status_code=303)


@app.post("/admin/tags")
def admin_create_tag(
    request: Request,
    name: str = Form(...),
    tag_type: str = Form("General"),
    slug: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    normalized_type = normalize_tag_type(tag_type)
    tag = PuzzleTag(
        name=name.strip(),
        tag_type=normalized_type,
        slug=unique_slug(db, PuzzleTag, slug or typed_tag_slug(normalized_type, name)),
    )
    db.add(tag)
    db.commit()
    return RedirectResponse(url=f"/admin/tags/{tag.id}", status_code=303)


@app.post("/admin/tags/{tag_id}")
def admin_update_tag(
    tag_id: int,
    request: Request,
    name: str = Form(...),
    tag_type: str = Form("General"),
    slug: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tag = db.get(PuzzleTag, tag_id)
    if tag is not None:
        normalized_type = normalize_tag_type(tag_type)
        tag.name = name.strip()
        tag.tag_type = normalized_type
        tag.slug = unique_slug(db, PuzzleTag, slug or typed_tag_slug(normalized_type, name), tag.id)
        db.commit()
    return RedirectResponse(url=f"/admin/tags/{tag_id}", status_code=303)


@app.post("/admin/tags/{tag_id}/delete")
def admin_delete_tag(tag_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    tag = db.get(PuzzleTag, tag_id)
    if tag is not None:
        tag.puzzles = []
        tag.word_banks = []
        tag.dictionary_words = []
        tag.dictionary_definitions = []
        db.delete(tag)
        db.commit()
    return RedirectResponse(url="/admin/tags", status_code=303)


@app.get('/groups', response_class=HTMLResponse)
def group_lobby_page(request: Request, q: str = '', puzzle_type: str = '', available: str = 'any',
                     password: str = 'any', sort: str = 'recent', db: Session = Depends(get_db)):
    from app.groups import public_lobby_items
    lobby = public_lobby_items(db, q, puzzle_type, available, password, sort)
    response = templates.TemplateResponse(request, 'group_lobby.html', {
        'request': request,
        'current_user': current_user(request, db),
        'demo_group_puzzles': server_demo.group_puzzles(db),
        'groups': lobby['groups'],
        'filters': lobby['filters'],
        'puzzle_types': [{'slug': item.slug, 'label': item.label} for item in list_puzzle_types() if item.collaboration],
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/groups/{group_id}')
def group_invite(group_id: str, request: Request, spectator: bool | None = None, db: Session = Depends(get_db)):
    from app.groups import group_for
    if server_demo.is_live_room(group_id):
        from app.server_demo_groups import invite_page

        return invite_page(request, db, group_id)
    group = group_for(db, group_id)
    role = f'&spectator={int(spectator)}' if spectator is not None else ''
    return RedirectResponse(f'/puzzles/{group.puzzle_id}?group={group.id}{role}', status_code=303)


@app.get("/offline", response_class=HTMLResponse)
def offline_library(request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    return templates.TemplateResponse(request, "offline_library.html", {
        "request": request,
        "current_user": user,
    }, headers={"Cache-Control": "private, no-store", "X-Puzzary-Offline-Scope": str(user.id)})


def offline_play_context(request: Request, db: Session, puzzle: Puzzle, user) -> dict:
    progress = progress_record_for_user(db, puzzle, user)
    progress_payload = progress.progress_payload if progress is not None else {}
    progress_answers = progress_payload.get("answers", {})
    if not isinstance(progress_answers, dict):
        progress_answers = {}
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    puzzle_template_name = f"puzzle_types/{puzzle.puzzle_type}.html"
    return {
        "request": request,
        "puzzle": puzzle,
        "play_payload": public_play_payload(puzzle),
        "current_user": user,
        "progress_found_words": found_words_for_progress(progress),
        "progress_payload": progress_payload,
        "progress_answers": progress_answers,
        "group_id": "",
        "puzzle_type_definition": puzzle_type,
        "puzzle_template": puzzle_template_name,
        "has_puzzle_template": template_exists(puzzle_template_name),
        "hide_app_chrome": True,
        "offline_copy": True,
        "offline_verification": offline_verification(puzzle),
    }


@app.get("/offline/puzzles/{puzzle_id}", response_class=HTMLResponse)
def offline_puzzle_page(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    eligible, reason = offline_puzzle_eligibility(puzzle, user)
    if not eligible:
        raise HTTPException(409, reason)
    require_series_access(db, puzzle, user, series_group_for_request(request, db, puzzle))
    response = templates.TemplateResponse(
        request, "offline_puzzle.html", offline_play_context(request, db, puzzle, user),
        headers={"Cache-Control": "private, no-store", "X-Puzzary-Offline-Scope": str(user.id)},
    )
    return response


def share_preview_path(request: Request, kind: str, item_id: str) -> str:
    root = request.scope.get("root_path", "").rstrip("/")
    return f"{root}/{kind}/{quote(item_id, safe='')}/share"


def puzzle_share_available(puzzle: Puzzle | None) -> bool:
    if (
        puzzle is None
        or not puzzle.public_share_preview
        or not puzzle_is_published(puzzle)
        or puzzle.access_password_hash
    ):
        return False
    metadata = puzzle.puzzle_metadata or {}
    visibility = str(metadata.get("visibility", "")).lower()
    if puzzle_is_unlisted(puzzle) and visibility != "unlisted":
        return False
    archive_at = normalize_publish_at(puzzle.auto_archive_at)
    if archive_at is not None and archive_at <= utcnow():
        return False
    return not any(
        membership.series.archived_at is None
        and membership.series.require_previous
        and any(
            (entry.position, entry.id) < (membership.position, membership.id)
            and (series_entry_available(entry) or puzzle_is_scheduled(entry.puzzle))
            for entry in membership.series.entries
        )
        for membership in puzzle.series_entries
    )


def guest_share_preview_available(puzzle: Puzzle) -> bool:
    return not puzzle_is_unlisted(puzzle) and puzzle_share_available(puzzle)


templates.env.globals["puzzle_share_available"] = puzzle_share_available
templates.env.globals["guest_share_preview_available"] = guest_share_preview_available


def series_share_available(series: PuzzleSeries | None) -> bool:
    return series is not None and series.public_share_preview and series.archived_at is None


def public_share_preview(request: Request, db: Session, kind: str, item) -> SocialPreview | None:
    if kind == "puzzles":
        if not puzzle_share_available(item):
            return None
        module = get_puzzle_type(item.puzzle_type)
        label = module.label if module else item.puzzle_type.replace("_", " ").title()
        description = f"{label} puzzle on Puzzary."
        artwork = puzzle_preview_artwork(db, item)
        if artwork is None and module:
            if item.puzzle_type in LIBRARY_ARTWORK_OPTIONS:
                # Always use a generic diagram when reference or progressive artwork is hidden.
                artwork = diagram({"kind": item.puzzle_type, "label": label})
            else:
                artwork = diagram(puzzle_preview(item, {}))
    elif kind == "series":
        if not series_share_available(item):
            return None
        description = item.description.strip()[:300] or "A puzzle series on Puzzary."
        artwork = None
    else:
        if item is None or item.visibility != "public":
            return None
        description = item.description.strip()[:300] or "A puzzle collection on Puzzary."
        artwork = puzzle_artwork(lambda _payload: item.cover_image, {})
    url = app_base_url(db) + share_preview_path(request, kind, item.id)
    return SocialPreview(item.title, description, url, artwork)


@app.get("/puzzles/{item_id}/share", response_class=HTMLResponse)
@app.get("/series/{item_id}/share", response_class=HTMLResponse)
@app.get("/collections/{item_id}/share", response_class=HTMLResponse)
def public_share_page(item_id: str, request: Request, db: Session = Depends(get_db)):
    return share_response(item_id, request, db)


@app.get("/puzzles/{item_id}/share/card.png", response_class=Response, responses={200: {"content": {"image/png": {}}}})
@app.get("/series/{item_id}/share/card.png", response_class=Response, responses={200: {"content": {"image/png": {}}}})
@app.get("/collections/{item_id}/share/card.png", response_class=Response, responses={200: {"content": {"image/png": {}}}})
def public_share_card(item_id: str, request: Request, db: Session = Depends(get_db)):
    return share_response(item_id, request, db, card=True)


@app.put("/api/puzzles/{item_id}/share-preview")
@app.put("/api/series/{item_id}/share-preview")
def api_set_public_share_preview(
    item_id: str, request: Request, enabled: bool = Body(embed=True), db: Session = Depends(get_db),
):
    user = require_admin_api(request, db)
    is_series = request.scope["route"].path.startswith("/api/series/")
    item = db.get(PuzzleSeries if is_series else Puzzle, item_id)
    if item is None:
        raise HTTPException(404, "Item not found")
    require_owned(user, "puzzles", "metadata", item.created_by_id)
    require_owned(user, "puzzles", "publish", item.created_by_id)
    item.public_share_preview = enabled
    db.commit()
    available = series_share_available(item) if is_series else puzzle_share_available(item)
    kind = "series" if is_series else "puzzles"
    return {
        "enabled": enabled,
        "url": app_base_url(db) + share_preview_path(request, kind, item_id) if available else None,
    }


def share_response(item_id: str, request: Request, db: Session, *, card: bool = False):
    kind = request.scope["route"].path.split("/")[1]
    if kind == "puzzles":
        item = db.get(Puzzle, item_id, options=[
            library_metadata(db), defer(Puzzle.play_payload), defer(Puzzle.print_payload), defer(Puzzle.solution_payload),
        ])
    else:
        item = db.get(PuzzleSeries if kind == "series" else PuzzleCollection, item_id)
    preview = public_share_preview(request, db, kind, item)
    if card:
        if preview is None:
            raise HTTPException(404, "Preview unavailable", headers=PREVIEW_HEADERS)
        return Response(render_card(preview), media_type="image/png", headers=PREVIEW_HEADERS)
    return render_public_share(request, item_id, preview, kind=kind, series=item if kind == "series" else None)


def render_public_share(request: Request, item_id: str, preview: SocialPreview | None, *, kind="puzzles", series=None):
    root = request.scope.get("root_path", "").rstrip("/")
    entries = []
    if preview is not None and series is not None:
        entries = [
            {"title": entry.puzzle.title, "url": share_preview_path(request, "puzzles", entry.puzzle_id)}
            for entry in series.entries
            if puzzle_share_available(entry.puzzle)
        ]
    return templates.TemplateResponse(
        request, "social_share.html", {
            "share_root": root,
            "social_preview": preview,
            "entries": entries,
            "play_url": f"{root}/{kind}/{quote(item_id, safe='')}?play=1" if preview and kind != "series" else None,
            "open_label": "Open collection" if kind == "collections" else "Open puzzle",
        },
        status_code=200 if preview is not None else 404,
        headers=PREVIEW_HEADERS,
    )


@app.get("/puzzles/{puzzle_id}", response_class=HTMLResponse)
def puzzle_page(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    group_id = request.query_params.get('group', '')
    demo_live_group = server_demo.is_live_room(group_id)
    user = current_user(request, db)
    if server_demo.ENABLED:
        if demo_live_group:
            from app.models import GroupSolve
            from app.server_demo_groups import require_player, room_available

            room = db.get(GroupSolve, group_id)
            if not room_available(room):
                return RedirectResponse(f"/groups/{group_id}", status_code=303, headers=demo_mode.HEADERS)
            try:
                require_player(request, db, room)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return RedirectResponse(f"/groups/{group_id}", status_code=303, headers=demo_mode.HEADERS)
        if not server_demo.is_demo_account(user):
            return RedirectResponse("/login", status_code=303, headers=demo_mode.HEADERS)
        if not group_id:
            return RedirectResponse(f"/demo/puzzles/{puzzle_id}", status_code=303, headers=demo_mode.HEADERS)
        if (not demo_live_group and group_id != server_demo.ROOM_ID) or not user.can("groups.join"):
            raise HTTPException(404, "This demo room is unavailable.")
    if not user and group_id:
        from app.groups import group_for, guests_allowed, require_group_user, member_for, writable
        group = group_for(db, group_id)
        if group.puzzle_id != puzzle_id:
            return RedirectResponse(f'/groups/{group.id}', status_code=303)
        guest_puzzle = db.get(Puzzle, group.puzzle_id)
        if not puzzle_is_published(guest_puzzle):
            raise HTTPException(404, 'Puzzle not found')
        if guests_allowed(db, group):
            try:
                user = require_group_user(request, db, group, spectator=request.query_params.get('spectator') == '1')
            except HTTPException as error:
                if error.status_code not in {401, 423}:
                    raise
                writable(group)
                return templates.TemplateResponse(request, 'group_guest_join.html', {
                    'request': request, 'group': group, 'password_protected': bool(group.password_hash),
                    'puzzle_password_protected': bool(guest_puzzle and guest_puzzle.access_password_hash),
                    'current_user': None,
                })
            member = member_for(db, group, user, active=False)
            if member.status == 'removed':
                raise HTTPException(403, 'You were removed from this session')
    if not user and not group_id:
        user = guest_link_user_for_puzzle(request, db, puzzle_id)
        if not user and not request.query_params:
            shared = db.get(Puzzle, puzzle_id, options=[
                library_metadata(db), defer(Puzzle.play_payload), defer(Puzzle.print_payload), defer(Puzzle.solution_payload),
            ])
            preview = public_share_preview(request, db, "puzzles", shared)
            if preview is not None:
                return render_public_share(request, puzzle_id, preview)
    if not user:
        user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    is_guest = getattr(user, 'is_guest', False)
    if is_guest and not puzzle_is_published(puzzle):
        raise HTTPException(status_code=403, detail="Puzzle access denied")
    if not is_guest and not can_view(user, puzzle, play=True):
        raise HTTPException(status_code=403, detail="Puzzle access denied")
    if not is_guest:
        authorize_request(request, db, user)
    if not puzzle_access_granted(request, puzzle):
        return templates.TemplateResponse(request, "puzzle_unlock.html", {
            "request": request,
            "puzzle": puzzle,
            "current_user": user,
            "return_to": str(request.url.path) + (f"?{request.url.query}" if request.url.query else ""),
            "error": "",
        }, status_code=423)
    series_group = series_group_for_request(request, db, puzzle)
    try:
        series_contexts = require_series_access(db, puzzle, user, series_group)
    except HTTPException as error:
        if error.status_code != 423:
            raise
        return templates.TemplateResponse(request, "series_locked.html", {
            "request": request,
            "current_user": user,
            "puzzle": puzzle,
            "series_contexts": puzzle_series_contexts(db, puzzle, user, series_group),
            "error": error.detail,
        }, status_code=423)
    users = [] if is_guest else db.scalars(select(User).where(
        User.registration_source.is_distinct_from(DELETED_USER_SOURCE),
    ).order_by(User.display_name)).all()
    attempts = [] if is_guest else db.scalars(
        select(PuzzleAttempt).where(PuzzleAttempt.puzzle_id == puzzle_id, PuzzleAttempt.play_version == puzzle.play_version).order_by(desc(PuzzleAttempt.created_at)).limit(10)
    ).all()
    photos = [] if is_guest else db.scalars(
        select(PuzzlePhoto).where(PuzzlePhoto.puzzle_id == puzzle_id).order_by(desc(PuzzlePhoto.created_at)).limit(10)
    ).all()
    if not is_guest and not user.can('activity.view'):
        attempts = [a for a in attempts if a.user_id == user.id]
        photos = [p for p in photos if p.user_id == user.id]
    progress = progress_record_for_user(db, puzzle, user)
    progress_payload = progress.progress_payload if progress is not None else {}
    progress_answers = progress_payload.get("answers", {})
    if not isinstance(progress_answers, dict):
        progress_answers = {}
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if group_id:
        from app.groups import group_for
        group = group_for(db, group_id)
        if group.puzzle_id != puzzle_id:
            return RedirectResponse(f'/groups/{group.id}', status_code=303)
        revisions.assert_group_version(db, group, puzzle)
        progress_payload = {}
        progress_answers = {}
    puzzle_template_name = f"puzzle_types/{puzzle.puzzle_type}.html"
    solution_template_name = f"puzzle_solutions/{puzzle.puzzle_type}.html"
    has_puzzle_template = template_exists(puzzle_template_name)
    has_solution_template = template_exists(solution_template_name)
    offline_eligible, offline_reason = offline_puzzle_eligibility(puzzle, user)
    if group_id:
        offline_eligible = False
        offline_reason = "Group Solve stays online-only."
    return_to = safe_library_return_to(request.query_params.get("return_to", "/library"))
    return templates.TemplateResponse(
        request,
        "puzzle.html",
        {
            "request": request,
            "puzzle": puzzle,
            "play_payload": public_play_payload(puzzle),
            "users": users,
            "attempts": attempts,
            "photos": photos,
            "current_user": user,
            "progress_found_words": found_words_for_progress(progress),
            "progress_payload": progress_payload,
            "progress_answers": progress_answers,
            "group_id": group_id,
            "demo_live_group": demo_live_group,
            "publication_state": puzzle_publication_state(puzzle),
            "puzzle_type_definition": puzzle_type,
            "puzzle_template": puzzle_template_name,
            "solution_template": solution_template_name,
            "has_puzzle_template": has_puzzle_template,
            "has_solution_template": has_solution_template,
            "playable_puzzle_type": puzzle_type is not None and puzzle_type.supports_web_play and has_puzzle_template,
            "return_to": return_to,
            "public_share_url": app_base_url(db) + share_preview_path(request, "puzzles", puzzle.id)
            if not is_guest and not group_id and puzzle_share_available(puzzle) else None,
            "series_contexts": series_contexts,
            "series_completion_message": next((
                context["current"]["entry"].completion_message for context in series_contexts
                if context["current"] and context["current"]["entry"].completion_message
            ), ""),
            "offline_eligible": offline_eligible,
            "offline_reason": offline_reason,
        },
    )


@app.post("/puzzles/{puzzle_id}/unlock", response_class=HTMLResponse)
def unlock_puzzle(
    puzzle_id: str,
    request: Request,
    password: str = Form(""),
    return_to: str = Form(""),
    db: Session = Depends(get_db),
):
    user = current_user(request, db) or guest_link_user_for_puzzle(request, db, puzzle_id)
    if user is None:
        return RedirectResponse(url=f"/login?return_to={quote('/puzzles/' + puzzle_id)}", status_code=303)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None or (not getattr(user, "is_guest_link", False) and not can_view(user, puzzle, play=True)):
        raise HTTPException(404, "Puzzle not found")
    try:
        require_puzzle_access(request, puzzle, password)
    except HTTPException as error:
        if error.status_code == 429:
            raise
        return templates.TemplateResponse(request, "puzzle_unlock.html", {
            "request": request,
            "puzzle": puzzle,
            "current_user": user,
            "return_to": return_to,
            "error": "That puzzle password was not accepted.",
        }, status_code=423)
    target = return_to if return_to.startswith(f"/puzzles/{puzzle.id}") else f"/puzzles/{puzzle.id}"
    return RedirectResponse(target, status_code=303)


@app.get("/puzzles/{puzzle_id}/print", response_class=HTMLResponse)
def puzzle_print_page(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_web_series_puzzle(request, db, user, puzzle_id)
    return render_puzzle_print_page(puzzle_id, request, db, user, show_toolbar=True)


@app.get("/puzzles/{puzzle_id}/print/render", response_class=HTMLResponse)
def puzzle_print_render_page(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    if token := request.query_params.get('render_token'):
        try:
            payload = URLSafeTimedSerializer(SESSION_SECRET,salt='puzzary-print-render').loads(token,max_age=900)
        except BadSignature:
            raise HTTPException(401,'Print link expired or invalid; request a new print preview')
        user = db.get(User,payload.get('user_id'))
        if payload.get('puzzle_id') != puzzle_id or not user or payload.get('session_version') != user.session_version:
            raise HTTPException(401,'Print link expired or invalid')
        puzzle = db.get(Puzzle, puzzle_id)
        if puzzle and puzzle.access_password_hash and not hmac.compare_digest(
            str(payload.get('puzzle_access', '')), puzzle_unlock_fingerprint(puzzle)
        ):
            raise HTTPException(401, 'Print link expired or invalid')
        if payload.get('api'): require_permission(user,'api.use')
        authorize_request(request,db,user)
    else:
        user = require_api_user(request,db)
    response = render_puzzle_print_page(puzzle_id, request, db, user, show_toolbar=False)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.get("/puzzles/{puzzle_id}/print.pdf")
def puzzle_pdf_download(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_web_series_puzzle(request, db, user, puzzle_id)
    return puzzle_pdf_response(puzzle_id, request, db, user)


@app.get("/api/puzzles/{puzzle_id}/print.pdf")
def api_puzzle_pdf(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_api_user(request, db)
    return puzzle_pdf_response(puzzle_id, request, db, user)


@app.get("/api/puzzles/{puzzle_id}/print.png")
def api_puzzle_png(puzzle_id: str, request: Request, db: Session = Depends(get_db)):
    """Return a printable puzzle as an image for automation consumers."""
    user = require_api_user(request, db)
    rendered = render_puzzle_print_page(puzzle_id, request, db, user, show_toolbar=False, pdf_mode=True)
    layout = rendered.context["print_layout"]
    try:
        image = render_png(rendered.body.decode("utf-8"), layout)
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "10"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PlaywrightError as exc:
        raise HTTPException(status_code=503, detail="Image rendering failed. Please retry.") from exc
    return Response(image, media_type="image/png", headers={
        "Content-Disposition": f'inline; filename="puzzary-{puzzle_id}.png"',
        "Cache-Control": "private, no-store",
    })


def puzzle_pdf_response(puzzle_id: str, request: Request, db: Session, user: User) -> Response:
    rendered = render_puzzle_print_page(puzzle_id, request, db, user, show_toolbar=False, pdf_mode=True)
    layout = rendered.context["print_layout"]
    try:
        pdf = render_pdf(rendered.body.decode("utf-8"), layout)
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "10"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PlaywrightError as exc:
        raise HTTPException(status_code=503, detail="PDF rendering failed. Please retry.") from exc
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="puzzary-{puzzle_id}-{layout["page_size"]}.pdf"',
        "Cache-Control": "private, no-store",
    })


def printable_progress_state(
    puzzle: Puzzle,
    puzzle_type,
    request: Request,
    db: Session,
    user: User | None,
) -> tuple[str, dict, str]:
    mode = str(request.query_params.get("mode", "blank")).strip().lower()
    if mode not in {"blank", "current"}:
        raise HTTPException(status_code=422, detail="Print mode must be blank or current")
    if mode == "blank":
        return mode, {}, "Blank puzzle"
    if not puzzle_type.supports_current_print:
        raise HTTPException(status_code=422, detail="This puzzle type does not support current-state printing")
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to print current puzzle progress")

    group_id = str(request.query_params.get("group", "")).strip()
    if group_id:
        from app.groups import group_for, member_for
        group = group_for(db, group_id)
        if group.puzzle_id != puzzle.id:
            raise HTTPException(status_code=409, detail="The Group Solve is on a different puzzle")
        member_for(db, group, user)
        state = deepcopy(group.state or {})
        source = "Current shared Group Solve state"
    else:
        progress = progress_record_for_user(db, puzzle, user)
        state = deepcopy(progress.progress_payload or {}) if progress is not None else {}
        source = "Current saved puzzle state"

    # Attribution and per-player server bookkeeping are not part of a printed
    # puzzle and can disclose identities without improving the rendering.
    for key in list(state):
        if str(key).startswith("_") or key in {"player_penalties", "current_penalty"}:
            state.pop(key, None)
    return mode, state, source


def printable_found_word_cells(puzzle: Puzzle, progress: dict) -> set[str]:
    found = {str(word).strip().upper() for word in progress.get("found_words", []) if str(word).strip()}
    cells = set()
    solution = puzzle.solution_payload if isinstance(puzzle.solution_payload, dict) else {}
    for placement in solution.get("placements", []):
        if not isinstance(placement, dict) or str(placement.get("word", "")).upper() not in found:
            continue
        start, direction = placement.get("start", []), placement.get("direction", [])
        word = str(placement.get("word", ""))
        if len(start) != 2 or len(direction) != 2:
            continue
        for index in range(len(word)):
            cells.add(f"{int(start[0]) + int(direction[0]) * index},{int(start[1]) + int(direction[1]) * index}")
    return cells


def render_puzzle_print_page(
    puzzle_id: str,
    request: Request,
    db: Session,
    user: User | None,
    show_toolbar: bool,
    pdf_mode: bool = False,
) -> HTMLResponse:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    if user is not None:
        require_series_access(db, puzzle, user, series_group_for_request(request, db, puzzle))
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None or not puzzle_type.supports_print or puzzle_type.digital_only:
        raise HTTPException(status_code=404, detail="This puzzle does not support printing")
    print_mode, print_progress, print_state_label = printable_progress_state(
        puzzle, puzzle_type, request, db, user
    )
    print_layout = apply_print_request_layout(print_layout_context(puzzle, puzzle_type, db), request)
    printable_puzzle = SimpleNamespace(
        id=puzzle.id, title=puzzle.title, puzzle_type=puzzle.puzzle_type,
        theme=puzzle.theme, difficulty=puzzle.difficulty, prompt=puzzle.prompt,
    )
    return templates.TemplateResponse(
        request,
        "print.html",
        {
            "request": request,
            "puzzle": printable_puzzle,
            "current_user": user,
            "puzzle_type_definition": puzzle_type,
            "print_payload": puzzle.print_payload or {},
            "print_mode": print_mode,
            "print_progress": print_progress,
            "print_found_word_cells": printable_found_word_cells(puzzle, print_progress),
            "print_state_label": print_state_label,
            "supports_current_print": puzzle_type.supports_current_print,
            "has_module_print_template": template_exists(f"puzzle_print/{puzzle.puzzle_type}.html"),
            "print_layout": print_layout,
            "print_gimme_cells": printable_gimme_cells(puzzle),
            "print_gimme_words": printable_gimme_words(puzzle),
            "print_gimme_entries": printable_gimme_entries(puzzle),
            "show_print_toolbar": show_toolbar,
            "hide_app_chrome": not show_toolbar,
            "print_pdf_css": (BASE_DIR / "static" / "styles.css").read_text(encoding="utf-8") if pdf_mode else None,
        },
    )


@app.post("/web/puzzles/{puzzle_id}/attempts")
def web_attempt_puzzle(
    puzzle_id: str,
    request: Request,
    answer: str = Form(...),
    play_version: int | None = Form(None),
    puzzle_revision: int | None = Form(None),
    db: Session = Depends(get_db),
):
    user = current_user(request, db) or guest_link_user_for_puzzle(request, db, puzzle_id)
    if not getattr(user, "is_guest_link", False):
        user = require_web_user(request, db)
        if isinstance(user, RedirectResponse):
            return user
    else:
        authorize_request(request, db, user)
    require_web_series_puzzle(request, db, user, puzzle_id)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    db.info["puzzle_play_revision"] = revisions.select_play_revision(db, puzzle, play_version, puzzle_revision)
    result = (submit_guest_attempt(db, puzzle, user, answer) if getattr(user, "is_guest_link", False)
              else submit_puzzle_attempt(puzzle_id, answer, user.id, db))
    celebration = "?celebrate=1" if result.is_correct else ""
    return RedirectResponse(url=f"/puzzles/{puzzle_id}{celebration}", status_code=303)


@app.post("/web/puzzles/{puzzle_id}/photos")
def web_upload_photo(
    puzzle_id: str,
    request: Request,
    notes: str = Form(""),
    attempt_id: int | None = Form(None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_web_series_puzzle(request, db, user, puzzle_id)
    save_photo(puzzle_id, file, notes, user.id, db, attempt_id=attempt_id)
    return RedirectResponse(url=f"/puzzles/{puzzle_id}", status_code=303)


@app.get("/web/puzzles/{puzzle_id}/photos/{photo_id}/content")
def web_photo_content(
    puzzle_id: str,
    photo_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    photo = db.get(PuzzlePhoto, photo_id)
    if photo is None or photo.puzzle_id != puzzle_id:
        raise HTTPException(status_code=404, detail="Photo submission not found")
    if photo.user_id != user.id and not user.can("activity.view"):
        raise HTTPException(status_code=403, detail="Photo submission access denied")
    target = stored_photo_path(photo.file_path)
    return FileResponse(
        target,
        media_type=photo_media_type(target),
        filename=photo.original_filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.post("/web/puzzles/{puzzle_id}/photos/{photo_id}/delete")
def web_delete_photo(
    puzzle_id: str,
    photo_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    photo = db.get(PuzzlePhoto, photo_id)
    if photo is None or photo.puzzle_id != puzzle_id:
        raise HTTPException(status_code=404, detail="Photo submission not found")
    if photo.user_id != user.id and not user.can("activity.view"):
        raise HTTPException(status_code=403, detail="Photo submission access denied")
    file_path = photo.file_path
    db.delete(photo)
    db.commit()
    delete_photo_file(file_path)
    remove_empty_photo_directory(puzzle_id)
    return RedirectResponse(url=f"/puzzles/{puzzle_id}", status_code=303)


@app.post("/web/puzzles/{puzzle_id}/reset")
def web_reset_puzzle(
    puzzle_id: str, request: Request, play_version: int | None = Form(None),
    puzzle_revision: int | None = Form(None), db: Session = Depends(get_db),
):
    user = require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require_web_series_puzzle(request, db, user, puzzle_id)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    db.info["puzzle_play_revision"] = revisions.select_play_revision(db, puzzle, play_version, puzzle_revision)
    reset_user_puzzle(puzzle_id, user.id, db)
    return RedirectResponse(url=f"/puzzles/{puzzle_id}", status_code=303)


@app.post("/api/users")
def create_user(payload: UserCreate, request: Request, response: Response,
                db: Session = Depends(get_db)) -> dict[str, int | str | bool]:
    actor = require_admin_api(request, db)
    email, mail_settings = payload.email, None
    if payload.email_invite:
        email, mail_settings = password_setup_invite_settings(db, email, payload.password)
    user, setup_token = create_user_record(
        db, payload.display_name, email, password=payload.password, invited=not payload.password.strip(),
    )
    audit(db, actor, 'user', user.id, 'user.created', {}, {'display_name':user.display_name,'roles':[r.id for r in user.roles]})
    db.commit()
    sent = bool(mail_settings is not None and setup_token and send_password_setup_invite(db, user, setup_token, mail_settings))
    response.headers["Cache-Control"] = "no-store"
    link = ""
    if setup_token and not sent:
        link = registration_invite_url(setup_token, db)
    result = {
        "id": user.id,
        "display_name": "" if user.registration_source == OPEN_NAME_INVITE_SOURCE else user.display_name,
        "requires_password_setup": bool(setup_token),
        "setup_url": link,
    }
    if payload.email_invite:
        result["invite_email_sent"] = sent
    return result


@app.get("/api/admin/oidc/providers")
def api_list_oidc_providers(request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    return {
        "login_mode": oidc_login_mode(db),
        "local_accounts_default": True,
        "local_admin_recovery": True,
        "callback_url": oidc_callback_url(db),
        "providers": [
            oidc_provider_payload(provider, db)
            for provider in db.scalars(select(OIDCProvider).order_by(OIDCProvider.display_name, OIDCProvider.id))
        ],
    }


@app.post("/api/admin/oidc/providers", status_code=201)
def api_create_oidc_provider(
    payload: OIDCProviderWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    provider = OIDCProvider(created_by_id=user.id)
    try:
        update_oidc_provider(
            db, provider,
            display_name=payload.display_name,
            issuer_url=payload.issuer_url,
            client_id=payload.client_id,
            client_secret=payload.client_secret,
            scopes=payload.scopes,
            provisioning_mode=payload.provisioning_mode,
            default_role_id=payload.default_role_id,
            admission_claim=payload.admission_claim,
            admission_values=payload.admission_values,
            sync_display_name_on_login=payload.sync_display_name_on_login,
            sync_email_on_login=payload.sync_email_on_login,
            sync_mappings_on_login=payload.sync_mappings_on_login,
            enabled=payload.enabled,
            lifecycle_sync_enabled=payload.lifecycle_sync_enabled,
            lifecycle_webhook_secret=payload.lifecycle_webhook_secret or None,
            lifecycle_disable_local_access=payload.lifecycle_disable_local_access,
        )
        if db.scalar(select(OIDCProvider.id).where(OIDCProvider.issuer_url == provider.issuer_url)) is not None:
            raise OIDCError("A provider with that issuer already exists.")
    except OIDCError as oidc_error:
        raise HTTPException(400, str(oidc_error)) from oidc_error
    db.add(provider)
    db.flush()
    audit(db, user, "oidc_provider", provider.id, "oidc.created", {}, {"issuer": provider.issuer_url})
    db.commit()
    db.refresh(provider)
    return oidc_provider_payload(provider, db)


@app.patch("/api/admin/oidc/providers/{provider_id}")
def api_update_oidc_provider(
    provider_id: int,
    payload: OIDCProviderPatch,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    values = payload.model_dump(exclude_unset=True)
    before = oidc_provider_payload(provider, db)
    try:
        update_oidc_provider(
            db, provider,
            display_name=values.get("display_name", provider.display_name),
            issuer_url=values.get("issuer_url", provider.issuer_url),
            client_id=values.get("client_id", provider.client_id),
            client_secret=values.get("client_secret") or None,
            scopes=values.get("scopes", provider.scopes),
            provisioning_mode=values.get("provisioning_mode", provider.provisioning_mode),
            default_role_id=values.get("default_role_id", provider.default_role_id),
            admission_claim=values.get("admission_claim", provider.admission_claim),
            admission_values=values.get("admission_values", provider.admission_values),
            sync_display_name_on_login=values.get(
                "sync_display_name_on_login", provider.sync_display_name_on_login
            ),
            sync_email_on_login=values.get("sync_email_on_login", provider.sync_email_on_login),
            sync_mappings_on_login=values.get("sync_mappings_on_login", provider.sync_mappings_on_login),
            enabled=values.get("enabled", provider.enabled),
            lifecycle_sync_enabled=values.get("lifecycle_sync_enabled", provider.lifecycle_sync_enabled),
            lifecycle_webhook_secret=values.get("lifecycle_webhook_secret") or None,
            remove_lifecycle_webhook_secret=values.get("remove_lifecycle_webhook_secret", False),
            lifecycle_disable_local_access=values.get(
                "lifecycle_disable_local_access", provider.lifecycle_disable_local_access
            ),
        )
        duplicate = db.scalar(
            select(OIDCProvider.id).where(
                OIDCProvider.issuer_url == provider.issuer_url,
                OIDCProvider.id != provider.id,
            )
        )
        if duplicate is not None:
            raise OIDCError("A provider with that issuer already exists.")
    except OIDCError as oidc_error:
        db.rollback()
        raise HTTPException(400, str(oidc_error)) from oidc_error
    restore_local_login_if_no_oidc_provider(db)
    audit(db, user, "oidc_provider", provider.id, "oidc.updated", before, oidc_provider_payload(provider, db))
    db.commit()
    return oidc_provider_payload(provider, db)


@app.delete("/api/admin/oidc/providers/{provider_id}", status_code=204)
def api_delete_oidc_provider(provider_id: int, request: Request, db: Session = Depends(get_db)) -> Response:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    identity_count = db.scalar(
        select(func.count()).select_from(OIDCIdentity).where(OIDCIdentity.provider_id == provider.id)
    ) or 0
    if provider.enabled or identity_count:
        raise HTTPException(409, "Disable the provider and remove linked identities before deleting it")
    audit(db, user, "oidc_provider", provider.id, "oidc.deleted", oidc_provider_payload(provider, db), {})
    db.delete(provider)
    restore_local_login_if_no_oidc_provider(db)
    db.commit()
    return Response(status_code=204)


@app.post("/api/admin/oidc/providers/{provider_id}/mappings", status_code=201)
def api_create_oidc_mapping(
    provider_id: int, payload: OIDCClaimMappingWrite, request: Request, db: Session = Depends(get_db)
) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    try:
        mapping = save_oidc_claim_mapping(db, provider, actor, payload)
        db.commit()
    except OIDCError as error:
        db.rollback()
        raise HTTPException(400, str(error)) from error
    return next(item for item in oidc_provider_payload(provider, db)["claim_mappings"] if item["id"] == mapping.id)


@app.delete("/api/admin/oidc/providers/{provider_id}/mappings/{mapping_id}", status_code=204)
def api_delete_oidc_mapping(
    provider_id: int, mapping_id: int, request: Request, db: Session = Depends(get_db)
) -> Response:
    actor = require_admin_api(request, db)
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    mapping = db.scalar(select(OIDCClaimMapping).where(
        OIDCClaimMapping.id == mapping_id, OIDCClaimMapping.provider_id == provider_id
    ))
    if mapping is None:
        raise HTTPException(404, "Claim mapping not found")
    audit(db, actor, "oidc_claim_mapping", mapping.id, "oidc.mapping.deleted", {
        "source_claim": mapping.source_claim, "external_value": mapping.external_value,
        "target_role_id": mapping.target_role_id, "target_group_id": mapping.target_group_id,
    }, {})
    db.delete(mapping)
    db.commit()
    return Response(status_code=204)


@app.put("/api/admin/oidc/providers/{provider_id}/mappings/{mapping_id}")
def api_update_oidc_mapping(
    provider_id: int,
    mapping_id: int,
    payload: OIDCClaimMappingWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "settings.manage")
    require_permission(actor, "roles.manage")
    provider = db.get(OIDCProvider, provider_id)
    mapping = db.scalar(select(OIDCClaimMapping).where(
        OIDCClaimMapping.id == mapping_id, OIDCClaimMapping.provider_id == provider_id
    ))
    if provider is None or mapping is None:
        raise HTTPException(404, "Claim mapping not found")
    try:
        save_oidc_claim_mapping(db, provider, actor, payload, mapping)
        db.commit()
    except OIDCError as error:
        db.rollback()
        raise HTTPException(400, str(error)) from error
    return next(item for item in oidc_provider_payload(provider, db)["claim_mappings"] if item["id"] == mapping.id)


@app.post("/api/admin/oidc/providers/{provider_id}/preview")
def api_preview_oidc_claims(
    provider_id: int, payload: OIDCClaimsPreviewWrite, request: Request, db: Session = Depends(get_db)
) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    try:
        return oidc_claim_preview(provider, payload.claims)
    except OIDCError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/admin/access-groups")
def api_list_account_groups(request: Request, db: Session = Depends(get_db)) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "roles.manage")
    return {"groups": [account_group_payload(group) for group in db.scalars(
        select(AccountGroup).order_by(AccountGroup.name)
    )]}


@app.post("/api/admin/access-groups", status_code=201)
def api_create_account_group(
    payload: AccountGroupWrite, request: Request, db: Session = Depends(get_db)
) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "roles.manage")
    group = save_account_group_record(db, actor, payload)
    db.commit()
    return account_group_payload(group)


@app.put("/api/admin/access-groups/{group_id}")
def api_update_account_group(
    group_id: int, payload: AccountGroupWrite, request: Request, db: Session = Depends(get_db)
) -> dict:
    actor = require_admin_api(request, db)
    require_permission(actor, "roles.manage")
    group = db.get(AccountGroup, group_id)
    if group is None:
        raise HTTPException(404, "Access group not found")
    save_account_group_record(db, actor, payload, group)
    protect_last_admin(db)
    db.commit()
    return account_group_payload(group)


@app.delete("/api/admin/access-groups/{group_id}", status_code=204)
def api_delete_account_group(
    group_id: int, request: Request, db: Session = Depends(get_db)
) -> Response:
    actor = require_admin_api(request, db)
    require_permission(actor, "roles.manage")
    group = db.get(AccountGroup, group_id)
    if group is None:
        raise HTTPException(404, "Access group not found")
    if group.users or db.scalar(select(OIDCClaimMapping.id).where(
        OIDCClaimMapping.target_group_id == group.id
    )) is not None:
        raise HTTPException(409, "Remove manual memberships and OIDC mappings before deleting this group")
    before = account_group_payload(group)
    audit(db, actor, "account_group", group.id, "account_group.deleted", before, {})
    db.delete(group)
    db.commit()
    return Response(status_code=204)


@app.put("/api/admin/oidc/settings")
def api_update_oidc_settings(
    payload: OIDCLoginSettingsWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    mode = payload.login_mode.strip().lower()
    if mode not in OIDC_LOGIN_MODES:
        raise HTTPException(400, "Unknown login mode")
    if mode != "local" and not oidc_enabled_providers(db):
        raise HTTPException(409, "Enable a successfully tested OIDC provider first")
    set_app_setting(db, "oidc_login_mode", mode)
    audit(db, user, "settings", "oidc_login_mode", "oidc.login_mode", {}, {"mode": mode})
    db.commit()
    return {"login_mode": mode, "local_admin_recovery": True}


@app.post("/api/admin/oidc/providers/{provider_id}/test")
def api_test_oidc_provider(provider_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    require_permission(user, "settings.manage")
    provider = db.get(OIDCProvider, provider_id)
    if provider is None:
        raise HTTPException(404, "OIDC provider not found")
    try:
        authorization_url = begin_oidc_authorization(
            db, provider, intent="test", user_id=user.id, return_to="/admin/settings"
        )
    except OIDCError as oidc_error:
        raise HTTPException(400, str(oidc_error)) from oidc_error
    return {"authorization_url": authorization_url, "callback_url": oidc_callback_url(db)}


def apply_definition_payload(
    db: Session,
    definition: DictionaryDefinition,
    payload: DictionaryDefinitionWrite | DictionaryDefinitionPatch,
) -> None:
    if payload.definition is not None:
        definition.definition = payload.definition.strip()
    if payload.part_of_speech is not None:
        definition.part_of_speech = payload.part_of_speech.strip()
    if payload.example is not None:
        definition.example = payload.example.strip()
    if payload.position is not None:
        definition.position = payload.position
    if payload.properties is not None:
        definition.properties = payload.properties
    if isinstance(payload, DictionaryDefinitionPatch) and payload.archived is not None:
        definition.archived_at = datetime.now(timezone.utc) if payload.archived else None
    if payload.tag_ids is not None or payload.clues is not None or payload.part_of_speech is not None:
        tag_ids = payload.tag_ids if payload.tag_ids is not None else [tag.id for tag in definition.tags if tag.tag_type != "Clue"]
        clues = payload.clues if payload.clues is not None else stored_definition_clues(definition)
        part_of_speech = payload.part_of_speech if payload.part_of_speech is not None else definition.part_of_speech
        definition.properties = properties_with_clues(definition.properties, clues)
        definition.tags = definition_tags_from_form(db, tag_ids, part_of_speech, "\n".join(clues))


def apply_word_bank_payload(db: Session, bank: WordBank, payload: WordBankWrite | WordBankPatch) -> None:
    existing_payload = bank.payload if isinstance(bank.payload, dict) else {}
    if payload.name is not None:
        bank.name = payload.name.strip()
    if payload.slug is not None:
        bank.slug = unique_slug(db, WordBank, payload.slug or bank.name, bank.id)
    if payload.description is not None:
        bank.description = payload.description.strip()
    if payload.mode is not None:
        existing_payload["mode"] = payload.mode if payload.mode == "automatic" else "manual"
    if payload.properties is not None:
        existing_payload["properties"] = payload.properties
    if payload.words is not None:
        parsed_words = parse_words("\n".join(payload.words))
        existing_payload["words"] = parsed_words
        if existing_payload.get("mode") != "automatic":
            sync_word_bank_words(db, bank, parsed_words)
    if payload.category_id is not None:
        bank.category_id = payload.category_id or None
    if payload.tag_ids is not None:
        bank.tags = tags_for_ids(db, payload.tag_ids)
    if isinstance(payload, WordBankPatch) and payload.archived is not None:
        bank.archived_at = datetime.now(timezone.utc) if payload.archived else None
    bank.payload = existing_payload


@app.get("/api/dictionary")
def api_list_dictionary(
    request: Request,
    search: str = "",
    include_archived: bool = False,
    include_banned: bool = True,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    query = select(DictionaryWord).order_by(DictionaryWord.word)
    words = db.scalars(query).all()
    if search:
        search_text = search.strip().lower()
        words = [word for word in words if search_text in word.word.lower() or search_text in word.display_text.lower()]
    if not include_archived:
        words = [word for word in words if word.archived_at is None]
    if not include_banned:
        words = [word for word in words if word.banned_at is None]
    total = len(words)
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [serialize_dictionary_word(word) for word in words[offset : offset + limit]],
    }


@app.post("/api/dictionary/import")
def api_import_dictionary(payload: DictionaryImportRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    try:
        sources = fetch_dictionary_source(payload.source_url, payload.source_type, payload.source_api_token)
        imported_words = parse_imported_words(sources)
        result = import_dictionary_words(
            db,
            imported_words,
            source_label=payload.source_label or payload.source_url,
            tag_ids=payload.tag_ids,
            dry_run=payload.dry_run,
            max_items=payload.max_items,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    result["source_count"] = len(sources)
    result["source_url"] = payload.source_url
    result["source_type"] = payload.source_type
    return result


@app.get("/api/dictionary/export")
def api_export_dictionary(
    request: Request,
    include_archived: bool = False,
    include_banned: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    words = db.scalars(select(DictionaryWord).order_by(DictionaryWord.word)).all()
    if not include_archived:
        words = [word for word in words if word.archived_at is None]
    if not include_banned:
        words = [word for word in words if word.banned_at is None]
    return dictionary_export_payload(words)


@app.get("/api/dictionary/import-sources")
def api_list_dictionary_import_sources(request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    sources = db.scalars(select(DictionaryImportSource).order_by(DictionaryImportSource.name)).all()
    return {"items": [dictionary_import_source_summary(source) for source in sources]}


@app.post("/api/dictionary/import-sources")
def api_create_dictionary_import_source(
    payload: DictionaryImportSourceWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    source = DictionaryImportSource(
        name=payload.name.strip(),
        source_url=payload.source_url.strip(),
        source_type=payload.source_type.strip() or "auto",
        source_label=payload.source_label.strip(),
        source_api_token=payload.source_api_token.strip(),
        sync_interval_hours=max(1, min(payload.sync_interval_hours, 24 * 30)),
        max_items=max(1, min(payload.max_items, 5000)),
        enabled=payload.enabled,
    )
    schedule_next_dictionary_import(source, utcnow())
    db.add(source)
    db.commit()
    db.refresh(source)
    if payload.sync_now:
        run_dictionary_import_source(db, source, dry_run=False)
        db.refresh(source)
    return dictionary_import_source_summary(source)


@app.post("/api/dictionary/import-sources/{source_id}/sync")
def api_sync_dictionary_import_source(source_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    source = db.get(DictionaryImportSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Dictionary import source not found")
    result = run_dictionary_import_source(db, source, dry_run=False)
    return {"source": dictionary_import_source_summary(source), "result": result}


@app.delete("/api/dictionary/import-sources/{source_id}")
def api_delete_dictionary_import_source(source_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    source = db.get(DictionaryImportSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Dictionary import source not found")
    db.delete(source)
    db.commit()
    return {"deleted": True, "id": source_id}


@app.post("/api/dictionary")
def api_create_dictionary_word(payload: DictionaryWordWrite, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    word_key = normalize_dictionary_word(payload.word)
    if not word_key:
        raise HTTPException(status_code=400, detail="Word must contain at least one letter or number")
    existing = db.scalar(select(DictionaryWord).where(DictionaryWord.word == word_key))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Dictionary word already exists")
    word = DictionaryWord(
        word=word_key,
        display_text=payload.display_text.strip() or payload.word.strip(),
        clue=payload.clue.strip(),
        part_of_speech=payload.part_of_speech.strip(),
        properties=payload.properties,
    )
    word.tags = tags_for_ids(db, payload.tag_ids)
    db.add(word)
    db.flush()
    for index, definition_payload in enumerate(payload.definitions, start=1):
        definition = DictionaryDefinition(
            word=word,
            definition=definition_payload.definition.strip(),
            part_of_speech=definition_payload.part_of_speech.strip(),
            example=definition_payload.example.strip(),
            source="api",
            position=definition_payload.position or index,
            properties=definition_payload.properties,
        )
        db.add(definition)
        db.flush()
        apply_definition_payload(db, definition, definition_payload)
    db.commit()
    db.refresh(word)
    return serialize_dictionary_word(word)


@app.get("/api/dictionary/{word_id}")
def api_get_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Dictionary word not found")
    return serialize_dictionary_word(word)


@app.patch("/api/dictionary/{word_id}")
def api_update_dictionary_word(
    word_id: int,
    payload: DictionaryWordPatch,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Dictionary word not found")
    if payload.display_text is not None:
        word.display_text = payload.display_text.strip() or word.display_text
    if payload.clue is not None:
        word.clue = payload.clue.strip()
    if payload.part_of_speech is not None:
        word.part_of_speech = payload.part_of_speech.strip()
    if payload.properties is not None:
        word.properties = payload.properties
    if payload.tag_ids is not None:
        word.tags = tags_for_ids(db, payload.tag_ids)
    if payload.archived is not None:
        word.archived_at = datetime.now(timezone.utc) if payload.archived else None
    if payload.banned is not None:
        word.banned_at = datetime.now(timezone.utc) if payload.banned else None
    db.commit()
    db.refresh(word)
    return serialize_dictionary_word(word)


@app.delete("/api/dictionary/{word_id}")
def api_delete_dictionary_word(word_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Dictionary word not found")
    for definition in word.definitions:
        definition.tags = []
    word.tags = []
    db.delete(word)
    db.commit()
    return {"deleted": True, "id": word_id}


@app.post("/api/dictionary/{word_id}/definitions")
def api_create_dictionary_definition(
    word_id: int,
    payload: DictionaryDefinitionWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    word = db.get(DictionaryWord, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Dictionary word not found")
    definition = DictionaryDefinition(
        word=word,
        definition=payload.definition.strip(),
        part_of_speech=payload.part_of_speech.strip(),
        example=payload.example.strip(),
        source="api",
        position=payload.position,
        properties=payload.properties,
    )
    db.add(definition)
    db.flush()
    apply_definition_payload(db, definition, payload)
    db.commit()
    db.refresh(definition)
    return serialize_definition(definition)


@app.patch("/api/dictionary/{word_id}/definitions/{definition_id}")
def api_update_dictionary_definition(
    word_id: int,
    definition_id: int,
    payload: DictionaryDefinitionPatch,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    definition = db.get(DictionaryDefinition, definition_id)
    if definition is None or definition.word_id != word_id:
        raise HTTPException(status_code=404, detail="Dictionary definition not found")
    apply_definition_payload(db, definition, payload)
    db.commit()
    db.refresh(definition)
    return serialize_definition(definition)


@app.delete("/api/dictionary/{word_id}/definitions/{definition_id}")
def api_delete_dictionary_definition(
    word_id: int,
    definition_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    definition = db.get(DictionaryDefinition, definition_id)
    if definition is None or definition.word_id != word_id:
        raise HTTPException(status_code=404, detail="Dictionary definition not found")
    definition.tags = []
    db.delete(definition)
    db.commit()
    return {"deleted": True, "id": definition_id}


@app.get("/api/tags")
def api_list_tags(
    request: Request,
    search: str = "",
    tag_type: str = "",
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    tags = db.scalars(select(PuzzleTag).order_by(PuzzleTag.tag_type, PuzzleTag.name)).all()
    if tag_type.strip():
        normalized_type = normalize_tag_type(tag_type)
        tags = [tag for tag in tags if tag.tag_type == normalized_type]
    if search.strip():
        search_text = search.strip().lower()
        tags = [
            tag for tag in tags
            if search_text in tag.name.lower() or search_text in tag.slug.lower() or search_text in tag.label.lower()
        ]
    total = len(tags)
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [serialize_tag(tag) for tag in tags[offset : offset + limit]],
    }


@app.post("/api/tags")
def api_create_tag(payload: PuzzleTagWrite, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    normalized_type = normalize_tag_type(payload.tag_type)
    tag = PuzzleTag(
        name=payload.name.strip(),
        tag_type=normalized_type,
        slug=unique_slug(db, PuzzleTag, payload.slug or typed_tag_slug(normalized_type, payload.name)),
    )
    db.add(tag)
    db.commit()
    db.refresh(tag)
    return serialize_tag(tag)


@app.get("/api/tags/{tag_id}")
def api_get_tag(tag_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    tag = db.get(PuzzleTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    return serialize_tag(tag)


@app.patch("/api/tags/{tag_id}")
def api_update_tag(tag_id: int, payload: PuzzleTagPatch, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    tag = db.get(PuzzleTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    new_name = payload.name.strip() if payload.name is not None else tag.name
    new_type = normalize_tag_type(payload.tag_type) if payload.tag_type is not None else tag.tag_type
    tag.name = new_name
    tag.tag_type = new_type
    if payload.slug is not None or payload.name is not None or payload.tag_type is not None:
        tag.slug = unique_slug(db, PuzzleTag, payload.slug or typed_tag_slug(new_type, new_name), tag.id)
    db.commit()
    db.refresh(tag)
    return serialize_tag(tag)


@app.delete("/api/tags/{tag_id}")
def api_delete_tag(tag_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    tag = db.get(PuzzleTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    tag.puzzles = []
    tag.word_banks = []
    tag.dictionary_words = []
    tag.dictionary_definitions = []
    db.delete(tag)
    db.commit()
    return {"deleted": True, "id": tag_id}


@app.get("/api/word-banks")
def api_list_word_banks(
    request: Request,
    search: str = "",
    include_archived: bool = False,
    include_words: bool = False,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    query = select(WordBank).order_by(WordBank.name)
    if not include_archived:
        query = query.where(WordBank.archived_at.is_(None))
    banks = db.scalars(query).all()
    if search.strip():
        search_text = search.strip().lower()
        banks = [
            bank for bank in banks
            if search_text in bank.name.lower() or search_text in bank.slug.lower() or search_text in bank.description.lower()
        ]
    total = len(banks)
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [serialize_word_bank(bank, include_words=include_words) for bank in banks[offset : offset + limit]],
    }


@app.get("/api/word-banks/{bank_id}/entry-options")
def api_word_bank_entry_options(
    bank_id: int,
    request: Request,
    q: str = "",
    limit: int = 40,
    db: Session = Depends(get_db),
) -> dict:
    user = require_api_user(request, db)
    require_permission(user, "content.manage")
    bank = db.get(WordBank, bank_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    if word_bank_mode(bank) != "manual" or bank.archived_at is not None:
        raise HTTPException(status_code=409, detail="Choose an active manual word bank")
    query_text = q.strip()[:80]
    if len(query_text) < 2:
        return {"items": [], "query": query_text, "has_more": False}
    escaped = query_text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    existing_word_ids = select(WordBankWord.word_id).where(WordBankWord.word_bank_id == bank.id)
    matches = (
        select(DictionaryWord.id)
        .outerjoin(DictionaryDefinition, DictionaryDefinition.word_id == DictionaryWord.id)
        .where(
            DictionaryWord.archived_at.is_(None),
            DictionaryWord.banned_at.is_(None),
            DictionaryWord.id.not_in(existing_word_ids),
            or_(
                DictionaryWord.word.ilike(pattern, escape="\\"),
                DictionaryWord.display_text.ilike(pattern, escape="\\"),
                DictionaryWord.clue.ilike(pattern, escape="\\"),
                DictionaryDefinition.definition.ilike(pattern, escape="\\"),
            ),
        )
        .distinct()
        .order_by(DictionaryWord.id)
        .limit(max(1, min(limit, 60)) + 1)
    )
    word_ids = list(db.scalars(matches))
    has_more = len(word_ids) > max(1, min(limit, 60))
    word_ids = word_ids[:max(1, min(limit, 60))]
    if not word_ids:
        return {"items": [], "query": query_text, "has_more": False}
    words = db.scalars(
        select(DictionaryWord)
        .where(DictionaryWord.id.in_(word_ids))
        .options(selectinload(DictionaryWord.definitions).selectinload(DictionaryDefinition.tags))
        .order_by(func.lower(DictionaryWord.display_text), DictionaryWord.id)
    ).all()
    items = []
    for word in words:
        display = word.display_text or word.word
        items.append({
            "value": f"{word.id}:0", "word": display, "definition": "Any active definition",
            "label": f"{display} / any definition",
        })
        for definition in word.definitions:
            if definition.archived_at is not None:
                continue
            clue = definition_clue(definition).strip()
            description = clue[:240] or "Definition without display text"
            prefix = f"{definition.part_of_speech}: " if definition.part_of_speech else ""
            items.append({
                "value": f"{word.id}:{definition.id}", "word": display,
                "definition": prefix + description,
                "label": f"{display} / {prefix}{description}",
            })
    return {"items": items, "query": query_text, "has_more": has_more}


@app.post("/api/word-banks")
def api_create_word_bank(payload: WordBankWrite, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    mode = payload.mode if payload.mode == "automatic" else "manual"
    bank = WordBank(
        name=payload.name.strip(),
        slug=unique_slug(db, WordBank, payload.slug or payload.name),
        description=payload.description.strip(),
        category_id=payload.category_id or None,
        payload={"mode": mode, "words": [], "properties": payload.properties},
    )
    bank.tags = tags_for_ids(db, payload.tag_ids)
    db.add(bank)
    db.flush()
    if payload.words:
        apply_word_bank_payload(db, bank, payload)
    db.commit()
    db.refresh(bank)
    return serialize_word_bank(bank, include_words=True)


@app.get("/api/word-banks/{bank_id}")
def api_get_word_bank(
    bank_id: int,
    request: Request,
    include_words: bool = True,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    bank = db.get(WordBank, bank_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    return serialize_word_bank(bank, include_words=include_words)


@app.patch("/api/word-banks/{bank_id}")
def api_update_word_bank(
    bank_id: int,
    payload: WordBankPatch,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    bank = db.get(WordBank, bank_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    apply_word_bank_payload(db, bank, payload)
    db.commit()
    db.refresh(bank)
    return serialize_word_bank(bank, include_words=True)


@app.delete("/api/word-banks/{bank_id}")
def api_delete_word_bank(bank_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    bank = db.get(WordBank, bank_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    for puzzle in bank.puzzles:
        puzzle.word_bank_id = None
    bank.tags = []
    db.delete(bank)
    db.commit()
    return {"deleted": True, "id": bank_id}


@app.post("/api/word-banks/{bank_id}/words")
def api_add_word_bank_word(
    bank_id: int,
    payload: WordBankEntryWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    bank = db.get(WordBank, bank_id)
    word = db.get(DictionaryWord, payload.word_id)
    definition = db.get(DictionaryDefinition, payload.definition_id) if payload.definition_id else None
    if bank is None:
        raise HTTPException(status_code=404, detail="Word bank not found")
    if word is None:
        raise HTTPException(status_code=404, detail="Dictionary word not found")
    if definition is not None and definition.word_id != word.id:
        raise HTTPException(status_code=400, detail="Definition does not belong to the supplied word")
    existing = db.scalar(
        select(WordBankWord).where(WordBankWord.word_bank_id == bank_id, WordBankWord.word_id == word.id)
    )
    if existing is None:
        next_position = payload.position if payload.position is not None else len(bank.word_links) + 1
        existing = WordBankWord(word_bank=bank, word=word, definition=definition, position=next_position)
        db.add(existing)
    else:
        existing.definition = definition
        if payload.position is not None:
            existing.position = payload.position
    bank_payload = bank.payload if isinstance(bank.payload, dict) else {}
    bank_payload["mode"] = "manual"
    bank.payload = bank_payload
    db.commit()
    db.refresh(existing)
    return serialize_word_bank_link(existing)


@app.delete("/api/word-banks/{bank_id}/words/{link_id}")
def api_delete_word_bank_word(
    bank_id: int,
    link_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    link = db.get(WordBankWord, link_id)
    if link is None or link.word_bank_id != bank_id:
        raise HTTPException(status_code=404, detail="Word bank entry not found")
    db.delete(link)
    db.commit()
    return {"deleted": True, "id": link_id}


def create_puzzle_record(
    payload: PuzzleGenerateRequest,
    db: Session,
    creator: User | None = None,
) -> Puzzle:
    puzzle_type = get_puzzle_type(payload.puzzle_type)
    if puzzle_type is None:
        raise HTTPException(status_code=400, detail="Unsupported puzzle type")
    if not is_puzzle_type_enabled(db, payload.puzzle_type):
        raise HTTPException(status_code=400, detail="This puzzle type is disabled")
    if not puzzle_type.supports_generator:
        raise HTTPException(status_code=400, detail="This puzzle type supports manual creation only")
    generation_options = validate_generation_options(puzzle_type, payload.generation_options)

    needs_word_bank = "word_bank" in puzzle_type.source_requirements
    selected_banks = []
    if needs_word_bank:
        selected_banks = word_banks_for_slugs(db, payload.word_bank_slugs)
        if not selected_banks and payload.theme:
            selected_banks = word_banks_for_slugs(db, [payload.theme])
    word_bank = selected_banks[0] if len(selected_banks) == 1 else None
    if needs_word_bank and not selected_banks:
        raise WebFormError("This puzzle type requires a word bank source", field="word_bank_slugs", status_code=400)
    generation_theme = word_bank_source_theme(selected_banks, payload.theme) if selected_banks else payload.theme
    excluded_tag_ids = set(payload.excluded_tag_ids)
    excluded_tags = tags_for_ids(db, payload.excluded_tag_ids)
    source_entries = combined_word_bank_entries(db, selected_banks, excluded_tag_ids) if selected_banks else []
    source_data = puzzle_type.source_builder(source_entries, payload.difficulty, excluded_tag_ids) if selected_banks else None
    if selected_banks and source_data is None:
        raise WebFormError("No usable words remain after archive, ban, and tag exclusions", status_code=400)
    if payload.puzzle_type == "word_search":
        source_data = {
            "words": source_data,
            "blocked_words": blocked_words_for_generation(db, excluded_tag_ids),
        }
    generation_seed = normalize_seed(payload.seed)
    try:
        generated = puzzle_type.generator(generation_theme, payload.difficulty, source_data, generation_seed, generation_options)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    generated.metadata["excluded_tag_ids"] = sorted(excluded_tag_ids)
    generated.metadata["excluded_tag_slugs"] = [tag.slug for tag in excluded_tags]
    generated.metadata["seed"] = generation_seed
    if selected_banks:
        generated.metadata["word_bank_slugs"] = [bank.slug for bank in selected_banks]
        generated.metadata["word_bank_names"] = [bank.name for bank in selected_banks]
    draft = bool(creator and not can_owned(creator,'puzzles','publish',creator.id))
    schedule_at = require_future_publish_at(payload.publish_at) if payload.publish_at else None
    if schedule_at is not None and creator is not None:
        require_owned(creator, 'puzzles', 'publish', creator.id)
        require_owned(creator, 'puzzles', 'schedule', creator.id)
    generated.metadata['draft'] = draft
    generated.metadata['visibility'] = payload.visibility
    generated.metadata['offline_disabled'] = not payload.offline_allowed
    puzzle = Puzzle(
        id=uuid.uuid4().hex[:12],
        puzzle_type=payload.puzzle_type,
        title=generated.title,
        theme=generation_theme,
        difficulty=payload.difficulty,
        word_bank_id=word_bank.id if word_bank is not None else None,
        prompt=generated.prompt,
        completion_message=normalize_completion_message(payload.completion_message),
        print_payload=generated.print_payload,
        play_payload=generated.play_payload,
        solution_payload=generated.solution_payload,
        puzzle_metadata=generated.metadata,
        publish_at=None if draft else schedule_at,
        auto_archive_at=None if draft else default_auto_archive_at(schedule_at),
        archived_at=utcnow() if draft else None,
        created_by_id=creator.id if creator is not None else None,
    )
    try:
        update_puzzle_access_password(puzzle, payload.access_password)
    except ValueError as error:
        raise WebFormError(str(error), field="access_password") from error
    db.add(puzzle)
    db.flush()
    if creator is not None and not draft:
        audit(db, creator, "puzzle", puzzle.id, "puzzle.scheduled" if schedule_at else "puzzle.published", {}, {
            "state": "scheduled" if schedule_at else "published",
            "publish_at": schedule_at.isoformat() if schedule_at else None,
        })
    for index, hint_text in enumerate(generated.hints, start=1):
        db.add(PuzzleHint(puzzle_id=puzzle.id, order=index, text=hint_text))
    return puzzle


@app.post("/api/puzzles/generate", response_model=PuzzleSummary)
def create_puzzle(payload: PuzzleGenerateRequest, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    user = require_admin_api(request, db)
    puzzle = create_puzzle_record(payload, db, creator=user)
    if puzzle_is_published(puzzle):
        puzzle_notifications.queue_puzzle_publication(db, puzzle)
    db.commit()
    return serialize_puzzle(puzzle, db)


@app.get("/api/puzzle-types")
def list_puzzle_type_contracts(
    request: Request,
    include_disabled: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    require_admin_api(request, db)
    return {"puzzle_types": list(puzzle_type_generation_schemas(db, include_disabled=include_disabled).values())}


@app.get("/api/plugin-packages")
def list_plugin_packages(request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    return plugin_management_context(db)


@app.get("/api/plugin-packages/catalog")
def get_plugin_catalog(request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    return official_plugin_catalog()


@app.get("/api/plugin-packages/github-access")
def get_plugin_github_access(request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    return plugin_github_access(db)


@app.put("/api/plugin-packages/github-access")
def put_plugin_github_access(
    payload: PluginGitHubAccessWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    try:
        save_plugin_github_token(db, user, payload.token)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return plugin_github_access(db)


@app.post("/api/plugin-packages/github-access/test")
def api_test_plugin_github_access(request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    try:
        result = check_plugin_github_token(db, user)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"accessible": True, **result, "source": plugin_github_access(db)["source"]}


@app.delete("/api/plugin-packages/github-access")
def delete_plugin_github_access(request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    remove_plugin_github_token(db, user)
    return plugin_github_access(db)


@app.post("/api/plugin-packages/install")
def install_plugin_package(
    payload: PluginInstallRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    try:
        manifest = install_plugin_for_user(db, user, payload.url, payload.sha256)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "slug": manifest["slug"],
        "name": manifest.get("name", manifest["slug"]),
        "version": manifest.get("version", ""),
        "restart_required": True,
    }


@app.post("/api/plugin-packages/install-official")
def install_official_plugin_packages(
    payload: OfficialPluginInstallRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    catalog = official_plugin_catalog()["plugins"]
    requested = set(payload.slugs)
    known = {plugin["slug"] for plugin in catalog}
    if requested - known:
        raise HTTPException(status_code=422, detail=f"Unknown official plugins: {sorted(requested - known)}")
    selected = catalog if not requested else [plugin for plugin in catalog if plugin["slug"] in requested]
    installed = []
    try:
        for plugin in selected:
            manifest = install_plugin_for_user(db, user, plugin["url"], plugin["sha256"])
            installed.append({"slug": manifest["slug"], "version": manifest.get("version", "")})
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc), "installed": installed}) from exc
    return {"installed": installed, "restart_required": True}


@app.post("/api/plugin-packages/install-upload")
async def upload_plugin_package(
    request: Request,
    package: UploadFile = File(...),
    sha256: str = Form(...),
    trust_package: bool = Form(False),
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    if not trust_package:
        raise HTTPException(status_code=422, detail="Confirm that you trust the package source.")
    try:
        manifest = await install_uploaded_plugin_for_user(db, user, package, sha256)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "slug": manifest["slug"],
        "name": manifest.get("name", manifest["slug"]),
        "version": manifest.get("version", ""),
        "restart_required": True,
    }


@app.get("/api/plugin-packages/{slug}/settings")
def get_plugin_package_settings(slug: str, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    try:
        package = installed_plugin_package(slug)
        view = plugin_settings_view(db, package)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"slug": slug, "schema": list(package.settings), **view}


@app.put("/api/plugin-packages/{slug}/settings")
def put_plugin_package_settings(
    slug: str,
    payload: PluginSettingsWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    try:
        view = save_plugin_configuration_for_user(db, user, slug, payload.values)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"slug": slug, **view}


@app.delete("/api/plugin-packages/{slug}")
def uninstall_plugin_api(slug: str, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    try:
        manifest = uninstall_plugin_for_user(db, user, slug)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "slug": slug,
        "version": manifest.get("version", ""),
        "settings_preserved": True,
        "data_preserved": True,
        "rollback_available": True,
        "restart_required": True,
    }


@app.patch("/api/plugin-packages/{slug}")
def update_plugin_package_status(
    slug: str,
    payload: PluginEnabledRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    status = package_status()
    known_puzzles = {plugin.slug for plugin in list_puzzle_types()}
    known_puzzles |= {
        plugin["slug"] for plugin in status["installed"]
        if plugin.get("package_type", "puzzle") == "puzzle"
    }
    known_puzzles |= {
        plugin["slug"] for plugin in status["official_catalog"]["plugins"]
        if plugin.get("package_type", "puzzle") == "puzzle"
    }
    if slug not in known_puzzles:
        raise HTTPException(status_code=404, detail="Plugin not found")
    disabled = disabled_puzzle_type_slugs(db)
    before = slug not in disabled
    if payload.enabled:
        disabled.discard(slug)
    else:
        disabled.add(slug)
    set_disabled_puzzle_type_slugs(db, sorted(disabled))
    audit(db, user, "plugin", slug, "plugin.enabled" if payload.enabled else "plugin.disabled", {"enabled": before}, {"enabled": payload.enabled})
    db.commit()
    return {"slug": slug, "enabled": payload.enabled}


@app.post("/api/plugin-packages/{slug}/rollback")
def restore_plugin_package_rollback(slug: str, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    try:
        manifest = restore_plugin_for_user(db, user, slug)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "slug": slug,
        "version": manifest.get("version", ""),
        "restart_required": True,
    }


@app.get("/api/puzzles")
def list_puzzles(request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_api_user(request, db)
    library_data = filtered_library(db, request, user, include_archived_for_admin=user.can('library.archived_view'))
    return {
        "items": [
            serialize_library_item(
                puzzle,
                user,
                library_data["previews_by_puzzle"].get(puzzle.id, fallback_preview(puzzle.puzzle_type, puzzle.puzzle_type)),
                library_data["progress_by_puzzle"].get(puzzle.id),
                db,
            )
            for puzzle in library_data["puzzles"]
        ],
        "count": library_data["result_count"],
        "returned": len(library_data["puzzles"]),
        "has_more": library_data["has_more"],
        "next_limit": library_data["next_limit"] if library_data["has_more"] else None,
        "filters": library_data["filters"],
    }


@app.get("/api/puzzles/latest", response_model=PuzzleSummary)
def get_latest_puzzle(request: Request, printable: bool = False, db: Session = Depends(get_db)) -> PuzzleSummary:
    user = require_api_user(request, db)
    puzzles = db.scalars(select(Puzzle).where(Puzzle.archived_at.is_(None)).order_by(desc(Puzzle.created_at))).all()
    for puzzle in puzzles:
        if not can_discover(user,puzzle): continue
        if not puzzle_access_granted(request, puzzle): continue
        try:
            require_series_access(db, puzzle, user)
        except HTTPException as error:
            if error.status_code == 423:
                continue
            raise
        puzzle_type = get_puzzle_type(puzzle.puzzle_type)
        if printable and (puzzle_type is None or not puzzle_type.supports_print or puzzle_type.digital_only):
            continue
        return serialize_puzzle(puzzle, db)
    raise HTTPException(status_code=404, detail="No printable puzzle found" if printable else "No puzzle found")


def printable_puzzle_for_automation(
    puzzle: Puzzle,
    user: User,
    request: Request,
    db: Session,
) -> dict:
    if not can_view(user, puzzle):
        raise HTTPException(status_code=404, detail="Puzzle not found")
    if not puzzle_access_granted(request, puzzle):
        raise HTTPException(status_code=423, detail="Puzzle password required")
    require_series_access(db, puzzle, user)
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None or not puzzle_type.supports_print or puzzle_type.digital_only:
        raise HTTPException(status_code=422, detail=f"{puzzle.title} does not support printing")
    render_url = authorized_render_url(puzzle, user, request, db)
    layout = print_layout_context(puzzle, puzzle_type, db)
    layout["render_url"] = render_url
    return {
        "id": puzzle.id,
        "title": puzzle.title,
        "puzzle_type": puzzle.puzzle_type,
        "print_payload": puzzle.print_payload or {},
        "layout": layout,
        "url": puzzle_url(puzzle.id, db),
        "print_url": puzzle_print_url(puzzle.id, db),
        "render_url": render_url,
        "pdf_url": f"{app_base_url(db)}/api/puzzles/{puzzle.id}/print.pdf",
        "png_url": f"{app_base_url(db)}/api/puzzles/{puzzle.id}/print.png",
    }


@app.post("/api/print/manifest")
def create_print_manifest(
    payload: PrintManifestRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    user = require_api_user(request, db)
    if not (payload.puzzle_ids or payload.issue_ids or payload.latest_puzzle or payload.latest_issue):
        raise HTTPException(status_code=422, detail="Select puzzle IDs, issue IDs, or a latest item")

    puzzles: list[Puzzle] = []
    seen_puzzles: set[str] = set()

    def add_puzzle(puzzle: Puzzle) -> None:
        if puzzle.id not in seen_puzzles:
            seen_puzzles.add(puzzle.id)
            puzzles.append(puzzle)

    for puzzle_id in payload.puzzle_ids:
        puzzle = db.get(Puzzle, puzzle_id)
        if puzzle is None:
            raise HTTPException(status_code=404, detail=f"Puzzle {puzzle_id} not found")
        add_puzzle(puzzle)
    if payload.latest_puzzle:
        candidates = db.scalars(
            select(Puzzle).where(Puzzle.archived_at.is_(None)).order_by(desc(Puzzle.created_at))
        ).all()
        latest = None
        for puzzle in candidates:
            plugin = get_puzzle_type(puzzle.puzzle_type)
            if (
                not can_discover(user, puzzle)
                or not puzzle_access_granted(request, puzzle)
                or plugin is None
                or not plugin.supports_print
                or plugin.digital_only
            ):
                continue
            try:
                require_series_access(db, puzzle, user)
            except HTTPException as error:
                if error.status_code == 423:
                    continue
                raise
            latest = puzzle
            break
        if latest is None:
            raise HTTPException(status_code=404, detail="No printable puzzle found")
        add_puzzle(latest)

    from app.publishing import find_issue, issue_metadata, latest_published_issue, require_issue_access
    issues: list[PublishedIssue] = []
    seen_issues: set[str] = set()

    def add_issue(issue: PublishedIssue) -> None:
        require_issue_access(issue, user)
        if issue.published_at is None:
            raise HTTPException(status_code=422, detail=f"Issue {issue.id} must be published before printing")
        if issue.id not in seen_issues:
            seen_issues.add(issue.id)
            issues.append(issue)

    for issue_id in payload.issue_ids:
        add_issue(find_issue(db, issue_id))
    if payload.latest_issue:
        add_issue(latest_published_issue(db))

    return {
        "schema": "puzzary.print-manifest.v1",
        "generated_at": utcnow().isoformat(),
        "puzzles": [printable_puzzle_for_automation(puzzle, user, request, db) for puzzle in puzzles],
        "issues": [issue_metadata(issue, db) for issue in issues],
    }


@app.get("/api/puzzles/export")
def api_export_puzzles(
    request: Request,
    ids: str = "",
    include_archived: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    user = require_admin_api(request, db)
    puzzles = db.scalars(select(Puzzle).order_by(desc(Puzzle.created_at))).all()
    puzzles = [p for p in puzzles if can_view(user,p)]
    puzzles = [
        p for p in puzzles
        if not p.access_password_hash
        or puzzle_access_granted(request, p)
        or can_owned(user, 'puzzles', 'metadata', p.created_by_id)
    ]
    if ids.strip():
        selected = {item.strip() for item in ids.split(",") if item.strip()}
        puzzles = [puzzle for puzzle in puzzles if puzzle.id in selected]
    if not include_archived:
        puzzles = [puzzle for puzzle in puzzles if puzzle.archived_at is None]
    return portable_puzzle_bundle(puzzles, db)


@app.post("/api/puzzles/import")
def api_import_puzzles(payload: PuzzleImportRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_admin_api(request, db)
    try:
        items = parse_puzzle_import_items(
            source_text=payload.source_text,
            source_url=payload.source_url,
            api_token=payload.source_api_token,
        )
        return import_portable_puzzles(
            db,
            items,
            creator=user,
            dry_run=payload.dry_run,
            duplicate_policy=payload.duplicate_policy,
            import_ids=payload.import_ids,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/api/puzzles/manual", response_model=PuzzleSummary)
def api_create_manual_puzzle(payload: PuzzleManualWrite, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    user = require_admin_api(request, db)
    try:
        puzzle = write_manual_puzzle(db, payload, user)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return serialize_puzzle(puzzle, db)


@app.patch("/api/puzzles/{puzzle_id}/manual", response_model=PuzzleSummary)
def api_update_manual_puzzle(
    puzzle_id: str,
    payload: PuzzleManualWrite,
    request: Request,
    db: Session = Depends(get_db),
) -> PuzzleSummary:
    user = require_admin_api(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    try:
        puzzle = write_manual_puzzle(db, payload, user, puzzle)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return serialize_puzzle(puzzle, db)


@app.post("/api/puzzles/{puzzle_id}/publish", response_model=PuzzleSummary)
def api_publish_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    """Publish a puzzle immediately through an administrative API client."""
    user = require_admin_api(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    require_owned(user, "puzzles", "publish", puzzle.created_by_id)
    error = manual_puzzle_publish_error(db, puzzle)
    if error:
        raise HTTPException(status_code=422, detail=error)
    publish_puzzle_now(db, user, puzzle)
    db.commit()
    db.refresh(puzzle)
    return serialize_puzzle(puzzle, db)


@app.post("/api/puzzles/{puzzle_id}/archive", response_model=PuzzleSummary)
def api_archive_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    """Archive a puzzle through an administrative API client."""
    user = require_admin_api(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    require_owned(user, "puzzles", "archive", puzzle.created_by_id)
    before = {"state": puzzle_publication_state(puzzle)}
    puzzle.archived_at = utcnow()
    audit(db, user, "puzzle", puzzle.id, "puzzle.archived", before, {"state": "archived"})
    db.commit()
    db.refresh(puzzle)
    return serialize_puzzle(puzzle, db)


@app.post("/api/puzzles/{puzzle_id}/unarchive", response_model=PuzzleSummary)
def api_unarchive_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    """Restore an archived puzzle through an administrative API client."""
    user = require_admin_api(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    require_owned(user, "puzzles", "archive", puzzle.created_by_id)
    before = {"state": puzzle_publication_state(puzzle)}
    puzzle.archived_at = None
    if puzzle.auto_archive_at is not None and normalize_publish_at(puzzle.auto_archive_at) <= utcnow():
        puzzle.auto_archive_at = None
    after = {"state": puzzle_publication_state(puzzle)}
    audit(db, user, "puzzle", puzzle.id, "puzzle.restored", before, after)
    db.commit()
    db.refresh(puzzle)
    return serialize_puzzle(puzzle, db)


@app.get("/api/puzzles/{puzzle_id}/export")
def api_export_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin_api(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    return portable_puzzle_item(puzzle, db)


@app.get("/api/puzzles/{puzzle_id}", response_model=PuzzleSummary)
def get_puzzle(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleSummary:
    require_api_user(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    return serialize_puzzle(puzzle, db)


@app.get("/api/puzzles/{puzzle_id}/print-preview", response_model=PuzzlePrintPreview)
def get_puzzle_print_preview(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzlePrintPreview:
    user = require_api_user(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    printable = bool(puzzle_type is not None and puzzle_type.supports_print and not puzzle_type.digital_only)
    if not printable or puzzle_type is None:
        raise HTTPException(status_code=404, detail="This puzzle does not support printing")
    render_url = authorized_render_url(puzzle,user,request,db)
    layout = print_layout_context(puzzle,puzzle_type,db)
    layout['render_url'] = render_url
    return PuzzlePrintPreview(
        id=puzzle.id,
        puzzle_type=puzzle.puzzle_type,
        title=puzzle.title,
        printable=printable,
        layout=layout,
        url=puzzle_url(puzzle.id, db),
        print_url=puzzle_print_url(puzzle.id, db),
        render_url=render_url,
        pdf_url=f"{app_base_url(db)}/api/puzzles/{puzzle.id}/print.pdf",
        png_url=f"{app_base_url(db)}/api/puzzles/{puzzle.id}/print.png",
    )


@app.get("/api/puzzles/{puzzle_id}/progress", response_model=PuzzleProgressResponse)
def get_progress(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleProgressResponse:
    user = require_api_user(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    progress = progress_record_for_user(db, puzzle, user)
    return progress_response(puzzle, user, progress)


@app.get("/api/puzzles/{puzzle_id}/offline-package")
def get_offline_package(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> dict:
    user = require_api_user(request, db)
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(404, "Puzzle not found")
    eligible, reason = offline_puzzle_eligibility(puzzle, user)
    if not eligible:
        raise HTTPException(409, reason)
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None or not template_exists(f"puzzle_types/{puzzle.puzzle_type}.html"):
        raise HTTPException(409, "This puzzle does not have an offline-compatible play view.")
    progress = progress_record_for_user(db, puzzle, user)
    play_script = puzzle_type.play_script or ""
    if play_script and not play_script.startswith("/"):
        play_script = f"/static/{play_script}"
    assets = [
        "/static/styles.css?v=65",
        "/static/navigation.js?v=1",
        "/static/pwa.js?v=3",
        "/static/puzzle-actions.js?v=5",
        "/static/puzzle-revision.js?v=1",
        "/static/puzzle-focus.js?v=1",
        "/static/offline-puzzles.js?v=3",
        "/static/offline-downloads.js?v=1",
        "/static/offline-rule-editor.js?v=1",
        "/static/brand/puzzary-mark.svg?v=1",
    ]
    if play_script:
        assets.append(play_script)
    if user.can("puzzles.print") and any(item.offline for item in puzzle_type.image_exports):
        assets.append("/static/puzzle-export.js?v=1")
    response = progress_response(puzzle, user, progress)
    return {
        "puzzle_id": puzzle.id,
        "title": puzzle.title,
        "puzzle_type": puzzle.puzzle_type,
        "canonical_url": f"/puzzles/{puzzle.id}",
        "download_url": f"/offline/puzzles/{puzzle.id}",
        "user_scope": str(user.id),
        "assets": assets,
        "puzzle_version": offline_puzzle_version(puzzle),
        "progress": response.model_dump(),
        "offline_progress_fields": list(puzzle_type.offline_progress_fields),
        "completion_requires_sync": True,
        "offline_validation": puzzle_type.offline_validation,
        "offline_hash_mode": puzzle_type.offline_hash_mode,
    }


@app.post("/api/puzzles/{puzzle_id}/offline-sync")
def sync_offline_progress(
    puzzle_id: str,
    payload: OfflineProgressSync,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    user = require_api_user(request, db)
    if request.headers.get("X-Puzzary-Offline-Scope", str(user.id)) != str(user.id):
        raise HTTPException(403, "The signed-in account changed.")
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    eligible, reason = offline_puzzle_eligibility(puzzle, user)
    if not eligible:
        raise HTTPException(410, reason)
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None:
        raise HTTPException(410, "Puzzle module unavailable.")
    current_version = offline_puzzle_version(puzzle)
    if payload.puzzle_version != current_version:
        raise HTTPException(409, detail={
            "conflict": "puzzle_updated",
            "message": "The puzzle changed while this copy was offline. Use the server copy or download it again.",
            "puzzle_version": current_version,
        })
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    progress = progress_record_for_user(db, puzzle, user)
    current_revision = progress_revision(progress)
    if not payload.force and payload.base_revision != current_revision:
        server = progress_response(puzzle, user, progress)
        raise HTTPException(409, detail={
            "conflict": "server_changed",
            "message": "Progress changed on another device while this copy was offline.",
            "server_progress": server.model_dump(),
        })
    progress = progress_record_for_user(db, puzzle, user, create=True)
    permitted = {
        field: getattr(payload.progress, field)
        for field in puzzle_type.offline_progress_fields
    }
    normalized_payload = PuzzleProgressUpdate.model_validate(permitted)
    before = deepcopy(progress.progress_payload or {})
    if puzzle_type.offline_progress_normalizer:
        progress.progress_payload = puzzle_type.offline_progress_normalizer(normalized_payload, puzzle.solution_payload)
    elif puzzle_type.progress_merger:
        progress.progress_payload = puzzle_type.progress_merger(normalized_payload, puzzle.solution_payload, before)
    else:
        progress.progress_payload = puzzle_type.progress_normalizer(normalized_payload, puzzle.solution_payload)
    if record_progress_transition(db, puzzle, user.id, puzzle_type, before, progress.progress_payload) and completion_rewards.award(db, puzzle, user):
        response.headers["X-Puzzary-Rewards-Earned"] = "1"
    db.commit()
    db.refresh(progress)
    return {
        "status": "synced",
        "puzzle_version": current_version,
        "progress": progress_response(puzzle, user, progress).model_dump(),
    }


def record_guest_activity(db, puzzle, user, kind, details):
    db.add(PuzzleGuestActivity(
        session_id=user.guest_session.id,
        revision_number=current_play_revision(db, puzzle),
        kind=kind, details=details,
    ))


def record_guest_progress(db, puzzle, user, module, before, after, *, check=None):
    before_found, before_total = module.progress_counter(before, puzzle.solution_payload)
    found, total = module.progress_counter(after, puzzle.solution_payload)
    complete = total > 0 and found >= total
    if check is not None:
        record_guest_activity(db, puzzle, user, "attempt", {
            "target": check, "is_correct": complete, "found_count": found, "expected_count": total,
        })
    if complete and (before_total <= 0 or before_found < before_total):
        record_guest_activity(db, puzzle, user, "solve", {
            "found_count": found, "expected_count": total, "progress": after,
        })


@app.post("/api/puzzles/{puzzle_id}/progress", response_model=PuzzleProgressResponse)
def save_progress(
    puzzle_id: str,
    payload: PuzzleProgressUpdate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> PuzzleProgressResponse:
    user = require_api_user(request, db)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    set_request_play_revision(db, puzzle, request)
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None:
        raise HTTPException(status_code=400, detail="Unsupported puzzle type")
    if puzzle_type.progress_merger and not getattr(user, "is_guest_link", False):
        db.scalar(select(User).where(User.id == user.id).with_for_update())
    progress = progress_record_for_user(db, puzzle, user, create=True)
    before = deepcopy(progress.progress_payload or {})
    progress.progress_payload = (
        puzzle_type.progress_merger(payload, puzzle.solution_payload, progress.progress_payload or {})
        if puzzle_type.progress_merger else puzzle_type.progress_normalizer(payload, puzzle.solution_payload)
    )
    if getattr(user, "is_guest_link", False):
        record_guest_progress(db, puzzle, user, puzzle_type, before, progress.progress_payload)
    else:
        if record_progress_transition(db, puzzle, user.id, puzzle_type, before, progress.progress_payload) and completion_rewards.award(db, puzzle, user):
            response.headers["X-Puzzary-Rewards-Earned"] = "1"
    db.commit()
    db.refresh(progress)
    return progress_response(puzzle, user, progress)


@app.post("/api/puzzles/{puzzle_id}/actions")
def play_action(
    puzzle_id: str,
    payload: PuzzlePlayAction,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    user = require_api_user(request, db)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    set_request_play_revision(db, puzzle, request)
    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None or puzzle_type.collaboration is None:
        raise HTTPException(status_code=400, detail="This puzzle does not support server-side play actions")
    if not getattr(user, "is_guest_link", False):
        db.scalar(select(User).where(User.id == user.id).with_for_update())
    progress = progress_record_for_user(db, puzzle, user, create=True)
    before = deepcopy(progress.progress_payload or {})
    state = deepcopy(before)
    try:
        if payload.changes:
            state = puzzle_type.collaboration(
                state,
                {"kind": "patch", "changes": payload.changes, "target": "", "_actor": user.id},
                puzzle.solution_payload,
            )
        if payload.kind != "patch":
            state = puzzle_type.collaboration(
                state,
                {"kind": payload.kind, "changes": {}, "target": payload.target, "_actor": user.id},
                puzzle.solution_payload,
            )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    progress.progress_payload = state
    if getattr(user, "is_guest_link", False):
        check = (payload.target or payload.kind) if payload.kind in {"check", "progressive_check", "check_entry"} else None
        record_guest_progress(db, puzzle, user, puzzle_type, before, state, check=check)
    else:
        if payload.kind in {"check", "progressive_check", "check_entry"}:
            found, expected = puzzle_type.progress_counter(state, puzzle.solution_payload)
            record_puzzle_event(db, puzzle.id, user.id, "attempt", {
                "is_correct": bool(expected > 0 and found >= expected),
                "found_count": found,
                "expected_count": expected,
                "target": payload.target,
            })
        elif payload.kind in {"hint", "clue"}:
            record_puzzle_event(
                db, puzzle.id, user.id, "hint",
                {"target": payload.target or payload.kind},
            )
        elif payload.kind in {"reveal", "reveal_entry"}:
            record_puzzle_event(
                db, puzzle.id, user.id, "reveal",
                {"target": payload.target or "solution", "scope": "entry" if payload.kind == "reveal_entry" else "solution"},
                once_per_run=True,
            )
        if record_progress_transition(db, puzzle, user.id, puzzle_type, before, state) and completion_rewards.award(db, puzzle, user):
            response.headers["X-Puzzary-Rewards-Earned"] = "1"
    db.commit()
    return state


@app.post("/api/puzzles/{puzzle_id}/activity")
def record_puzzle_activity(
    puzzle_id: str,
    payload: PuzzleActivityCreate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    user = require_api_user(request, db)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    set_request_play_revision(db, puzzle, request)
    if getattr(user, "is_guest_link", False):
        return {"recorded": False}
    if payload.kind == "hint" and not puzzle.hints:
        raise HTTPException(status_code=400, detail="This puzzle has no general hints")
    event = record_puzzle_event(
        db, puzzle.id, user.id, payload.kind,
        {"target": payload.target or "general"}, once_per_run=True,
    )
    db.commit()
    return {"recorded": event is not None}


@app.post("/api/puzzles/{puzzle_id}/reset", response_model=PuzzleProgressResponse)
def reset_progress(puzzle_id: str, request: Request, db: Session = Depends(get_db)) -> PuzzleProgressResponse:
    user = require_api_user(request, db)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    set_request_play_revision(db, puzzle, request)
    if getattr(user, "is_guest_link", False):
        user.guest_session.revision_number = current_play_revision(db, puzzle)
        user.guest_session.progress_payload = {}
        db.commit()
        return progress_response(puzzle, user, user.guest_session)
    puzzle = reset_user_puzzle(puzzle_id, user.id, db)
    return progress_response(puzzle, user, None)


@app.post("/api/puzzles/{puzzle_id}/attempts", response_model=PuzzleAttemptResponse)
def submit_attempt(
    puzzle_id: str,
    payload: PuzzleAttemptCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> PuzzleAttemptResponse:
    user = require_api_user(request, db)
    puzzle = revisions.locked_puzzle(db, puzzle_id)
    set_request_play_revision(db, puzzle, request)
    if getattr(user, "is_guest_link", False):
        if payload.user_id is not None:
            raise HTTPException(403, "Guest links cannot submit for another player")
        return submit_guest_attempt(db, puzzle, user, payload.answer)
    if payload.user_id is not None and payload.user_id != user.id:
        require_permission(user,'puzzles.progress.any')
    user_id = payload.user_id if payload.user_id is not None else user.id
    return submit_puzzle_attempt(puzzle_id, payload.answer, user_id, db, response)


def submit_guest_attempt(db, puzzle, user, answer):
    module = get_puzzle_type(puzzle.puzzle_type)
    if module is None:
        raise HTTPException(400, "Unsupported puzzle type")
    if len(answer) > 65536:
        raise HTTPException(422, "Guest answer is too long")
    is_correct, expected, matched = module.answer_checker(answer, puzzle.solution_payload)
    details = {"answer": answer, "is_correct": is_correct, "matched_count": matched, "expected_count": expected}
    record_guest_activity(db, puzzle, user, "solve" if is_correct else "attempt", details)
    db.commit()
    return PuzzleAttemptResponse(is_correct=is_correct, message="Correct" if is_correct else "Not yet",
                                 expected_count=expected, matched_count=matched)


def submit_puzzle_attempt(
    puzzle_id: str,
    answer: str,
    user_id: int | None,
    db: Session,
    response: Response | None = None,
) -> PuzzleAttemptResponse:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")

    puzzle_type = get_puzzle_type(puzzle.puzzle_type)
    if puzzle_type is None:
        raise HTTPException(status_code=400, detail="Unsupported puzzle type")
    is_correct, expected_count, matched_count = puzzle_type.answer_checker(answer, puzzle.solution_payload)

    db.add(
        PuzzleAttempt(
            puzzle_id=puzzle_id,
            user_id=user_id,
            revision_number=current_play_revision(db, puzzle),
            play_version=puzzle.play_version,
            answer=answer,
            is_correct=is_correct,
            attempt_metadata={"matched_count": matched_count, "expected_count": expected_count},
        )
    )
    record_puzzle_event(db, puzzle.id, user_id, "attempt", {
        "is_correct": is_correct,
        "matched_count": matched_count,
        "expected_count": expected_count,
    })
    record_puzzle_event(db, puzzle.id, user_id, "started", once_per_run=True)
    if is_correct:
        record_puzzle_event(
            db, puzzle.id, user_id, "completion",
            {"matched_count": matched_count, "expected_count": expected_count},
            once_per_run=True,
        )
        earner = db.get(User, user_id) if user_id is not None else None
        if completion_rewards.award(db, puzzle, earner) and response is not None:
            response.headers["X-Puzzary-Rewards-Earned"] = "1"
    db.commit()
    return PuzzleAttemptResponse(
        is_correct=is_correct,
        message="Correct." if is_correct else "Not quite. Try again.",
        # Playable puzzle modules use their dedicated server-side actions.
        # Returning partial match counts here creates a generic probing oracle.
        expected_count=None if puzzle_type.supports_web_play else expected_count,
        matched_count=None if puzzle_type.supports_web_play else matched_count,
    )


@app.post("/api/puzzles/{puzzle_id}/photos")
def upload_photo(
    puzzle_id: str,
    request: Request,
    user_id: int | None = Form(None),
    notes: str = Form(""),
    attempt_id: int | None = Form(None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, str | int]:
    user = require_api_user(request, db)
    if getattr(user, "is_guest_link", False):
        raise HTTPException(403, "Guest links do not allow photo uploads")
    if user_id is not None and user_id != user.id:
        require_permission(user,'puzzles.progress.any')
    photo_user_id = user_id if user_id is not None else user.id
    return save_photo(puzzle_id, file, notes, photo_user_id, db, attempt_id=attempt_id)


def reset_user_puzzle(puzzle_id: str, user_id: int, db: Session) -> Puzzle:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    plugin = get_puzzle_type(puzzle.puzzle_type)
    if plugin and plugin.progress_merger:
        db.scalar(select(User).where(User.id == user_id).with_for_update())
    progress = db.scalar(select(PuzzleProgress).where(PuzzleProgress.puzzle_id == puzzle_id, PuzzleProgress.user_id == user_id))
    if progress is not None:
        db.delete(progress)
    attempts = db.scalars(select(PuzzleAttempt).where(
        PuzzleAttempt.puzzle_id == puzzle_id, PuzzleAttempt.user_id == user_id,
        PuzzleAttempt.play_version == puzzle.play_version,
    )).all()
    record_puzzle_event(db, puzzle.id, user_id, "reset", {
        "cleared_progress": progress is not None,
        "cleared_attempts": len(attempts),
    })
    for attempt in attempts:
        db.delete(attempt)
    db.commit()
    return puzzle


def save_photo(
    puzzle_id: str,
    file: UploadFile,
    notes: str,
    user_id: int | None,
    db: Session,
    *,
    attempt_id: int | None = None,
) -> dict[str, str | int]:
    puzzle = db.get(Puzzle, puzzle_id)
    if puzzle is None:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    if len(notes) > 2000:
        raise HTTPException(status_code=422, detail="Photo notes must be 2,000 characters or fewer")
    attempt = db.get(PuzzleAttempt, attempt_id) if attempt_id is not None else None
    if attempt_id is not None and (
        attempt is None or attempt.puzzle_id != puzzle_id or attempt.user_id != user_id
    ):
        raise HTTPException(status_code=422, detail="The selected attempt does not belong to this puzzle and user")

    original_filename = safe_photo_filename(file.filename)
    first = file.file.read(16)
    media_type = detect_photo_media_type(first)
    if media_type is None:
        raise HTTPException(status_code=415, detail="Upload a JPEG, PNG, or WebP image")
    target_dir = UPLOAD_DIR / puzzle_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{uuid.uuid4().hex}{PHOTO_TYPES[media_type]}"
    temporary = target.with_suffix(target.suffix + ".upload")
    size = len(first)
    try:
        with temporary.open("xb") as handle:
            handle.write(first)
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > PHOTO_UPLOAD_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="Photo uploads are limited to 10 MB")
                handle.write(chunk)
        os.replace(temporary, target)
        photo = PuzzlePhoto(
            puzzle_id=puzzle_id,
            user_id=user_id,
            attempt_id=attempt_id,
            file_path=str(target),
            original_filename=original_filename,
            notes=notes.strip(),
        )
        db.add(photo)
        db.flush()
        record_puzzle_event(db, puzzle_id, user_id, "photo_upload", {
            "photo_id": photo.id,
            "content_type": media_type,
            "size_bytes": size,
        })
        db.commit()
        db.refresh(photo)
        return {"id": photo.id, "status": "uploaded", "size_bytes": size}
    except Exception:
        db.rollback()
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        remove_empty_photo_directory(puzzle_id)
        raise


def safe_photo_filename(filename: str | None) -> str:
    normalized = (filename or "photo").replace("\x00", "").replace("\\", "/")
    cleaned = Path(normalized).name.strip()
    return (cleaned or "photo")[:255]


def detect_photo_media_type(header: bytes) -> str | None:
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def photo_media_type(path: Path) -> str:
    media_types = {suffix: media_type for media_type, suffix in PHOTO_TYPES.items()}
    return media_types.get(path.suffix.lower(), "application/octet-stream")


def stored_photo_path(file_path: str) -> Path:
    root = UPLOAD_DIR.resolve()
    target = Path(file_path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404, detail="Photo file not found")
    return target


def delete_photo_file(file_path: str) -> None:
    try:
        stored_photo_path(file_path).unlink(missing_ok=True)
    except HTTPException:
        pass


def remove_empty_photo_directory(puzzle_id: str) -> None:
    directory = (UPLOAD_DIR / puzzle_id).resolve()
    if directory.parent != UPLOAD_DIR.resolve():
        return
    try:
        directory.rmdir()
    except (FileNotFoundError, OSError):
        pass
