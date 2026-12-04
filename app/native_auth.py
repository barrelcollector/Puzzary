"""Local WebAuthn and authenticator-app sign-in, independent of OIDC."""
from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from io import BytesIO
from urllib.parse import urlsplit

import pyotp
import qrcode
from qrcode.image.svg import SvgPathImage
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorAttachment, AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                     ResidentKeyRequirement, UserVerificationRequirement)

from app.database import get_db
from app.models import NativeAuthChallenge, NativeAuthenticator, NativeAuthProfile, NativeRecoveryCode, PermissionRole, User
from app.oidc import OIDCError, decrypt_secret, encrypt_secret
from app.permissions import audit, require, utc_datetime
from app.web_errors import WebFormError


router = APIRouter()
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}
RECENT_SECONDS = 300
POLICY_KEY = "native_auth_policy"


def core():
    from app import main
    return main


def now():
    return datetime.now(timezone.utc)


def origin_for(db):
    origin = core().app_base_url(db)
    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        return None
    if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname == "localhost"):
        host = parsed.hostname
        default_port = 443 if parsed.scheme == "https" else 80
        server = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            server = f"{server}:{port}"
        return f"{parsed.scheme}://{server}", host
    return None


def local_allowed(db, user):
    return user is not None and user.is_active and (core().oidc_login_mode(db) != "oidc" or user.is_admin)


def get_policy(db):
    try:
        policy = json.loads(core().app_setting(db, POLICY_KEY, "{}"))
        if isinstance(policy, dict) and policy.get("mode") in {"optional", "all", "roles"}:
            return policy
    except ValueError:
        pass
    return {"mode": "optional", "roles": [], "enforce_at": ""}


def policy_applies(db, user, *, after_grace=True):
    policy = get_policy(db)
    if policy["mode"] == "optional":
        return False
    if policy["mode"] == "roles":
        selected = set(policy.get("roles", []))
        assigned = {role.id for role in user.roles}
        assigned.update(role.id for group in user.account_groups for role in group.roles)
        if not selected.intersection(assigned):
            return False
    deadline = policy.get("enforce_at")
    if not after_grace or not deadline:
        return True
    return now() >= utc_datetime(datetime.fromisoformat(deadline))


def auth_factors(db, user_id):
    return list(db.scalars(select(NativeAuthenticator).where(NativeAuthenticator.user_id == user_id)
                           .order_by(NativeAuthenticator.created_at, NativeAuthenticator.id)))


def enrollment_required(db, user):
    if policy_applies(db, user):
        return True
    profile = db.get(NativeAuthProfile, user.id)
    return bool(profile and profile.reenroll_required)


def needs_native_proof(db, user):
    return enrollment_required(db, user) or bool(
        db.scalar(select(NativeAuthenticator.id).where(NativeAuthenticator.user_id == user.id).limit(1))
    )


def session_allowed(request, db, user):
    if request.session.get("auth_method") == "oidc":
        return True
    return local_allowed(db, user) and (
        request.session.get("native_verified") is True or not needs_native_proof(db, user)
    )


def recent_auth(request, method="local"):
    elapsed = int(time.time()) - int(request.session.get("native_auth_at", 0))
    return request.session.get("auth_method") == method and 0 <= elapsed < RECENT_SECONDS


def start_full_session(request, db, user, target, *, verified=False):
    if not local_allowed(db, user):
        raise HTTPException(403, "Local sign-in is unavailable.")
    if not verified and needs_native_proof(db, user):
        raise HTTPException(403, "Complete additional verification to sign in.")
    user_id, version = user.id, user.session_version or 1
    user.last_login_at = now()
    db.commit()
    request.session.clear()
    request.session.update({
        "user_id": user_id, "session_version": version,
        "auth_method": "local", "native_auth_at": int(time.time()), "native_verified": verified,
    })
    if user.must_change_password:
        return "/account/password?message=Please%20set%20a%20new%20password."
    if user.is_admin and core().setup_pending(db):
        return "/setup"
    return core().safe_return_to(target)


