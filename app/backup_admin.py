"""Browser and API entry points for encrypted instance backups."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPBearer
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from app import native_auth, server_backups as backups
from app.backup_archive import BackupError, CHUNK, MAX_ARCHIVE, passphrase_bytes
from app.database import SessionLocal, engine, get_db
from app.oidc import decrypt_secret, encrypt_secret
from app.permissions import audit, require
from app.plugin_packages import LOADED_PACKAGES
from app.web_errors import WebFormError


router = APIRouter()
logger = logging.getLogger(__name__)
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
PASSPHRASE = Annotated[str, Form(min_length=12, max_length=256)]
RESTORE_TICKET = Annotated[str, Form(max_length=1024)]
UPLOAD_SCHEMA = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["archive", "passphrase"],
    "properties": {"archive": {"type": "string", "format": "binary"},
                   "passphrase": {"type": "string", "format": "password"}},
}}}}}
UPLOAD_LIMIT_MESSAGE = "The uploaded file is larger than 512 MiB."


class ScheduleInput(BaseModel):
    enabled: bool = False
    hour: int = Field(ge=0, le=23, default=3)
    keep: int = Field(ge=1, le=30, default=7)
    passphrase: str = Field(default="", max_length=256)


def core():
    from app import main
    return main


def root():
    return backups.backup_root(core().UPLOAD_DIR)


def packages():
    return {slug: package.version for slug, package in LOADED_PACKAGES.items()}


def authorize_admin(user):
    require(user, "settings.manage")
    require(user, "roles.manage")
    return user


def web_user(request, db, csrf=None):
    user = core().require_web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    authorize_admin(user)
    if csrf is not None:
        native_auth.require_csrf(request, csrf)
    return user


def api_user(request: Request, response: Response, db=Depends(get_db), bearer=Depends(HTTPBearer(auto_error=False))):
    response.headers.update(HEADERS)
    user = core().api_user_from_token(request, db)
    if user is None:
        raise HTTPException(401, "API token required")
    require(user, "api.use")
    return authorize_admin(user)


def audit_backup(db, user, action, name, **details):
    audit(db, user, "server_backup", name, action, {}, details)
    db.commit()


def unexpected(error):
    if isinstance(error, BackupError):
        return WebFormError(str(error))
    logger.warning("Server backup operation failed (%s)", type(error).__name__)
    return WebFormError("The backup operation could not be confirmed. Check saved backups and server logs before retrying.",
                        status_code=500)


def schedule_values(db):
    raw = core().app_setting(db, backups.SETTINGS_KEY)
    return json.loads(raw) if raw else {"enabled": False, "hour": 3, "keep": 7, "secret": ""}


def schedule_result(db):
    raw = core().app_setting(db, backups.RESULT_KEY)
    return json.loads(raw) if raw else None


def update_schedule(db, user, settings):
    current = schedule_values(db)
    secret = current["secret"]
    if settings.enabled and settings.passphrase:
        # Validate the same length limits as archive encryption without retaining the input.
        passphrase_bytes(settings.passphrase)
        secret = encrypt_secret(settings.passphrase, core().SESSION_SECRET)
    if settings.enabled and not secret:
        raise BackupError("Choose an encryption passphrase for scheduled backups.")
    new = {"enabled": settings.enabled, "hour": settings.hour, "keep": settings.keep,
           "secret": secret if settings.enabled else "", "actor_id": user.id}
    core().set_app_setting(db, backups.SETTINGS_KEY, json.dumps(new))
    audit_backup(db, user, "backup.schedule_changed", "schedule", enabled=settings.enabled,
                 hour=settings.hour, keep=settings.keep)
    return settings.model_dump(exclude={"passphrase"})


def list_items(db):
    current = schedule_values(db)
    schedule = {key: current[key] for key in ("enabled", "hour", "keep")}
    return {
        "schedule": schedule,
        "result": schedule_result(db),
        "archives": [{"name": path.name, "size": path.stat().st_size} for path in backups.archives(root())],
    }


def render(request, user, **context):
    return core().templates.TemplateResponse(
        request, "admin_backups.html", {"current_user": user, "admin_layout": user.admin_layout or "new",
                                         "csrf": native_auth.csrf_token(request), **context},
        headers=HEADERS,
    )


def create(db, user, passphrase):
    directory = root()
    try:
        with backups.operation(directory):
            archive = backups.create_backup(engine, directory, core().UPLOAD_DIR, passphrase, core().SESSION_SECRET,
                                            core().app_base_url(db), packages())
        audit_backup(db, user, "backup.created", archive.name)
        return {"name": archive.name, "size": archive.stat().st_size}
    except (BackupError, OSError, SQLAlchemyError) as error:
        raise unexpected(error) from error


def download(db, user, name):
    try:
        archive = backups.named_archive(root(), name)
    except BackupError as error:
        raise HTTPException(404, str(error)) from error
    audit_backup(db, user, "backup.downloaded", name)
    return FileResponse(archive, filename=name, media_type="application/octet-stream", headers=HEADERS)


def remove(db, user, name):
    directory = root()
    try:
        with backups.operation(directory):
            backups.named_archive(directory, name).unlink()
        audit_backup(db, user, "backup.deleted", name)
    except (BackupError, OSError, SQLAlchemyError) as error:
        raise unexpected(error) from error


def signer():
    return URLSafeTimedSerializer(core().SESSION_SECRET, salt="puzzary-backup-preview-v1")


async def parse_preview(request, db, user, *, browser=False):
    limit = MAX_ARCHIVE + CHUNK  # Allow the multipart envelope as well as the archive.
    declared = request.headers.get("Content-Length")
    if declared:
        try:
            received_size = int(declared)
        except ValueError as error:
            raise WebFormError("The upload size is invalid.", status_code=400) from error
        if received_size > limit:
            raise WebFormError(UPLOAD_LIMIT_MESSAGE, status_code=413)
    received = 0

    async def limited_receive():
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > limit:
            raise MultiPartException(UPLOAD_LIMIT_MESSAGE)
        return message

    bounded = Request(request.scope, limited_receive)
    try:
        async with bounded.form(max_files=1, max_fields=3, max_part_size=4096) as form:
            # Web and API callers share the same archive and passphrase validation.
            if browser:
                native_auth.require_csrf(request, form.get("csrf"))
            archive, passphrase = form.get("archive"), form.get("passphrase")
            if not isinstance(archive, UploadFile) or not isinstance(passphrase, str):
                raise WebFormError("Choose an encrypted backup and enter its passphrase.")
            return await run_in_threadpool(inspect_upload, db, user, archive, passphrase)
    except HTTPException as error:
        if error.status_code == 400 and error.detail == UPLOAD_LIMIT_MESSAGE:
            raise WebFormError(UPLOAD_LIMIT_MESSAGE, status_code=413) from error
        raise


def inspect_upload(db, user, upload, passphrase):
    directory = root()
    path = None
    completed = False
    try:
        with backups.operation(directory):
            path = backups.stage(directory, upload.file)
            result = backups.preview(engine, path, passphrase, directory, core().SESSION_SECRET, packages())
            digest = backups.file_digest(path)
        audit_backup(db, user, "backup.previewed", digest, conflicts=bool(result["conflicts"]))
        completed = True
        return result | {"ticket": signer().dumps({"file": path.name.removeprefix(".preview-"), "sha": digest, "user": user.id})}
    except (BackupError, OSError, SQLAlchemyError) as error:
        raise unexpected(error) from error
    finally:
        if path is not None and not completed:
            path.unlink(missing_ok=True)


def restore(db, user, ticket, passphrase, confirmation):
    if confirmation != "RESTORE":
        raise WebFormError("Type RESTORE to confirm replacement of this instance.")
    try:
        claims = signer().loads(ticket, max_age=1800)
    except BadSignature as error:
        raise WebFormError("The restore preview expired. Upload the backup again.") from error
    if claims["user"] != user.id:
        raise HTTPException(403, "This restore preview belongs to another administrator")
    operator_id = user.id
    target_url = core().app_base_url(db)
    db.rollback()
    directory = root()
    try:
        with backups.operation(directory):
            archive = backups.staged_archive(directory, claims["file"])
            if not hmac.compare_digest(backups.file_digest(archive), claims["sha"]):
                raise BackupError("The uploaded backup changed after the preview.")
            recovery = backups.apply_restore(engine, directory, core().UPLOAD_DIR, archive, passphrase,
                                             core().SESSION_SECRET, target_url, packages(), operator_id)
            # Removing a consumed preview is cleanup after the transaction commits.
            try:
                archive.unlink(missing_ok=True)
            except OSError:
                logger.warning("A completed restore preview could not be removed.")
        return recovery
    except (BackupError, OSError, SQLAlchemyError) as error:
        # Roll back only the request connection. The restore connection owns its transaction.
        db.rollback()
        current = db.get(core().User, operator_id)
        if current:
            audit_backup(db, current, "backup.restore_failed", claims["sha"])
        raise unexpected(error) from error


@router.get("/admin/backups")
def backup_page(request: Request, db=Depends(get_db)):
    user = web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    backups.expire_previews(root())
    data = list_items(db)
    return render(request, user, **data, notice=request.query_params.get("result"))


@router.post("/admin/backups/create")
def backup_create(request: Request, passphrase: PASSPHRASE, csrf: Annotated[str, Form()] = "", db=Depends(get_db)):
    user = web_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    create(db, user, passphrase)
    return RedirectResponse("/admin/backups?result=created", 303)


@router.get("/admin/backups/files/{name}")
def backup_download(name: str, request: Request, db=Depends(get_db)):
    user = web_user(request, db)
    return user if isinstance(user, RedirectResponse) else download(db, user, name)


@router.post("/admin/backups/files/{name}/delete")
def backup_delete(name: str, request: Request, csrf: Annotated[str, Form()] = "", db=Depends(get_db)):
    user = web_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    remove(db, user, name)
    return RedirectResponse("/admin/backups?result=deleted", 303)


@router.post("/admin/backups/schedule")
def backup_schedule(request: Request, csrf: Annotated[str, Form()] = "", enabled: Annotated[bool, Form()] = False,
                    hour: Annotated[int, Form(ge=0, le=23)] = 3, keep: Annotated[int, Form(ge=1, le=30)] = 7,
                    passphrase: Annotated[str, Form(max_length=256)] = "", db=Depends(get_db)):
    user = web_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    try:
        update_schedule(db, user, ScheduleInput(enabled=enabled, hour=hour, keep=keep, passphrase=passphrase))
    except BackupError as error:
        raise unexpected(error) from error
    return RedirectResponse("/admin/backups?result=schedule", 303)


@router.post("/admin/backups/preview")
async def backup_preview(request: Request, db=Depends(get_db)):
    user = web_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    preview = await parse_preview(request, db, user, browser=True)
    return render(request, user, preview=preview)


@router.post("/admin/backups/restore")
def backup_restore(request: Request, ticket: RESTORE_TICKET, passphrase: PASSPHRASE,
                   confirmation: Annotated[str, Form(max_length=16)], csrf: Annotated[str, Form()] = "", db=Depends(get_db)):
    user = web_user(request, db, csrf)
    if isinstance(user, RedirectResponse):
        return user
    restore(db, user, ticket, passphrase, confirmation)
    core().apply_runtime_instance_settings(db)
    request.session.clear()
    return RedirectResponse("/login?return_to=%2Fadmin%2Fbackups", 303)


@router.get("/api/admin/backups", tags=["Backups"])
def api_list_backups(user=Depends(api_user), db=Depends(get_db)):
    """List completed archives and the backup schedule without returning secrets."""
    return list_items(db)


@router.post("/api/admin/backups", status_code=201, tags=["Backups"])
def api_create_backup(passphrase: PASSPHRASE, user=Depends(api_user), db=Depends(get_db)):
    """Build a downloadable encrypted backup."""
    return create(db, user, passphrase)


@router.get("/api/admin/backups/files/{name}", tags=["Backups"])
def api_download_backup(name: str, user=Depends(api_user), db=Depends(get_db)):
    return download(db, user, name)


@router.delete("/api/admin/backups/files/{name}", status_code=204, tags=["Backups"])
def api_remove_backup(name: str, user=Depends(api_user), db=Depends(get_db)):
    remove(db, user, name)


@router.put("/api/admin/backups/schedule", tags=["Backups"])
def api_schedule_backup(settings: ScheduleInput, user=Depends(api_user), db=Depends(get_db)):
    """Configure daily UTC scheduling and retention for scheduled archives."""
    try:
        return update_schedule(db, user, settings)
    except BackupError as error:
        raise unexpected(error) from error


@router.post("/api/admin/backups/preview", tags=["Backups"], openapi_extra=UPLOAD_SCHEMA)
async def api_preview_backup(request: Request, user=Depends(api_user), db=Depends(get_db)):
    """Validate an encrypted upload and return record counts and conflicts."""
    return await parse_preview(request, db, user)


@router.post("/api/admin/backups/restore", tags=["Backups"])
def api_restore_backup(ticket: RESTORE_TICKET, passphrase: PASSPHRASE, confirmation: Annotated[str, Form(max_length=16)],
                       user=Depends(api_user), db=Depends(get_db)):
    """Restore a previewed archive to a clean instance after explicit confirmation."""
    recovery = restore(db, user, ticket, passphrase, confirmation)
    core().apply_runtime_instance_settings(db)
    return {"restored": True, "recovery": recovery}


def scheduled_backup(at):
    with SessionLocal() as db:
        schedule = schedule_values(db)
        if not schedule["enabled"] or at.hour < schedule["hour"]:
            return
        day = at.date().isoformat()
        result = schedule_result(db) or {}
        if result.get("day") == day and result.get("status") != "running":
            return
        directory = root()
        with backups.operation(directory):
            db.expire_all()
            schedule = schedule_values(db)
            if not schedule["enabled"] or at.hour < schedule["hour"]:
                return
            previous = schedule_result(db) or {}
            if previous.get("day") == day:
                if previous.get("status") == "running":
                    previous.update(status="failed", detail="The previous attempt was interrupted.")
                    core().set_app_setting(db, backups.RESULT_KEY, json.dumps(previous))
                    db.commit()
                return
            # Record the claim before building so a failed or interrupted run cannot loop.
            result = {"day": day, "status": "running"}
            core().set_app_setting(db, backups.RESULT_KEY, json.dumps(result))
            db.commit()
            try:
                actor = db.get(core().User, schedule.get("actor_id"))
                if not actor or not actor.can("settings.manage") or not actor.can("roles.manage"):
                    raise BackupError("An authorized administrator must save this schedule again.")
                password = decrypt_secret(schedule["secret"], core().SESSION_SECRET)
                archive = backups.create_backup(engine, directory, core().UPLOAD_DIR, password, core().SESSION_SECRET,
                                                core().app_base_url(db), packages(), "scheduled")
                scheduled = [path for path in backups.archives(directory) if path.name.startswith("scheduled-")]
                for old in scheduled[schedule["keep"]:]:
                    old.unlink()
                result.update(status="complete", archive=archive.name)
                audit(db, actor, "server_backup", archive.name, "backup.scheduled", {}, {})
            except (BackupError, OSError, SQLAlchemyError) as error:
                result.update(status="failed", detail=str(error) if isinstance(error, BackupError) else "Check disk space and server logs.")
                logger.warning("Scheduled backup failed (%s)", type(error).__name__)
            core().set_app_setting(db, backups.RESULT_KEY, json.dumps(result))
            db.commit()


async def backup_loop():
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(scheduled_backup, datetime.now(timezone.utc))
        except (BackupError, OSError, SQLAlchemyError, ValueError) as error:
            logger.warning("The backup scheduler could not run (%s)", type(error).__name__)
