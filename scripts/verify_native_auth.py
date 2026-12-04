"""Exercise local sign-in with Chromium virtual FIDO2 authenticators and isolated accounts."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from qa_runtime import qa_directory


root = qa_directory("native-auth")
database = root / "native-auth.sqlite"
database.unlink(missing_ok=True)
base = "http://localhost:8834"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{database.as_posix()}",
    "APP_BASE_URL": base,
    "SESSION_SECRET": "isolated-native-auth-test",
    "UPLOAD_DIR": str(root / "uploads"),
})

import pyotp
from playwright.sync_api import Error, expect, sync_playwright
from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.main import hash_password, issue_api_token, set_app_setting
from app.models import NativeAuthChallenge, NativeAuthenticator, NativeRecoveryCode, PermissionAudit, PermissionRole, User
from app.native_auth import get_policy, recovery_code_hash


PASSWORD = "Local-Password-123"
PLAYER = "Factor tester"
NEW_USER = "Required tester"
ADMIN = "Recovery administrator"


def seed():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        role = PermissionRole(name="MFA test role", permissions=["library.view"])
        player = User(display_name=PLAYER, password_hash=hash_password(PASSWORD), is_active=True,
                      permissions_initialized=True, roles=[role])
        required = User(display_name=NEW_USER, password_hash=hash_password(PASSWORD), is_active=True,
                        permissions_initialized=True, roles=[role])
        admin = User(display_name=ADMIN, password_hash=hash_password(PASSWORD), is_admin=True, is_active=True)
        db.add_all([admin, player, required])
        db.flush()
        token = issue_api_token(db, admin)
        identifiers = player.id, required.id, role.id
        db.commit()
        return (*identifiers, token)


def password_login(page, name, target="/library"):
    page.goto("/login")
    page.get_by_label("Username or email").fill(name)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Log in", exact=True).click()
    page.wait_for_url(f"**{target}")


def logout(page):
    assert page.request.post("/logout", max_redirects=0).status == 303


def setup_totp(page, destination="/account/security"):
    page.get_by_label("Authenticator app name").fill("Phone codes")
    page.get_by_role("button", name="Set up an authenticator app").click()
    expect(page.get_by_alt_text("Authenticator app setup QR code")).to_be_visible()
    secret = page.get_by_label("Manual setup key").input_value()
    # Confirm with the previous step so the new code can be used immediately.
    page.get_by_label("Current code").fill(pyotp.TOTP(secret).generate_otp(int(time.time()) // 30 - 1))
    page.get_by_role("button", name="Confirm authenticator").click()
    page.wait_for_url(f"**{destination}")
    return secret


def verify_code(page, code):
    page.get_by_label("Authenticator or recovery code").fill(code)
    page.get_by_role("button", name="Verify", exact=True).click()


def add_virtual_device(cdp, transport, resident):
    return cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": transport, "hasResidentKey": resident,
        "hasUserVerification": resident, "isUserVerified": resident, "automaticPresenceSimulation": True,
    }})["authenticatorId"]


def rejected_assertion(page, tamper):
    endpoint = "/login/webauthn/confirm"

    def replace(route):
        payload = route.request.post_data_json
        client_data = payload["credential"]["response"]["clientDataJSON"]
        decoded = json.loads(base64.urlsafe_b64decode(client_data + "==="))
        decoded.update(tamper)
        payload["credential"]["response"]["clientDataJSON"] = base64.urlsafe_b64encode(
            json.dumps(decoded).encode()).decode().rstrip("=")
        route.continue_(post_data=json.dumps(payload))

    page.route(f"**{endpoint}", replace)
    with page.expect_response(f"**{endpoint}") as response:
        page.get_by_role("button", name="Sign in with a passkey").click()
    assert response.value.status == 403
    page.unroute(f"**{endpoint}", replace)


def browser_checks(browser, player_id, required_id, role_id, token):
    context = browser.new_context(base_url=base, viewport={"width": 390, "height": 844})
    page = context.new_page()
    cdp = context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    platform = add_virtual_device(cdp, "internal", resident=True)
    password_login(page, PLAYER)
    page.goto("/account/security")
    page.get_by_label("Authenticator name", exact=True).fill("Platform passkey")
    page.get_by_role("button", name="Add passkey or security key").click()
    expect(page.get_by_text("Platform passkey", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    logout(page)
    page.goto("/login")
    rejected_assertion(page, {"origin": "https://wrong-origin.invalid"})
    rejected_assertion(page, {"challenge": "incorrect"})
    with page.expect_response("**/login/webauthn/confirm") as response:
        page.get_by_role("button", name="Sign in with a passkey").click()
    assert response.value.ok
    assertion = response.value.request.post_data_json
    page.wait_for_url("**/library")
    # A fresh CSRF value makes the retry reach the expired/single-use challenge check.
    page.goto("/login")
    assertion["csrf"] = page.locator("[data-native-webauthn]").get_attribute("data-csrf")
    assert page.request.post("/login/webauthn/confirm", data=assertion).status == 403
    assert page.request.post("/login/webauthn/options", data={"csrf": "invalid"}).status == 403

    cdp.send("WebAuthn.removeVirtualAuthenticator", {"authenticatorId": platform})
    add_virtual_device(cdp, "usb", resident=False)
    page.goto("/account/security")
    page.get_by_label("Authenticator name", exact=True).fill("USB key")
    page.get_by_label("Sign-in method").select_option("security_key")
    page.get_by_role("button", name="Add passkey or security key").click()
    expect(page.get_by_text("USB key", exact=True)).to_be_visible()
    secret = setup_totp(page)
    expect(page.get_by_text("Phone codes", exact=True)).to_be_visible()
    with SessionLocal() as db:
        factor = db.scalar(select(NativeAuthenticator).where(NativeAuthenticator.kind == "totp"))
        assert factor.totp_encrypted and secret not in factor.totp_encrypted

    page.get_by_label("Show first after entering a password").select_option("key")
    page.get_by_role("button", name="Save preference").click()
    expect(page.get_by_role("status")).to_contain_text("Preference saved")
    page.get_by_role("button", name="Generate new recovery codes").click()
    expect(page.locator("li code")).to_have_count(10)
    retired_code = page.locator("li code").first.inner_text()
    page.get_by_role("button", name="Generate new recovery codes").click()
    code = page.locator("li code").first.inner_text()
    with SessionLocal() as db:
        assert db.get(NativeRecoveryCode, (player_id, recovery_code_hash(code)))
        assert not db.get(NativeRecoveryCode, (player_id, recovery_code_hash(retired_code)))
    logout(page)
    password_login(page, PLAYER, "/login/verify")
    assert page.request.get("/library", max_redirects=0).status == 303
    assert page.request.get("/account/security", max_redirects=0).status == 303
    button = page.get_by_role("button", name="Use a security key or passkey")
    assert button.evaluate("(button) => button.compareDocumentPosition(document.querySelector('input[name=code]')) & 4")
    button.click()
    page.wait_for_url("**/library")

    logout(page)
    password_login(page, PLAYER, "/login/verify")
    totp = pyotp.TOTP(secret).now()
    verify_code(page, totp)
    page.wait_for_url("**/library")
    logout(page)
    password_login(page, PLAYER, "/login/verify")
    for invalid in (totp, retired_code):
        verify_code(page, invalid)
        expect(page.get_by_role("alert")).to_contain_text("invalid or has already been used")
    verify_code(page, code)
    page.wait_for_url("**/library")
    page.goto("/account/security")
    page.get_by_role("button", name="Remove USB key").click()
    expect(page.get_by_text("USB key", exact=True)).to_have_count(0)
    logout(page)
    password_login(page, PLAYER, "/login/verify")
    verify_code(page, code)
    expect(page.get_by_role("alert")).to_contain_text("invalid or has already been used")

    # Expired challenges cannot finish signing in.
    with SessionLocal() as db:
        challenge = db.scalar(select(NativeAuthChallenge).where(
            NativeAuthChallenge.purpose == "native_pending", NativeAuthChallenge.user_id == player_id))
        challenge.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    page.goto("/login/verify")
    page.wait_for_url("**/login")

    admin = browser.new_page(base_url=base)
    admin.set_default_timeout(8000)
    password_login(admin, ADMIN)
    policy_page = admin.goto("/admin/settings/native-auth")
    assert policy_page.ok, (policy_page.status, admin.locator("h1").all_text_contents())
    admin.get_by_label("Policy", exact=True).select_option("roles")
    admin.locator(f'input[name="roles"][value="{role_id}"]').check()
    admin.get_by_role("button", name="Save MFA policy").click()
    expect(admin.get_by_role("status")).to_contain_text("Policy saved")
    candidate = browser.new_page(base_url=base)
    password_login(candidate, NEW_USER)
    with SessionLocal() as db:
        policy = get_policy(db)
        policy["enforce_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        set_app_setting(db, "native_auth_policy", json.dumps(policy))
        db.commit()
    assert candidate.request.get("/library", max_redirects=0).status == 303
    password_login(candidate, NEW_USER, "/account/security")
    assert candidate.request.get("/library", max_redirects=0).status == 303
    setup_totp(candidate, "/library")
    candidate.goto("/account/security")
    expect(candidate.get_by_text("Add a replacement before removing your last required authenticator.")).to_be_visible()
    with SessionLocal() as db:
        factor_id = db.scalar(select(NativeAuthenticator.id).where(NativeAuthenticator.user_id == required_id))
    csrf = candidate.locator('input[name="csrf"]').first.input_value()
    assert candidate.request.post("/account/security/remove", form={"csrf": csrf, "factor_id": factor_id}).status == 422

    # Password setup links also stop at MFA for an existing enrolled account.
    reset = admin.request.post(f"/admin/users/{player_id}/reset-password", max_redirects=0)
    assert reset.status == 303
    token_value = parse_qs(urlsplit(reset.headers["location"]).fragment)["setup_token"][0]
    setup = page.request.post("/password/setup", form={
        "token": token_value, "password": PASSWORD, "confirm_password": PASSWORD,
    }, max_redirects=0)
    assert setup.status == 303 and setup.headers["location"] == "/login/verify"
    assert page.request.get("/library", max_redirects=0).status == 303

    admin.goto(f"/admin/users/{player_id}?tab=security")
    admin.get_by_text("Replace native authenticators", exact=True).click()
    recovery = admin.locator('form[action$="/native-recovery"]')
    recovery.locator('input[name="confirmed"]').check()
    admin.once("dialog", lambda dialog: dialog.accept())
    with admin.expect_response(f"**/admin/users/{player_id}/native-recovery") as response:
        recovery.get_by_role("button").click()
    assert response.value.ok, (response.value.status, response.value.text())
    admin.wait_for_url(lambda url: "/admin/users/" in url and "message=" in url)
    with SessionLocal() as db:
        assert not db.scalar(select(NativeAuthenticator.id).where(NativeAuthenticator.user_id == player_id))
        assert db.scalar(select(PermissionAudit.id).where(PermissionAudit.action == "native_auth.admin_recovery"))
    password_login(page, PLAYER, "/account/security")
    assert page.request.get("/library", max_redirects=0).status == 303
    admin.goto("/admin/settings/native-auth")
    admin.get_by_label("Policy", exact=True).select_option("all")
    admin.get_by_label("Enrollment grace period in days").fill("0")
    with admin.expect_response("**/admin/settings/native-auth") as result:
        admin.get_by_role("button", name="Save MFA policy").click()
    assert result.value.ok
    assert admin.request.get("/library", max_redirects=0).status == 303
    bearer = browser.new_context(
        base_url=base, extra_http_headers={"Authorization": f"Bearer {token}"},
    )
    assert bearer.request.get("/api/account/stats").ok


def main():
    player_id, required_id, role_id, token = seed()
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                               "--host", "127.0.0.1", "--port", "8834", "--no-access-log"],
                              stdout=subprocess.DEVNULL)
    try:
        with sync_playwright() as playwright:
            api = playwright.request.new_context(base_url=base, timeout=1000)
            for _ in range(120):
                try:
                    if api.get("/health").ok:
                        break
                except Error:
                    pass
                time.sleep(0.1)
            else:
                raise AssertionError("Native authentication test server did not start")
            browser_checks(playwright.chromium.launch(), player_id, required_id, role_id, token)
    finally:
        server.terminate()
        server.wait(timeout=10)
    print("Passkey, FIDO2 key, TOTP, replay, recovery, role policy, and session boundaries passed.")


if __name__ == "__main__":
    main()