def new_challenge(request, db, purpose, user=None, **data):
    previous = request.session.get(purpose)
    if previous:
        db.execute(delete(NativeAuthChallenge).where(NativeAuthChallenge.id == previous))
    db.execute(delete(NativeAuthChallenge).where(NativeAuthChallenge.expires_at <= now())
               .execution_options(synchronize_session=False))
    key = secrets.token_urlsafe(32)
    if user is not None:
        data["version"] = user.session_version or 1
    challenge = NativeAuthChallenge(
        id=key, user_id=user.id if user is not None else None, purpose=purpose,
        data=data, expires_at=now() + timedelta(seconds=RECENT_SECONDS),
    )
    db.add(challenge)
    db.commit()
    request.session[purpose] = key
    return challenge


def session_challenge(request, db, purpose):
    key = request.session.get(purpose)
    challenge = db.get(NativeAuthChallenge, key) if key else None
    if challenge is None or challenge.purpose != purpose or utc_datetime(challenge.expires_at) <= now():
        raise WebFormError("This sign-in or setup attempt expired. Start again.", status_code=403)
    return challenge


def consume_challenge(request, db, purpose):
    challenge = session_challenge(request, db, purpose)
    data, user_id = challenge.data, challenge.user_id
    result = db.execute(delete(NativeAuthChallenge).where(
        NativeAuthChallenge.id == challenge.id, NativeAuthChallenge.expires_at > now(),
    ).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        db.rollback()
        raise WebFormError("This attempt has already been used. Start again.", status_code=403)
    db.commit()
    request.session.pop(purpose, None)
    return user_id, data


def begin_password_login(request, db, user, target):
    if not local_allowed(db, user):
        return "/login?error=Local%20sign-in%20is%20unavailable."
    if not needs_native_proof(db, user):
        return start_full_session(request, db, user, target)
    mode = "verify" if auth_factors(db, user.id) else "enroll"
    request.session.clear()
    new_challenge(request, db, "native_pending", user, target=target, mode=mode)
    return "/login/verify" if mode == "verify" else "/account/security"


def pending_actor(request, db, mode):
    challenge = session_challenge(request, db, "native_pending")
    user = db.get(User, challenge.user_id)
    if not local_allowed(db, user) or challenge.data["mode"] != mode or (
        user.session_version or 1
    ) != challenge.data["version"]:
        raise WebFormError("Sign in again before continuing.", status_code=403)
    return user, challenge


def finish_pending(request, db, user, challenge):
    target = challenge.data["target"]
    result = db.execute(delete(NativeAuthChallenge).where(
        NativeAuthChallenge.id == challenge.id, NativeAuthChallenge.expires_at > now(),
    ).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        db.rollback()
        raise WebFormError("This sign-in attempt has already been used.", status_code=403)
    return start_full_session(request, db, user, target, verified=True)


def csrf_token(request):
    return request.session.setdefault("native_csrf", secrets.token_urlsafe(32))


def require_csrf(request, token):
    expected = request.session.get("native_csrf", "")
    if not isinstance(token, str) or not token.isascii() or not expected or not hmac.compare_digest(expected, token):
        raise WebFormError("This form expired. Reload the page and try again.", status_code=403)


def rate_limit(request, action, user=None):
    limited = core().consume_registration_attempt(request, "native-" + action, "", window=60, maximum=30)
    if user is not None:
        limited = limited or core().consume_registration_attempt(
            request, "native-user-" + action, str(user.id), window=60, maximum=10,
        )
    if limited:
        raise WebFormError("Too many attempts. Wait a moment and try again.", status_code=429)


def locked_user(db, user_id):
    return db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))


def require_security_actor(request, db, *, enrollment=False):
    user = core().current_user(request, db)
    if user is not None:
        if not recent_auth(request):
            raise WebFormError("Sign in with your local account again before changing security settings.", status_code=403)
        return user, None
    if enrollment:
        return pending_actor(request, db, "enroll")
    raise WebFormError("Sign in locally before changing security settings.", status_code=403)


