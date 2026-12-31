"""First-run setup wizard, resume, classification, and authorization checks."""
from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


QA_ROOT = Path(tempfile.gettempdir()) / "puzzary-setup-wizard-qa"
QA_DB = QA_ROOT / "setup.sqlite"
if QA_ROOT.exists():
    shutil.rmtree(QA_ROOT)
QA_ROOT.mkdir(parents=True)

PORT = 8910
SMTP_PORT = 8911
BASE = f"http://127.0.0.1:{PORT}"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{QA_DB.as_posix()}",
    "SESSION_SECRET": "isolated-setup-wizard-secret",
    "UPLOAD_DIR": str(QA_ROOT / "data" / "uploads"),
    "APP_BASE_URL": BASE,
    "PUZZARY_HOST": "127.0.0.1",
    "PUZZARY_PORT": str(PORT),
})

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base, SessionLocal, engine
from app.main import hash_password, initialize_setup_state, normalized_identity
from app.models import AppSetting, OIDCProvider, PermissionAudit, PermissionRole, User
from app.permissions import initialize_permissions


MESSAGES: list[str] = []


class SMTPHandler(socketserver.StreamRequestHandler):
    def reply(self, line: bytes) -> None:
        self.wfile.write(line + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        self.reply(b"220 setup.test ESMTP")
        while line := self.rfile.readline():
            command = line.decode("utf-8", "replace").strip().upper()
            if command.startswith("EHLO"):
                self.reply(b"250 setup.test")
            elif command == "DATA":
                self.reply(b"354 End data")
                content = []
                while True:
                    data = self.rfile.readline()
                    if data in {b".\r\n", b".\n", b""}:
                        break
                    content.append(data)
                MESSAGES.append(b"".join(content).decode("utf-8", "replace"))
                self.reply(b"250 Accepted")
            elif command == "QUIT":
                self.reply(b"221 Bye")
                return
            else:
                self.reply(b"250 OK")


class SMTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_server():
    process = subprocess.Popen(
        [sys.executable, "-m", "app.server"],
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(150):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as response:
                if response.status == 200:
                    return process
        except Exception:
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("Setup wizard QA server did not become ready")


def stop_server(process) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def submit_setup_token(token: str) -> str:
    body = urllib.parse.urlencode({
        "token": token,
        "password": "Wizard-admin-2026!",
        "confirm_password": "Wizard-admin-2026!",
    }).encode()
    request = urllib.request.Request(BASE + "/password/setup", data=body, method="POST")
    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(request, timeout=15)
        raise AssertionError("Password setup unexpectedly did not redirect")
    except urllib.error.HTTPError as response:
        assert response.code == 303
        return response.headers["Location"]


def form_token(text: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert match, text[:1000]
    return match.group(1)


Base.metadata.drop_all(engine)
Base.metadata.create_all(engine)
smtp = SMTPServer(("127.0.0.1", SMTP_PORT), SMTPHandler)
threading.Thread(target=smtp.serve_forever, daemon=True).start()
server = start_server()

try:
    delivery = (QA_ROOT / "data" / "bootstrap-admin-setup.txt").read_text(encoding="utf-8")
    token = re.search(r"Setup link: .*#token=([^\s]+)", delivery).group(1)

    # The console-delivered token is the only claim path, and simultaneous use succeeds once.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        locations = list(pool.map(submit_setup_token, [token, token]))
    assert locations.count("/setup") == 1
    assert sum(location.startswith("/password/setup?error=") for location in locations) == 1
    assert not (QA_ROOT / "data" / "bootstrap-admin-setup.txt").exists()

    with sync_playwright() as playwright:
        request = playwright.request.new_context(base_url=BASE)
        login = request.post("/login", form={
            "username": "admin", "password": "Wizard-admin-2026!",
        }, max_redirects=0)
        assert login.status == 303 and login.headers["location"] == "/setup"

        welcome = request.get("/setup")
        assert welcome.ok and "First-run setup" in welcome.text()
        assert "ownership proof" in welcome.text()
        assert request.post("/setup/welcome", form={"csrf_token": "wrong"}).status == 403
        csrf = form_token(welcome.text())
        next_step = request.post("/setup/welcome", form={"csrf_token": csrf}, max_redirects=0)
        assert next_step.status == 303 and "step=instance" in next_step.headers["location"]

        instance = request.get("/setup?step=instance")
        csrf = form_token(instance.text())
        invalid = request.post("/setup/instance", form={
            "csrf_token": csrf,
            "instance_name": "QA Puzzary",
            "public_base_url": BASE,
            "instance_timezone": "Not/A-Timezone",
            "instance_language": "en",
        })
        assert invalid.status == 400 and "valid IANA timezone" in invalid.text()
        csrf = form_token(invalid.text())
        saved = request.post("/setup/instance", form={
            "csrf_token": csrf,
            "instance_name": "QA Puzzary",
            "public_base_url": BASE,
            "instance_timezone": "UTC",
            "instance_language": "en",
        }, max_redirects=0)
        assert saved.status == 303 and "step=authentication" in saved.headers["location"]

        # Progress survives an application restart and no secret is stored in the browser.
        stop_server(server)
        server = start_server()
        resumed = request.get("/setup")
        assert resumed.ok and "Account sign-in" in resumed.text()
        csrf = form_token(resumed.text())
        provider_saved = request.post("/setup/authentication", form={
            "csrf_token": csrf,
            "action": "save_provider",
            "login_mode": "local",
            "provider_display_name": "QA Authentik",
            "provider_issuer_url": "https://identity.example.test/application/o/puzzary/",
            "provider_client_id": "qa-client",
            "provider_client_secret": "provider-secret-value",
            "provider_scopes": "openid profile email",
            "provider_provisioning_mode": "link_only",
        }, max_redirects=0)
        assert provider_saved.status == 303 and "Provider+draft+saved" in provider_saved.headers["location"]
        with SessionLocal() as db:
            provider = db.scalar(select(OIDCProvider).where(OIDCProvider.display_name == "QA Authentik"))
            assert provider and not provider.enabled
            assert provider.client_secret_encrypted and "provider-secret-value" not in provider.client_secret_encrypted
        resumed = request.get("/setup?step=authentication")
        assert "provider-secret-value" not in resumed.text()
        csrf = form_token(resumed.text())
        auth = request.post("/setup/authentication", form={
            "csrf_token": csrf, "login_mode": "local",
        }, max_redirects=0)
        assert auth.status == 303 and "step=registration" in auth.headers["location"]

        registration = request.get("/setup?step=registration")
        csrf = form_token(registration.text())
        role_match = re.search(r'name="public_registration_role_id"[^>]*>.*?<option value="(\d+)"', registration.text(), re.S)
        assert role_match
        email_test = request.post("/setup/registration", form={
            "csrf_token": csrf,
            "action": "test_email",
            "public_registration_enabled": "off",
            "public_registration_verification_required": "off",
            "public_registration_role_id": role_match.group(1),
            "public_registration_verification_hours": "24",
            "registration_smtp_host": "127.0.0.1",
            "registration_smtp_port": str(SMTP_PORT),
            "registration_smtp_security": "none",
            "registration_smtp_username": "",
            "registration_smtp_password": "smtp-setup-secret",
            "registration_smtp_from": "puzzary@example.test",
            "test_email": "admin@example.test",
        }, max_redirects=0)
        assert email_test.status == 303 and "Test+email+sent" in email_test.headers["location"]
        assert MESSAGES and "Puzzary successfully connected" in MESSAGES[-1]
        with SessionLocal() as db:
            encrypted = db.get(AppSetting, "registration_smtp_password_encrypted").value
            assert encrypted and "smtp-setup-secret" not in encrypted
        registration = request.get("/setup?step=registration")
        csrf = form_token(registration.text())
        registration_saved = request.post("/setup/registration", form={
            "csrf_token": csrf,
            "public_registration_enabled": "off",
            "public_registration_verification_required": "off",
            "public_registration_role_id": role_match.group(1),
            "public_registration_verification_hours": "24",
            "registration_smtp_host": "127.0.0.1",
            "registration_smtp_port": str(SMTP_PORT),
            "registration_smtp_security": "none",
            "registration_smtp_username": "",
            "registration_smtp_password": "",
            "registration_smtp_from": "puzzary@example.test",
        }, max_redirects=0)
        assert registration_saved.status == 303 and "step=modules" in registration_saved.headers["location"]

        modules = request.get("/setup?step=modules")
        assert modules.ok and "Puzzle modules and content" in modules.text()
        assert 'name="demo_enabled"' in modules.text()
        csrf = form_token(modules.text())
        review_redirect = request.post("/setup/modules", form={
            "csrf_token": csrf, "demo_config_form": "true", "demo_enabled": "true",
        }, max_redirects=0)
        assert "Try Demo" not in request.get("/login").text()
        assert review_redirect.status == 303 and "step=review" in review_redirect.headers["location"]

        review = request.get("/setup?step=review")
        csrf = form_token(review.text())
        finished = request.post("/setup/review", form={"csrf_token": csrf}, max_redirects=0)
        assert finished.status == 303 and finished.headers["location"].startswith("/admin")
        assert request.get("/setup", max_redirects=0).headers["location"] == "/admin"
        checklist = request.get("/admin/setup?step=welcome")
        assert checklist.ok and "Administrator checklist" in checklist.text()
        assert "QA Puzzary" in request.get("/admin").text()

        browser = playwright.chromium.launch(headless=True)
        mobile = browser.new_page(viewport={"width": 390, "height": 844})
        mobile.goto(BASE + "/login")
        expect(mobile.get_by_role("button", name="Try Demo")).to_be_visible()
        mobile.locator('[name="username"]').fill("admin")
        mobile.locator('[name="password"]').fill("Wizard-admin-2026!")
        mobile.get_by_role("button", name="Log in").click()
        mobile.wait_for_url("**/library")
        mobile.goto(BASE + "/admin/setup?step=welcome")
        expect(mobile.get_by_role("heading", name="Review instance configuration")).to_be_visible()
        assert mobile.locator(".setup-progress").is_visible()
        assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        browser.close()

        with SessionLocal() as db:
            assert db.get(AppSetting, "setup_status").value == "complete"
            assert db.get(AppSetting, "setup_step").value == "complete"
            assert db.get(AppSetting, "instance_timezone").value == "UTC"
            assert db.get(AppSetting, "instance_name").value == "QA Puzzary"
            assert db.scalar(select(PermissionAudit).where(PermissionAudit.action == "setup.completed"))
            player_role = db.scalar(select(PermissionRole).where(PermissionRole.name == "Player"))
            player = User(
                display_name="Setup Player",
                display_name_normalized=normalized_identity("Setup Player"),
                password_hash=hash_password("Setup-player-2026!"),
                registration_source="admin",
                is_active=True,
                permissions_initialized=True,
                roles=[player_role],
            )
            db.add(player)
            db.commit()

        player_request = playwright.request.new_context(base_url=BASE)
        assert player_request.post("/login", form={
            "username": "Setup Player", "password": "Setup-player-2026!",
        }, max_redirects=0).status == 303
        assert player_request.get("/admin/setup").status == 403
        player_request.dispose()
        request.dispose()
finally:
    stop_server(server)
    smtp.shutdown()
    smtp.server_close()

# A database that already has a usable administrator is classified once as an
# existing installation; losing a flag never reopens administrator ownership.
existing_path = QA_ROOT / "existing.sqlite"
existing_engine = create_engine(f"sqlite:///{existing_path.as_posix()}")
Base.metadata.create_all(existing_engine)
ExistingSession = sessionmaker(bind=existing_engine)
with ExistingSession() as db:
    db.add(User(
        display_name="Existing Admin",
        display_name_normalized=normalized_identity("Existing Admin"),
        password_hash=hash_password("Existing-admin-2026!"),
        registration_source="admin",
        is_admin=True,
        is_active=True,
    ))
    db.commit()
    initialize_setup_state(db)
    assert db.get(AppSetting, "setup_status").value == "complete"
    assert db.get(AppSetting, "setup_classification").value == "existing_installation"

print("First-run ownership, atomic claim, resumable setup, validation, safe completion, existing-install detection, and admin-only revisit passed.")
