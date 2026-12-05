"""Verify encrypted backups and clean-instance recovery with disposable servers."""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from unittest.mock import patch

from itsdangerous import TimestampSigner
from PIL import Image
from playwright.sync_api import Error, expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from qa_runtime import qa_directory


root = qa_directory("server-backups")
source_data, target_data = root / "source", root / "target"
source_data.mkdir(exist_ok=True)
target_data.mkdir(exist_ok=True)
key = "qa-backup-secret-for-both-disposable-instances"
phrase = "correct horse for backup testing"
os.environ.update({
    "DATABASE_URL": os.getenv("PUZZARY_BACKUP_QA_SOURCE", f"sqlite:///{(source_data / 'test.sqlite').as_posix()}"),
    "UPLOAD_DIR": str(source_data / "uploads"), "SESSION_SECRET": key,
    "PUZZARY_CORE_UPDATE_CHECKS": "false",
})

from app import backup_admin, server_backups as backups
from app.backup_archive import BackupError, MAGIC
from app.database import engine
from app.main import hash_password, issue_api_token, verify_password
from app.models import AppSetting, PermissionAudit, Puzzle, PuzzlePhoto, PuzzleProgress, User, WordBank
from app.permissions import initialize_permissions
from app.schema_migrations import upgrade_database


def reserve_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def cookie(user_id):
    session = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
    return TimestampSigner(key).sign(session).decode()


def fixture(db, name, *, admin=True):
    user = User(display_name=name, password_hash=hash_password("Account-password-123"), is_admin=admin)
    db.add(user)
    db.flush()
    user_id = user.id
    db.commit()
    initialize_permissions(db)
    return user_id, issue_api_token(db, user)


def require_status(response, expected):
    assert response.status == expected, (response.url, response.status, response.text()[:400])
    return response


source_port, target_port = reserve_port(), reserve_port()
target_url = os.getenv("PUZZARY_BACKUP_QA_TARGET", f"sqlite:///{(target_data / 'test.sqlite').as_posix()}")
assert target_url != os.environ["DATABASE_URL"]
target_engine = create_engine(target_url)
upgrade_database()
subprocess.run([sys.executable, "-m", "app.schema_migrations"], check=True, env=os.environ | {"DATABASE_URL":target_url})
source_origin, target_origin = f"http://127.0.0.1:{source_port}", f"http://127.0.0.1:{target_port}"
file = source_data / "uploads" / "archive-fixture" / "photo.png"
file.parent.mkdir(parents=True, exist_ok=True)
Image.new("RGB", (10, 10), "teal").save(file, "PNG")
with Session(engine) as db:
    source_admin, source_token = fixture(db, "Source Administrator")
    player, player_token = fixture(db, "Source Player", admin=False)
    db.add_all([AppSetting(key="setup_status", value="complete"), AppSetting(key="public_base_url", value=source_origin)])
    bank = WordBank(name="Fixture bank", slug="fixture-bank")
    db.add(bank)
    db.flush()
    db.add(Puzzle(
        id="archive-fixture", title="Archived fixture", puzzle_type="maze", theme="Archive", difficulty="easy",
        print_payload={}, play_payload={}, solution_payload={"path": [[0, 0]]},
        word_bank_id=bank.id, created_by_id=source_admin, archived_at=datetime.now(timezone.utc),
    ))
    db.flush()
    db.add_all([
        PuzzlePhoto(puzzle_id="archive-fixture", user_id=player, file_path=str(file), original_filename="photo.png"),
        PuzzleProgress(puzzle_id="archive-fixture", user_id=player, progress_payload={"answers": {"path": "[]"}}),
    ])
    db.commit()
with Session(target_engine) as db:
    target_admin, target_token = fixture(db, "Target Bootstrap")
    db.add_all([AppSetting(key="setup_status", value="complete"), AppSetting(key="public_base_url", value=target_origin)])
    db.commit()