def check_version(db, user_id, version):
    user = locked_user(db, user_id)
    if not local_allowed(db, user) or (user.session_version or 1) != version:
        raise WebFormError("Sign in again before continuing.", status_code=403)
    return user


def auth_profile(db, user):
    profile = db.get(NativeAuthProfile, user.id)
    if profile is None:
        profile = NativeAuthProfile(user_id=user.id, user_handle=secrets.token_urlsafe(32), reenroll_required=False)
        db.add(profile)
        db.flush()
    return profile


def clear_credentials(db, user, *, include_profile=False):
    models = (NativeAuthenticator, NativeRecoveryCode, NativeAuthChallenge)
    for model in models + ((NativeAuthProfile,) if include_profile else ()):
        db.execute(delete(model).where(model.user_id == user.id))


def factor_changed(request, db, user, pending):
    profile = auth_profile(db, user)
    profile.reenroll_required = False
    user.session_version = (user.session_version or 1) + 1
    if pending is not None:
        return finish_pending(request, db, user, pending)
    version = user.session_version
    db.commit()
    request.session["session_version"] = version
    request.session["native_verified"] = True
    return "/account/security"


def render(request, name, **context):
    return core().templates.TemplateResponse(request, name, {
        "csrf_token": csrf_token(request), **context,
    }, headers=HEADERS)


def api_result(payload):
    return JSONResponse(payload, headers=HEADERS)


def factor_label(value):
    if isinstance(value, str) and 0 < len(value.strip()) <= 80:
        return value.strip()
    raise WebFormError("Enter a name of up to 80 characters.", field="name")


def require_origin(db):
    configured = origin_for(db)
    if not configured:
        raise WebFormError("Configure an HTTPS Public Base URL to use native authentication.", status_code=403)
    return configured


def security_page(request, db, user, pending=None, **extra):
    factors = auth_factors(db, user.id)
    profile = db.get(NativeAuthProfile, user.id)
    return render(request, "native_security.html",
                  current_user=None if pending else user, enrollment_only=pending is not None,
                  factors=factors, allowed=bool(origin_for(db)), recent=bool(pending or recent_auth(request)),
                  local_enabled=local_allowed(db, user),
                  required=policy_applies(db, user, after_grace=False),
                  preferred_method=profile.preferred_method if profile else "code", **extra)


@router.get("/account/security")
def account_security(request: Request, db=Depends(get_db)):
    user = core().current_user(request, db)
    if user is not None:
        return security_page(request, db, user)
    try:
        user, pending = pending_actor(request, db, "enroll")
    except WebFormError:
        return RedirectResponse("/login?return_to=/account/security", status_code=303, headers=HEADERS)
    return security_page(request, db, user, pending)


def matching_totp_step(secret, code):
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    current = int(time.time()) // 30
    otp = pyotp.TOTP(secret)
    return next((step for step in (current, current - 1, current + 1)
                 if hmac.compare_digest(otp.generate_otp(step), code)), None)


@router.post("/account/security/totp/start")
def start_totp(request: Request, csrf: str = Form(""), name: str = Form(""), db=Depends(get_db)):
    require_csrf(request, csrf)
    require_origin(db)
    user, pending = require_security_actor(request, db, enrollment=True)
    rate_limit(request, "enroll", user)
    label = factor_label(name)
    secret = pyotp.random_base32()
    new_challenge(request, db, "native_totp", user, label=label, secret=encrypt_secret(secret, core().SESSION_SECRET))
    uri = pyotp.TOTP(secret).provisioning_uri(
        name=user.display_name, issuer_name=core().app_setting(db, "instance_name", "Puzzary"),
    )
    image = BytesIO()
    qrcode.make(uri, image_factory=SvgPathImage).save(image)
    return security_page(request, db, user, pending, totp_secret=secret,
                         totp_qr=b64encode(image.getvalue()).decode("ascii"))


