"""Check official Core releases and dispatch upgrades to an opt-in host updater."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as GitHubRequest, urlopen

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.core_update_install import installer_status, queue_install
from app.database import SessionLocal, get_db
from app.native_auth import csrf_token, require_csrf
from app.permissions import require
from app.version import __version__
from app.web_errors import WebFormError


router = APIRouter()
PAGE = "/admin/settings/core-updates"
API = "https://api.github.com/repos/barrelcollector/Puzzary/releases"
RELEASES = "https://github.com/barrelcollector/Puzzary/releases"
SETTINGS = "core_update_settings"
CACHE = "core_update_cache"
LOCK = Lock()
VERSION = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def core():
    from app import main
    return main


def semantic_version(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) and len(value) <= 160 else None
    if not match:
        return None
    identifiers = []
    for part in (match[4] or "").split(".") if match[4] else ():
        if part.isascii() and part.isdigit():
            if len(part) > 1 and part.startswith("0"):
                return None
            identifiers.append((0, int(part)))
        else:
            identifiers.append((1, part))
    return int(match[1]), int(match[2]), int(match[3]), not bool(match[4]), tuple(identifiers)


def read_json(db, key):
    try:
        value = json.loads(core().app_setting(db, key, "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def preferences(db):
    enabled = os.getenv("PUZZARY_CORE_UPDATE_CHECKS", "true").lower() not in {"0", "false", "off", "no"}
    return {"enabled": enabled, "hours": 24, "channel": "stable", "dismissed": "", **read_json(db, SETTINGS)}


def release_choices(releases):
    versions = []
    for release in releases:
        tag = release.get("tag_name")
        version = semantic_version(tag)
        if version is None or release.get("draft") or not release.get("published_at"):
            continue
        versions.append((version, tag, bool(release.get("prerelease")) or not version[3]))
    ranked = sorted(versions, reverse=True)
    return {
        "stable": next((tag for _, tag, early in ranked if not early), ""),
        "prerelease": ranked[0][1] if ranked else "",
    }


def github_releases(etag):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Puzzary-Core-Update-Check"}
    if etag:
        headers["If-None-Match"] = etag
    releases = []
    for page in range(1, 11):
        request = GitHubRequest(f"{API}?per_page=100&page={page}", headers=headers)
        # The request URL is built from the fixed official HTTPS API.
        with urlopen(request, timeout=5) as response:  # nosec B310
            body = json.loads(response.read(4_000_001))
            if not isinstance(body, list) or not all(isinstance(item, dict) for item in body):
                raise ValueError("Unexpected GitHub release response")
            releases.extend(body)
            if 'rel="next"' not in response.headers.get("Link", ""):
                return release_choices(releases), response.headers.get("ETag", "") if page == 1 else ""
        headers.pop("If-None-Match", None)
    raise ValueError("The release catalog exceeded the supported page limit")


def retry_at(error, now):
    retry = error.headers.get("Retry-After", "")
    if retry.isdigit():
        return now + int(retry)
    if retry:
        try:
            return int(parsedate_to_datetime(retry).timestamp())
        except (ValueError, TypeError, OverflowError):
            pass
    reset = error.headers.get("X-RateLimit-Reset", "")
    if reset.isdigit() and error.headers.get("X-RateLimit-Remaining") == "0":
        return int(reset)
    return now + 900


def check(manual=False):
    if not LOCK.acquire(blocking=False):
        return
    try:
        now = int(time.time())
        with SessionLocal() as db:
            settings, cache = preferences(db), read_json(db, CACHE)
        if not manual and not settings["enabled"]:
            return
        if now < cache.get("retry_at", 0) or now - cache.get("attempted", 0) < 60:
            return
        if not manual and not cache.get("error") and now - cache.get("attempted", 0) < settings["hours"] * 3600:
            return
        cache.update(attempted=now, retry_at=0, error="")
        try:
            cache["releases"], cache["etag"] = github_releases(cache.get("etag"))
            cache["checked"] = now
        except HTTPError as error:
            if error.code == 304:
                cache["checked"] = now
            elif error.code in {403, 429}:
                cache.update(error="GitHub declined the request. Try again after the retry time.",
                             retry_at=max(now + 60, retry_at(error, now)))
            else:
                cache.update(error="GitHub releases are temporarily unavailable.", retry_at=max(now + 60, retry_at(error, now)))
            error.close()
        except (URLError, OSError, ValueError):
            cache.update(error="Could not check GitHub releases. The last successful result is still shown.",
                         retry_at=now + 900)
        with SessionLocal() as db:
            core().set_app_setting(db, CACHE, json.dumps(cache))
            db.commit()
    finally:
        LOCK.release()


async def check_loop():
    while True:
        try:
            await asyncio.to_thread(check)
        except Exception:
            logging.getLogger(__name__).warning("Could not save the Core update check.")
        await asyncio.sleep(60)


def update_status(db):
    settings, cache = preferences(db), read_json(db, CACHE)
    tag = cache.get("releases", {}).get(settings["channel"], "")
    installed, latest = semantic_version(__version__), semantic_version(tag)
    available = installed is not None and latest is not None and latest > installed
    return {
        **settings, "installed": __version__, "installed_known": installed is not None, "latest": tag,
        "available": available, "ahead": installed is not None and latest is not None and installed > latest,
        "notice": available and settings["dismissed"] != tag,
        "checked_at": datetime.fromtimestamp(cache["checked"], timezone.utc) if cache.get("checked") else None,
        "attempted_at": datetime.fromtimestamp(cache["attempted"], timezone.utc) if cache.get("attempted") else None,
        "retry_at": datetime.fromtimestamp(cache["retry_at"], timezone.utc) if cache.get("retry_at", 0) > time.time() else None,
        "error": cache.get("error", ""), "release_url": f"{RELEASES}/tag/{quote(tag, safe='')}" if tag else RELEASES,
        "install_method": os.getenv("PUZZARY_INSTALL_METHOD", ""),
        "installer": installer_status(),
    }


@router.get(PAGE)
def settings_page(request: Request, db=Depends(get_db)):
    user = core().require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require(user, "settings.manage")
    return core().templates.TemplateResponse(request, "core_updates.html", {
        "current_user": user, "updates": update_status(db), "csrf_token": csrf_token(request),
    })


@router.post(PAGE)
def change_settings(request: Request, background: BackgroundTasks, csrf: str = Form(""),
                    action: str = Form("save"), enabled: bool = Form(False), hours: int = Form(24),
                    channel: str = Form("stable"), target: str = Form(""),
                    db=Depends(get_db, scope="function")):
    user = core().require_admin_user(request, db)
    if isinstance(user, RedirectResponse):
        return user
    require(user, "settings.manage")
    require_csrf(request, csrf)
    settings = preferences(db)
    if action == "check":
        background.add_task(check, manual=True)
        return RedirectResponse(f"{PAGE}?checking=1", status_code=303)
    if action == "install":
        queue_install(update_status(db), target)
        return RedirectResponse(PAGE, status_code=303)
    if action == "dismiss":
        status = update_status(db)
        if status["available"]:
            settings["dismissed"] = status["latest"]
    elif action == "save":
        if channel not in {"stable", "prerelease"} or not 1 <= hours <= 168:
            raise WebFormError("Choose a channel and an interval from 1 to 168 hours.")
        settings.update(enabled=enabled, hours=hours, channel=channel)
    else:
        raise WebFormError("Unknown update action.")
    core().set_app_setting(db, SETTINGS, json.dumps(settings))
    db.commit()
    return RedirectResponse(PAGE, status_code=303)


def require_update_api_token(request: Request, db):
    user = core().api_user_from_token(request, db)
    if user is None:
        raise WebFormError("API token required.", status_code=401)
    require(user, "api.use")
    require(user, "settings.manage")


@router.get("/api/core/updates")
def api_core_update_status(request: Request, db=Depends(get_db)):
    require_update_api_token(request, db)
    return update_status(db)


@router.post("/api/core/updates/install", status_code=202)
def api_core_update_install(request: Request, target: str = Body(embed=True), db=Depends(get_db)):
    require_update_api_token(request, db)
    return {"id": queue_install(update_status(db), target), "target": target}
