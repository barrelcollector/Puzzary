"""Presentation of failed page loads and enhanced form submissions."""
from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException


FORM_HEADER = "X-Puzzary-Web-Form"
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
logger = logging.getLogger(__name__)
ERROR_COPY = {
    400: ("Check the request", "Check your entries and try again."),
    401: ("Sign in required", "Sign in to continue. Your session may have expired."),
    403: ("Access denied", "Your account does not have permission to use this page or action."),
    404: ("Page not found", "This page or item may have moved or is no longer available."),
    409: ("Changes conflict", "Refresh the page to check for newer changes before trying again."),
    422: ("Check the form", "Check your entries and try again."),
    429: ("Too many attempts", "Wait a moment, then try again."),
    500: ("Something went wrong", "Puzzary could not finish your request. Try again in a moment."),
}


class WebFormError(HTTPException):
    """An actionable validation message explicitly safe to display in a form."""

    def __init__(self, detail: str, *, field: str = "", status_code: int = 422):
        super().__init__(status_code, detail)
        self.field = field


def application_path(request: Request) -> str:
    path = request.scope.get("path", "")
    root = request.scope.get("root_path", "")
    if root and path.startswith(root + "/"):
        return path[len(root):]
    return path


def api_request(request: Request) -> bool:
    path = application_path(request)
    return path == "/api" or path.startswith("/api/")


def enhanced_form(request: Request) -> bool:
    return request.method == "POST" and not api_request(request) and request.headers.get(FORM_HEADER) == "1"


def browser_navigation(request: Request) -> bool:
    if api_request(request) or request.headers.get("authorization"):
        return False
    if request.headers.get("sec-fetch-mode") == "navigate":
        return True
    return any(
        entry.split(";", 1)[0].strip().lower() == "text/html"
        for entry in request.headers.get("accept", "").split(",")
    )


def error_response(request: Request, status: int, *, errors=None, reference=None, headers=None):
    title, message = ERROR_COPY.get(status, ERROR_COPY[500] if status >= 500 else ERROR_COPY[400])
    headers = {
        key: value for key, value in (headers or {}).items()
        if key.lower() not in {"content-length", "content-type", "cache-control", "vary"}
    }
    headers.update({
        "Cache-Control": "no-store",
        "Vary": f"Accept, Sec-Fetch-Mode, {FORM_HEADER}",
    })
    errors = errors or [{"message": message}]
    if enhanced_form(request):
        return JSONResponse({"errors": errors, "reference": reference}, status, headers)
    return templates.TemplateResponse(request, "web_error.html", {
        "status": status,
        "title": title,
        "errors": errors,
        "reference": reference,
        "root": request.scope.get("root_path", "").rstrip("/"),
    }, status_code=status, headers=headers)


async def handle_http_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code < 400 or not (enhanced_form(request) or browser_navigation(request)):
        return await http_exception_handler(request, exc)
    errors = [{"field": exc.field, "message": exc.detail}] if isinstance(exc, WebFormError) else None
    return error_response(request, exc.status_code, errors=errors, headers=exc.headers)


async def handle_validation_error(request: Request, exc: RequestValidationError):
    path = application_path(request)
    if path == "/api/password/recovery/confirm" or path.startswith(("/login/webauthn/", "/account/security/webauthn/")):
        return JSONResponse({"detail": [
            {"type": entry["type"], "loc": list(entry["loc"]), "msg": entry["msg"]} for entry in exc.errors()
        ]}, status_code=422, headers={"Cache-Control": "no-store"})
    if not (enhanced_form(request) or browser_navigation(request)):
        return await request_validation_exception_handler(request, exc)
    errors = []
    for entry in exc.errors():
        source, *location = entry.get("loc") or ("",)
        field = location[0] if source == "body" and location and isinstance(location[0], str) else ""
        message = "This field is required." if entry["type"] == "missing" else "Enter a valid value."
        if not field:
            message = "One of the submitted values is missing or invalid."
        item = {"field": field, "message": message}
        if item not in errors:
            errors.append(item)
    return error_response(request, 422, errors=errors)


def unexpected_error(request: Request, exc: Exception):
    reference = uuid4().hex[:12]
    route = request.scope.get("route")
    # Exception messages and request URLs can contain secrets from form input.
    logger.error("Request failed [%s]: %s %s (%s)", reference, request.method,
                 getattr(route, "path", "<unmatched>"), type(exc).__name__)
    if enhanced_form(request) or browser_navigation(request):
        return error_response(request, 500, reference=reference)
    return JSONResponse({"detail": "Internal server error", "reference": reference}, 500,
                        headers={"Cache-Control": "no-store"})


def form_redirect(request: Request, response):
    if response.status_code != 303 or not enhanced_form(request):
        return response
    location = response.headers.get("location", "")
    target = urlsplit(location)
    if not location.startswith("/") or location.startswith("//") or target.netloc or target.scheme:
        return response
    # Selected legacy forms already use a controlled error message in a redirect.
    # Keep the current document and its inputs for those failures.
    source = application_path(request)
    returns_to_form = target.path == source or (
        source.startswith("/admin/users/") and target.path == "/admin/users"
    )
    message = parse_qs(target.query).get("error", [""])[0] if returns_to_form else ""
    if message:
        result = error_response(request, 422, errors=[{"message": message}])
    else:
        result = JSONResponse({"location": location}, headers={"Cache-Control": "no-store"})
    for key, value in response.headers.items():
        if key.lower() not in {"content-length", "content-type", "location", "cache-control", "vary"}:
            result.headers.append(key, value)
    return result