@router.post("/account/security/totp/confirm")
def confirm_totp(request: Request, csrf: str = Form(""), code: str = Form(""), db=Depends(get_db)):
    require_csrf(request, csrf)
    require_origin(db)
    user, pending = require_security_actor(request, db, enrollment=True)
    rate_limit(request, "enroll-confirm", user)
    challenge = session_challenge(request, db, "native_totp")
    if challenge.user_id != user.id or challenge.data["version"] != (user.session_version or 1):
        raise WebFormError("Restart authenticator setup.", status_code=403)
    try:
        secret = decrypt_secret(challenge.data["secret"], core().SESSION_SECRET)
    except OIDCError:
        raise WebFormError("Restart authenticator setup.", status_code=403) from None
    step = matching_totp_step(secret, code.strip())
    if step is None:
        raise WebFormError("The code did not match. Enter the current code from your app.", field="code")
    owner, data = consume_challenge(request, db, "native_totp")
    user = check_version(db, owner, data["version"])
    db.add(NativeAuthenticator(
        id=secrets.token_hex(16), user_id=user.id, kind="totp", name=data["label"],
        totp_encrypted=data["secret"], totp_step=step, created_at=now(),
    ))
    audit(db, user, "user", user.id, "native_auth.enrolled", {}, {"method": "totp"})
    return RedirectResponse(factor_changed(request, db, user, pending), status_code=303, headers=HEADERS)


@router.post("/account/security/remove")
def remove_factor(request: Request, csrf: str = Form(""), factor_id: str = Form(""), db=Depends(get_db)):
    require_csrf(request, csrf)
    user, _ = require_security_actor(request, db)
    user = check_version(db, user.id, user.session_version or 1)
    factor = db.get(NativeAuthenticator, factor_id)
    if factor is None or factor.user_id != user.id:
        raise HTTPException(404, "Authenticator not found.")
    if len(auth_factors(db, user.id)) == 1:
        if policy_applies(db, user, after_grace=False):
            raise WebFormError("Add a replacement authenticator before removing the last required one.")
        db.execute(delete(NativeRecoveryCode).where(NativeRecoveryCode.user_id == user.id))
    db.delete(factor)
    audit(db, user, "user", user.id, "native_auth.removed", {}, {"method": factor.kind})
    return RedirectResponse(factor_changed(request, db, user, None), status_code=303, headers=HEADERS)


def recovery_code_hash(code):
    cleaned = re.sub(r"[-\s]", "", code).upper()
    return core().hash_secret(cleaned) if re.fullmatch(r"[0-9A-F]{20}", cleaned) else None


@router.post("/account/security/recovery-codes")
def regenerate_codes(request: Request, csrf: str = Form(""), db=Depends(get_db)):
    require_csrf(request, csrf)
    user, _ = require_security_actor(request, db)
    user = check_version(db, user.id, user.session_version or 1)
    if not auth_factors(db, user.id):
        raise WebFormError("Add an authenticator before generating recovery codes.")
    db.execute(delete(NativeRecoveryCode).where(NativeRecoveryCode.user_id == user.id))
    codes = []
    for _ in range(10):
        code = secrets.token_hex(10).upper()
        codes.append("-".join(code[i:i + 4] for i in range(0, len(code), 4)))
        db.add(NativeRecoveryCode(user_id=user.id, code_hash=recovery_code_hash(code)))
    audit(db, user, "user", user.id, "native_auth.recovery_codes_regenerated", {}, {})
    db.commit()
    return security_page(request, db, user, codes=codes)


@router.get("/login/verify")
def verification_page(request: Request, db=Depends(get_db)):
    try:
        user, _ = pending_actor(request, db, "verify")
    except WebFormError:
        return RedirectResponse("/login", status_code=303, headers=HEADERS)
    origin = origin_for(db)
    profile = db.get(NativeAuthProfile, user.id)
    return render(request, "native_verify.html",
                  security_key=bool(origin and any(f.credential_id and f.rp_id == origin[1]
                                                   for f in auth_factors(db, user.id))),
                  key_first=bool(profile and profile.preferred_method == "key"))