processes = []
for port, origin, data, database_url in (
    (source_port, source_origin, source_data, os.environ["DATABASE_URL"]),
    (target_port, target_origin, target_data, target_url),
):
    env = os.environ.copy()
    env.update({"APP_BASE_URL": origin, "DATABASE_URL": database_url, "UPLOAD_DIR": str(data / "uploads")})
    processes.append(subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
        env=env,
    ))

source_folder = source_data / "server-backups"
target_folder = target_data / "server-backups"
try:
    with sync_playwright() as pw:
        client = pw.request.new_context()
        for origin in (source_origin, target_origin):
            for _ in range(150):
                try:
                    if client.get(origin + "/health").ok:
                        break
                except Error:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Backup QA server did not become healthy")

        path = "/api/admin/backups"
        def api(origin, token):
            return pw.request.new_context(base_url=origin, extra_http_headers={"Authorization": f"Bearer {token}"})

        source_api, target_api, player_api = api(source_origin, source_token), api(target_origin, target_token), api(source_origin, player_token)
        require_status(client.get(source_origin + path), 401)
        require_status(client.post(source_origin + path + "/preview", data="malformed"), 401)
        require_status(player_api.get(path), 403)
        require_status(player_api.post(path, form={"passphrase": phrase}), 403)
        assert require_status(source_api.get(path), 200).headers["cache-control"] == "private, no-store"

        browser = pw.chromium.launch()
        signed_in = browser.new_context(base_url=source_origin, viewport={"width":390, "height":844}, is_mobile=True, has_touch=True)
        signed_in.add_cookies([{"name":"session", "value":cookie(source_admin), "url":source_origin}])
        page = signed_in.new_page()
        assert page.goto("/admin/backups").ok
        expect(page.get_by_role("heading", name="Server backups")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator('form[action="/admin/backups/create"] input[name=passphrase]').fill(phrase)
        page.get_by_role("button", name="Create encrypted backup").tap()
        expect(page.get_by_text("Backup created. Download it under Saved backups.")).to_be_visible()
        assert signed_in.request.post("/admin/backups/create", form={"passphrase": phrase}).status == 403
        name = require_status(source_api.get(path), 200).json()["archives"][0]["name"]
        download = require_status(source_api.get(path + "/files/" + name), 200)
        payload = download.body()
        assert payload.startswith(MAGIC) and b"Archived fixture" not in payload
        assert download.headers["cache-control"] == "private, no-store"

        def multipart(data=payload, password=phrase):
            return {"passphrase": password, "archive": {"name": "sample.pzyb", "mimeType": "application/octet-stream", "buffer": data}}

        require_status(target_api.post(path + "/preview", multipart=multipart(password="incorrect backup password")), 422)
        corrupt = payload[:-1] + bytes([payload[-1] ^ 1])
        require_status(target_api.post(path + "/preview", multipart=multipart(corrupt)), 422)
        source_preview = require_status(source_api.post(path + "/preview", multipart=multipart()), 200).json()
        assert source_preview["conflicts"] == {"puzzles":1, "users":2}
        restored_preview = require_status(target_api.post(path + "/preview", multipart=multipart()), 200).json()
        assert restored_preview["records"]["puzzles"] == restored_preview["photos"] == 1
        assert restored_preview["conflicts"] == {}
        request = {"ticket":restored_preview["ticket"], "passphrase":phrase, "confirmation":"wrong"}
        require_status(target_api.post(path + "/restore", form=request), 422)

        def simulate_failure(table, row, *args):
            if table.name == "puzzle_photos":
                raise RuntimeError("simulated write failure")
            return restore_record(table, row, *args)

        restore_record = backups.migrated_record
        with patch.object(backups, "migrated_record", simulate_failure):
            try:
                backups.apply_restore(target_engine, target_folder, target_data / "uploads", source_folder / name,
                                      phrase, key, target_origin, backup_admin.packages(), target_admin)
            except RuntimeError as error:
                assert str(error) == "simulated write failure"
            else:
                raise AssertionError("The restore did not exercise transaction rollback")
        with Session(target_engine) as db:
            assert db.get(User, target_admin).display_name == "Target Bootstrap"
            assert db.get(Puzzle, "archive-fixture") is None
        assert not list((target_data / "uploads").glob(".restore-*"))
        assert list(target_folder.glob("recovery-*.pzyb"))

        # An archive verified on one schema and secret cannot be restored with different settings.
        for revision, secret, message in (("other-revision", key, "schema"), (restored_preview["revision"], "other-secret", "SESSION_SECRET")):
            try:
                with backups.open_backup(source_folder / name, phrase, source_folder, secret, revision, backup_admin.packages()):
                    raise AssertionError("A mismatched backup was opened")
            except BackupError as error:
                assert message in str(error)

        target_browser = browser.new_context(base_url=target_origin)
        target_browser.add_cookies([{"name": "session", "value": cookie(target_admin), "url": target_origin}])
        target_page = target_browser.new_page()
        assert target_page.goto("/admin/backups").ok
        target_page.locator("input[type=file][name=archive]").set_input_files({
            "name": "sample.pzyb", "mimeType": "application/octet-stream", "buffer": payload,
        })
        target_page.locator('form[action="/admin/backups/preview"] input[name=passphrase]').fill(phrase)
        target_page.get_by_role("button", name="Preview restore").click()
        expect(target_page.get_by_role("heading", name="Restore preview")).to_be_visible()
        target_page.locator('form[action="/admin/backups/restore"] input[name=passphrase]').fill(phrase)
        target_page.get_by_label("Type RESTORE to confirm").fill("RESTORE")
        target_page.get_by_role("button", name="Restore this instance").click()
        target_page.wait_for_url("**/login?return_to=*")
        require_status(target_api.get(path), 401)
        target_listing = require_status(api(target_origin, source_token).get(path), 200).json()
        assert any(item["name"].startswith("recovery-") for item in target_listing["archives"])
        with Session(target_engine) as db:
            owner = db.get(User,source_admin)
            assert owner.display_name == "Source Administrator" and owner.session_version != 1
            assert verify_password("Account-password-123", owner.password_hash)
            assert db.get(Puzzle,"archive-fixture").archived_at is not None
            photo = db.scalar(select(PuzzlePhoto))
            assert Path(photo.file_path).resolve().is_relative_to((target_data / "uploads").resolve())
            assert Path(photo.file_path).read_bytes() == file.read_bytes()
            assert db.scalar(select(PuzzleProgress)).progress_payload["answers"]["path"] == "[]"
            assert db.get(AppSetting,"public_base_url").value == target_origin
            assert db.scalar(select(PermissionAudit).where(PermissionAudit.action == "backup.restored"))
            db.add(WordBank(name="After restoration",slug="after-restoration"))
            db.commit()

        require_status(source_api.put(path + "/schedule", data={"enabled":True, "hour":0, "keep":1, "passphrase":phrase}), 200)
        at = datetime(2099, 12, 1, 14, tzinfo=timezone.utc)
        backup_admin.scheduled_backup(at)
        backup_admin.scheduled_backup(at + timedelta(days=1))
        listing = require_status(source_api.get(path), 200).json()
        assert listing["schedule"] == {"enabled":True,"hour":0,"keep":1}
        assert listing["result"]["status"] == "complete"
        assert len(list(source_folder.glob("scheduled-*.pzyb"))) == 1
        assert (source_folder / name).is_file()
        assert phrase not in json.dumps(listing)
        browser.close()
finally:
    for process in processes:
        process.terminate()
        process.wait(timeout=15)
    engine.dispose()
    target_engine.dispose()

print("Backup UI, encryption and tamper checks, authorization, audit, restore rollback, migration, photos, and retention passed.")