@router.post("/account/security/preferences")
def save_preferences(request: Request, csrf: str = Form(""), method: str = Form("code"), db=Depends(get_db)):
    require_csrf(request, csrf)
    user, _ = require_security_actor(request, db)
    if method not in {"code", "key"}:
        raise WebFormError("Choose an available sign-in method.", field="method")
    user = check_version(db, user.id, user.session_version or 1)
    auth_profile(db, user).preferred_method = method
    db.commit()
    return RedirectResponse("/account/security?message=Preference%20saved.", status_code=303, headers=HEADERS)


@router.post("/login/verify")
def verify_code(request: Request, csrf: str = Form(""), code: str = Form(""), db=Depends(get_db)):
    require_csrf(request, csrf)
    user, pending = pending_actor(request, db, "verify")
    rate_limit(request, "verify", user)
    user = check_version(db, user.id, pending.data["version"])
    valid = False
    code_hash = recovery_code_hash(code)
    if code_hash:
        result = db.execute(delete(NativeRecoveryCode).where(
            NativeRecoveryCode.user_id == user.id, NativeRecoveryCode.code_hash == code_hash,
        ))
        valid = result.rowcount == 1
    elif re.fullmatch(r"[0-9]{6}", code.strip()):
        for factor in auth_factors(db, user.id):
            if factor.kind != "totp":
                continue
            try:
                secret = decrypt_secret(factor.totp_encrypted, core().SESSION_SECRET)
            except OIDCError:
                continue
            step = matching_totp_step(secret, code.strip())
            if step is not None and (factor.totp_step is None or step > factor.totp_step):
                factor.totp_step = step
                factor.last_used_at = now()
                valid = True
                break
    if not valid:
        raise WebFormError("That code is invalid or has already been used.", field="code")
    if code_hash:
        audit(db, user, "user", user.id, "native_auth.recovery_code_used", {}, {})
    return RedirectResponse(finish_pending(request, db, user, pending), status_code=303, headers=HEADERS)


def web_credential(payload):
    credential = payload.get("credential")
    try:
        encoded = credential["response"]["clientDataJSON"]
        if len(encoded) > 16_384 or json.loads(base64url_to_bytes(encoded)).get("crossOrigin"):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise WebFormError("The authenticator response is invalid.") from None
    return credential


@router.post("/account/security/webauthn/options")
def registration_options(request: Request, payload: dict, db=Depends(get_db)):
    require_csrf(request, payload.get("csrf"))
    origin, rp_id = require_origin(db)
    user, _ = require_security_actor(request, db, enrollment=True)
    rate_limit(request, "enroll", user)
    name = factor_label(payload.get("name"))
    user = check_version(db, user.id, user.session_version or 1)
    profile = auth_profile(db, user)
    security_key = payload.get("kind") == "security_key"
    options = generate_registration_options(
        rp_id=rp_id, rp_name=core().app_setting(db, "instance_name", "Puzzary"), user_name=user.display_name,
        user_id=base64url_to_bytes(profile.user_handle),
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.CROSS_PLATFORM if security_key else None,
            resident_key=ResidentKeyRequirement.DISCOURAGED if security_key else ResidentKeyRequirement.REQUIRED,
            require_resident_key=not security_key,
            user_verification=UserVerificationRequirement.PREFERRED if security_key else UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(f.credential_id))
                             for f in auth_factors(db, user.id) if f.credential_id and f.rp_id == rp_id],
    )
    new_challenge(request, db, "native_registration", user, challenge=bytes_to_base64url(options.challenge),
                  origin=origin, rp_id=rp_id, name=name, kind="security_key" if security_key else "passkey")
    return api_result(json.loads(options_to_json(options)))


@router.post("/account/security/webauthn/confirm")
def registration_confirm(request: Request, payload: dict, db=Depends(get_db)):
    require_csrf(request, payload.get("csrf"))
    origin, rp_id = require_origin(db)
    user, pending = require_security_actor(request, db, enrollment=True)
    rate_limit(request, "enroll-confirm", user)
    owner, data = consume_challenge(request, db, "native_registration")
    if owner != user.id or (origin, rp_id) != (data["origin"], data["rp_id"]):
        raise WebFormError("Restart authenticator setup.", status_code=403)
    user = check_version(db, owner, data["version"])
    try:
        result = verify_registration_response(
            credential=web_credential(payload), expected_challenge=base64url_to_bytes(data["challenge"]),
            expected_rp_id=rp_id, expected_origin=origin, require_user_verification=data["kind"] == "passkey",
        )
    except (WebAuthnException, ValueError, TypeError):
        raise WebFormError("The authenticator could not be registered. Start setup again.") from None
    db.add(NativeAuthenticator(
        id=secrets.token_hex(16), user_id=user.id, kind=data["kind"], name=data["name"],
        rp_id=rp_id, credential_id=bytes_to_base64url(result.credential_id),
        public_key=bytes_to_base64url(result.credential_public_key), sign_count=result.sign_count, created_at=now(),
    ))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise WebFormError("This authenticator is already registered.", status_code=409) from None
    audit(db, user, "user", user.id, "native_auth.enrolled", {}, {"method": data["kind"]})
    return api_result({"location": factor_changed(request, db, user, pending)})


@router.post("/login/webauthn/options")
def authentication_options(request: Request, payload: dict, db=Depends(get_db)):
    require_csrf(request, payload.get("csrf"))
    origin, rp_id = require_origin(db)
    second_factor = payload.get("second_factor") is True
    user, pending = pending_actor(request, db, "verify") if second_factor else (None, None)
    rate_limit(request, "passkey", user)
    descriptors = None
    if user is not None:
        descriptors = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(f.credential_id))
                       for f in auth_factors(db, user.id) if f.credential_id and f.rp_id == rp_id]
        if not descriptors:
            raise WebFormError("No compatible security key is registered for this site.")
    options = generate_authentication_options(
        rp_id=rp_id, allow_credentials=descriptors,
        user_verification=UserVerificationRequirement.PREFERRED if second_factor else UserVerificationRequirement.REQUIRED,
    )
    new_challenge(request, db, "native_assertion", user, challenge=bytes_to_base64url(options.challenge),
                  origin=origin, rp_id=rp_id, pending_id=pending.id if pending else None,
                  target=core().safe_return_to(str(payload.get("return_to", ""))))
    return api_result(json.loads(options_to_json(options)))


@router.post("/login/webauthn/confirm")
def authentication_confirm(request: Request, payload: dict, db=Depends(get_db)):
    require_csrf(request, payload.get("csrf"))
    origin, rp_id = require_origin(db)
    actor_id, data = consume_challenge(request, db, "native_assertion")
    rate_limit(request, "passkey-confirm")
    invalid = WebFormError("This authenticator could not sign in.", status_code=403)
    if (origin, rp_id) != (data["origin"], data["rp_id"]):
        raise invalid
    credential = web_credential(payload)
    credential_id = credential.get("id")
    if not isinstance(credential_id, str) or len(credential_id) > 1400:
        raise invalid
    factor = db.scalar(select(NativeAuthenticator).where(NativeAuthenticator.credential_id == credential_id))
    if factor is None:
        raise invalid
    user = locked_user(db, factor.user_id)
    if not local_allowed(db, user):
        raise invalid
    factor = db.scalar(select(NativeAuthenticator).where(NativeAuthenticator.id == factor.id)
                       .execution_options(populate_existing=True))
    if factor is None or factor.rp_id != rp_id or (actor_id is None and factor.kind != "passkey"):
        raise invalid
    pending = None
    if actor_id is not None:
        pending_user, pending = pending_actor(request, db, "verify")
        if actor_id != user.id or pending_user.id != user.id or pending.id != data["pending_id"]:
            raise invalid
        if (user.session_version or 1) != data["version"]:
            raise invalid
    else:
        profile = db.get(NativeAuthProfile, user.id)
        if profile is None or credential["response"].get("userHandle") != profile.user_handle:
            raise invalid
    try:
        result = verify_authentication_response(
            credential=credential, expected_challenge=base64url_to_bytes(data["challenge"]),
            expected_rp_id=rp_id, expected_origin=origin, credential_public_key=base64url_to_bytes(factor.public_key),
            credential_current_sign_count=factor.sign_count, require_user_verification=actor_id is None,
        )
    except (WebAuthnException, ValueError, TypeError):
        raise invalid from None
    factor.sign_count = result.new_sign_count
    factor.last_used_at = now()
    if pending is not None:
        location = finish_pending(request, db, user, pending)
    else:
        location = start_full_session(request, db, user, data["target"], verified=True)
    return api_result({"location": location})


@router.get("/admin/settings/native-auth")
def native_policy_page(request: Request, db=Depends(get_db)):
    actor = core().require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require(actor, "settings.manage")
    return render(request, "native_policy.html", current_user=actor, policy=get_policy(db),
                  roles=list(db.scalars(select(PermissionRole).order_by(PermissionRole.name))),
                  recent=recent_auth(request), available=bool(origin_for(db)))


@router.post("/admin/settings/native-auth")
def update_native_policy(request: Request, csrf: str = Form(""), mode: str = Form("optional"),
                         roles: list[int] = Form(default=[]), grace_days: int = Form(7), db=Depends(get_db)):
    require_csrf(request, csrf)
    actor = core().require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require(actor, "settings.manage")
    if not recent_auth(request):
        raise WebFormError("Sign in locally again before changing the MFA policy.", status_code=403)
    if mode not in {"optional", "all", "roles"} or not 0 <= grace_days <= 90:
        raise WebFormError("Choose a policy and an enrollment grace period of 0 to 90 days.")
    if mode != "optional":
        require_origin(db)
    selected = sorted(set(roles)) if mode == "roles" else []
    if mode == "roles" and (not selected or any(db.get(PermissionRole, role) is None for role in selected)):
        raise WebFormError("Select one or more existing roles.", field="roles")
    previous = get_policy(db)
    if previous.get("mode") == mode and previous.get("roles") == selected and previous.get("grace_days") == grace_days:
        return RedirectResponse("/admin/settings/native-auth?message=Policy%20saved.", status_code=303, headers=HEADERS)
    policy = {"mode": mode, "roles": selected, "grace_days": grace_days,
              "enforce_at": (now() + timedelta(days=grace_days)).isoformat() if mode != "optional" else ""}
    core().set_app_setting(db, POLICY_KEY, json.dumps(policy))
    audit(db, actor, "settings", "native_auth", "native_auth.policy_updated", previous, policy)
    db.commit()
    return RedirectResponse("/admin/settings/native-auth?message=Policy%20saved.", status_code=303, headers=HEADERS)


@router.post("/admin/users/{user_id}/native-recovery")
def admin_native_recovery(user_id: int, request: Request, csrf: str = Form(""),
                          confirmed: bool = Form(False), db=Depends(get_db)):
    require_csrf(request, csrf)
    actor = core().require_admin_user(request, db)
    if isinstance(actor, RedirectResponse):
        return actor
    require(actor, "users.reset")
    require(actor, "roles.manage")
    require_origin(db)
    if not recent_auth(request):
        raise WebFormError("Sign in locally again before starting administrative recovery.", status_code=403)
    if not confirmed:
        raise WebFormError("Confirm that this user must set up new authenticators.")
    if user_id == actor.id:
        raise WebFormError("Use your account security settings to manage your own authenticators.")
    user = locked_user(db, user_id)
    if not local_allowed(db, user) or not user.password_hash:
        raise HTTPException(404, "An active local account is required.")
    if not auth_factors(db, user.id):
        raise WebFormError("This account has no native authenticators to replace.")
    clear_credentials(db, user)
    auth_profile(db, user).reenroll_required = True
    user.session_version = (user.session_version or 1) + 1
    audit(db, actor, "user", user.id, "native_auth.admin_recovery", {}, {"enrollment_required": True})
    db.commit()
    return RedirectResponse(f"/admin/users/{user.id}?tab=security&message=New%20authenticator%20setup%20required.",
                            status_code=303, headers=HEADERS)
