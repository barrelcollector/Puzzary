"""Isolated API, UI, enforcement, and audit checks for Group Solve moderation."""
import base64
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

from itsdangerous import TimestampSigner
from playwright.sync_api import sync_playwright

from qa_runtime import qa_directory


qa_root = qa_directory("group-moderation")
os.environ["DATABASE_URL"] = f"sqlite:///{(qa_root / 'group-moderation.sqlite').as_posix()}"
os.environ["SESSION_SECRET"] = "isolated-group-moderation-secret"
os.environ["UPLOAD_DIR"] = str(qa_root / "uploads")

from app.database import Base, SessionLocal, engine
from app.main import SESSION_SECRET, hash_password
from app.models import GroupAction, Puzzle, User
from app.puzzles import get_puzzle_type


Base.metadata.drop_all(engine)
Base.metadata.create_all(engine)
with SessionLocal() as db:
    users = [
        User(display_name=name, is_admin=is_admin, is_active=True, session_version=1,
             password_hash=hash_password("Account-test-123"))
        for name, is_admin in [
            ("Moderation Host", True), ("Moderation Player", False),
            ("Moderation Spectator", False), ("Moderation Newcomer", False),
            ("Moderation Admin Override", True),
        ]
    ]
    db.add_all(users); db.flush()
    host_id, player_id, spectator_id, newcomer_id, admin_id = [user.id for user in users]
    generated = get_puzzle_type("takuzu").manual_builder({
        "solution_grid": [[0, 0, 1, 1], [0, 1, 0, 1], [1, 0, 1, 0], [1, 1, 0, 0]],
        "given_count": 0, "seed": "group-moderation-qa",
    })
    editable_key = next(
        f"{x},{y}" for y, row in enumerate(generated.solution_payload["grid"])
        for x, _value in enumerate(row) if f"{x},{y}" not in generated.solution_payload["givens"]
    )
    editable_x, editable_y = (int(part) for part in editable_key.split(","))
    editable_value = str(generated.solution_payload["grid"][editable_y][editable_x])
    db.add(Puzzle(
        id="group-moderation-qa", puzzle_type="takuzu", title="Group Moderation QA",
        theme="", difficulty="easy", prompt=generated.prompt,
        play_payload=generated.play_payload, print_payload=generated.print_payload,
        solution_payload=generated.solution_payload, puzzle_metadata={}, source="test",
    ))
    generated_jigsaw = get_puzzle_type("jigsaw").generator("General", "easy", None, "spectator-jigsaw", None)
    jigsaw_placement = next(iter(generated_jigsaw.solution_payload["placements"].items()))
    db.add(Puzzle(
        id="group-spectator-jigsaw", puzzle_type="jigsaw", title="Spectator Jigsaw QA",
        theme="", difficulty="easy", prompt=generated_jigsaw.prompt, play_payload=generated_jigsaw.play_payload,
        print_payload=generated_jigsaw.print_payload, solution_payload=generated_jigsaw.solution_payload,
    ))
    db.commit()


def cookie(user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id, "session_version": 1}).encode())
    return TimestampSigner(SESSION_SECRET).sign(payload).decode()


def action(revision, key=None, value=None):
    key = key or editable_key
    value = value if value is not None else editable_value
    return {
        "action_id": str(uuid.uuid4()), "revision": revision,
        "puzzle_id": "group-moderation-qa", "kind": "patch", "target": "",
        "changes": {key: value},
    }


base = "http://127.0.0.1:8797"
server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8797"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        contexts = {}
        for name, user_id in {
            "host": host_id, "player": player_id, "spectator": spectator_id, "newcomer": newcomer_id,
            "admin": admin_id,
        }.items():
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.add_cookies([{"name": "session", "value": cookie(user_id), "url": base}])
            contexts[name] = context
        for _ in range(100):
            try:
                if contexts["host"].request.get(base + "/health").ok:
                    break
            except Exception:
                time.sleep(.1)
        else:
            raise RuntimeError("QA server did not start")

        create = contexts["host"].request.post(
            base + "/api/puzzles/group-moderation-qa/groups",
            data={"public_lobby": True, "participant_limit": 8},
        )
        assert create.ok, create.text()
        group = create.json(); endpoint = base + "/api/groups/" + group["id"]
        assert contexts["player"].request.post(base + "/api/groups/join", data={"code": group["code"]}).ok
        joined_spectator = contexts["spectator"].request.post(
            base + "/api/groups/join", data={"code": group["code"], "spectator": True},
        )
        assert joined_spectator.ok and joined_spectator.json()["role"] == "spectator"

        settings = contexts["host"].request.post(endpoint + "/settings", data={
            "public_lobby": True, "participant_limit": 8,
            "join_locked": True, "edits_paused": True,
        })
        assert settings.ok, settings.text()
        locked = settings.json()
        assert locked["join_locked"] and locked["edits_paused"]
        assert contexts["newcomer"].request.post(
            base + "/api/groups/join", data={"code": group["code"]},
        ).status == 409
        assert contexts["player"].request.post(endpoint + "/actions", data=action(locked["revision"])).status == 409
        assert contexts["spectator"].request.post(endpoint + "/actions", data=action(locked["revision"])).status == 403

        lobby_item = contexts["newcomer"].request.get(base + "/api/groups/lobby").json()["groups"][0]
        assert lobby_item["status"] == "locked" and not lobby_item["joinable"]

        spectator_page = contexts["spectator"].new_page()
        spectator_page.goto(base + group["url"])
        spectator_page.wait_for_function("document.querySelector('#group-status')?.textContent.includes('Spectator mode')")
        assert "group-blocked" in (spectator_page.locator(".puzzle-layout > .panel").get_attribute("class") or "")
        host_page = contexts["host"].new_page(); host_page.goto(base + group["url"])
        host_page.wait_for_function("document.querySelector('#group-members')?.textContent.includes('Moderation Spectator (spectator)')")
        assert host_page.get_by_role("button", name="Make player").count() == 1
        assert host_page.get_by_role("button", name="Kick", exact=True).count() == 2
        assert host_page.get_by_role("button", name="Block rejoin", exact=True).count() == 2

        resumed = contexts["host"].request.post(endpoint + "/settings", data={
            "public_lobby": True, "participant_limit": 8,
            "join_locked": False, "edits_paused": False,
        })
        assert resumed.ok
        assert contexts["newcomer"].request.post(
            base + "/api/groups/join", data={"code": group["code"]},
        ).ok
        admin_override = contexts["admin"].request.post(endpoint + "/members", data={
            "user_id": newcomer_id, "action": "spectator",
        })
        assert admin_override.ok and "state" not in admin_override.json()
        assert contexts["newcomer"].request.get(endpoint).json()["role"] == "spectator"
        assert contexts["host"].request.post(endpoint + "/members", data={
            "user_id": newcomer_id, "action": "player",
        }).ok
        kicked = contexts["host"].request.post(endpoint + "/members", data={
            "user_id": newcomer_id, "action": "kick",
        })
        assert kicked.ok and contexts["newcomer"].request.get(endpoint).status == 403
        assert contexts["newcomer"].request.post(
            base + "/api/groups/join", data={"code": group["code"]},
        ).ok
        promoted = contexts["host"].request.post(endpoint + "/members", data={
            "user_id": spectator_id, "action": "player",
        })
        assert promoted.ok and promoted.json()["revision"] > resumed.json()["revision"]
        written = contexts["spectator"].request.post(
            endpoint + "/actions", data=action(promoted.json()["revision"]),
        )
        assert written.ok, written.text()

        demoted = contexts["host"].request.post(endpoint + "/members", data={
            "user_id": player_id, "action": "spectator",
        })
        assert demoted.ok
        assert contexts["player"].request.post(
            endpoint + "/actions", data=action(demoted.json()["revision"], "0,2", "1"),
        ).status == 403
        removed = contexts["host"].request.post(endpoint + "/members", data={
            "user_id": player_id, "action": "remove",
        })
        assert removed.ok
        assert contexts["player"].request.get(endpoint).status == 403
        assert contexts["player"].request.post(
            base + "/api/groups/join", data={"code": group["code"]},
        ).status == 403

        with SessionLocal() as db:
            moderation = db.query(GroupAction).filter(
                GroupAction.group_id == group["id"], GroupAction.kind == "moderation"
            ).order_by(GroupAction.revision).all()
            assert len(moderation) >= 8
            serialized = json.dumps([row.changes for row in moderation])
            assert "paused" in serialized and "unlocked" in serialized and "kicked" in serialized
            assert {row.user_id for row in moderation} <= {host_id, admin_id}
            assert any(row.user_id == admin_id for row in moderation)
            assert all(row.guest_member_id is None for row in moderation)
            assert all(not any(key.startswith("solution") for key in (row.changes or {})) for row in moderation)


        # Player capacity must not block late spectators or their reconnects.
        full = contexts["host"].request.post(
            base + "/api/puzzles/group-moderation-qa/groups",
            data={"public_lobby": True, "participant_limit": 1},
        ).json()
        full_endpoint = base + "/api/groups/" + full["id"]
        assert contexts["newcomer"].request.post(base + "/api/groups/join", data={"code": full["code"]}).status == 409
        listing = next(item for item in contexts["player"].request.get(base + "/api/groups/lobby").json()["groups"]
                       if item["id"] == full["id"])
        assert listing["players"] == 1 and listing["spectators"] == 0
        assert not listing["joinable"] and listing["spectator_joinable"]
        mobile_context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        mobile_context.add_cookies([{"name": "session", "value": cookie(spectator_id), "url": base}])
        mobile = mobile_context.new_page()
        mobile.goto(base + "/groups")
        card = mobile.locator(".group-lobby-card", has=mobile.get_by_role("link", name="Join as spectator",
                               exact=True)).filter(has=mobile.locator(f'a[href="/groups/{full["id"]}?spectator=1"]'))
        card.get_by_role("link", name="Join as spectator").tap()
        mobile.wait_for_function("document.querySelector('#group-status')?.textContent.includes('Spectator mode')")
        assert "1 / 1 players" in mobile.locator("#group-roster-counts").inner_text()
        assert contexts["spectator"].request.post(full_endpoint + "/presence", data={
            "pointer": {"key": "", "x": 0.2, "y": 0.3}, "focus": "1,1",
        }).ok
        current = contexts["host"].request.get(full_endpoint).json()
        assert current["context"]["participants"] == [host_id] and current["spectator_count"] == 1
        spectator = next(member for member in current["members"] if member["user_id"] == spectator_id)
        assert spectator["presence"] == {} and spectator["focus"] == ""
        assert contexts["host"].request.post(full_endpoint + "/members", data={
            "user_id": spectator_id, "action": "player",
        }).status == 409
        assert contexts["host"].request.post(full_endpoint + "/host", data={"user_id": spectator_id}).status == 422
        global_admin = contexts["admin"].request.post(base + "/api/groups/join", data={
            "code": full["code"], "spectator": True,
        }).json()
        assert global_admin["role"] == "spectator" and not global_admin["can_moderate"]
        assert contexts["admin"].request.post(full_endpoint + "/settings", data={"allow_spectators": False}).status == 403
        assert contexts["admin"].request.post(full_endpoint + "/puzzle", data={
            "puzzle_id": "group-spectator-jigsaw", "revision": global_admin["revision"],
        }).status == 403
        assert contexts["admin"].request.post(full_endpoint + "/leave", data={}).ok

        played = contexts["host"].request.post(full_endpoint + "/actions", data=action(current["revision"]))
        assert played.ok, played.text()
        expected = played.json()
        selector = f'.takuzu-cell[data-key="{editable_key}"]'
        mobile.wait_for_function(
            "({selector, value}) => document.querySelector(selector)?.dataset.value === value",
            arg={"selector": selector, "value": editable_value},
        )
        mobile.reload()
        mobile.wait_for_function(
            "({selector, value}) => document.querySelector(selector)?.dataset.value === value",
            arg={"selector": selector, "value": editable_value},
        )
        assert f"{expected['found_count']} of {expected['expected_count']} filled" in mobile.locator("#group-status").inner_text()
        assert mobile_context.request.post(base + "/api/groups/join", data={"code": full["code"]}).json()["role"] == "spectator"
        assert mobile_context.request.post(full_endpoint + "/actions", data=action(played.json()["revision"])).status == 403

        full_host_page = contexts["host"].new_page()
        full_host_page.goto(base + full["url"])
        full_host_page.locator("#group-host summary").first.click()
        full_host_page.get_by_label("Allow spectators", exact=True).uncheck()
        full_host_page.locator("#group-settings button[type=submit]").click()
        full_host_page.wait_for_function("!document.querySelector('#group-members')?.textContent.includes('(spectator)')")
        assert mobile_context.request.get(full_endpoint).status == 403
        assert mobile_context.request.post(base + "/api/groups/join", data={"code": full["code"]}).status == 409
        assert contexts["newcomer"].request.post(base + "/api/groups/join", data={
            "code": full["code"], "spectator": True,
        }).status == 409
        saved = contexts["host"].request.get(full_endpoint).json()
        assert not saved["allow_spectators"] and saved["state"]["answers"] == played.json()["state"]["answers"]
        assert contexts["host"].request.post(full_endpoint + "/settings", data={
            "public_lobby": True, "participant_limit": 1,
        }).json()["allow_spectators"] is False  # Legacy callers omit the new setting.
        full_host_page.close()
        mobile_context.close()

        private = contexts["host"].request.post(
            base + "/api/puzzles/group-moderation-qa/groups",
            data={"participant_limit": 1, "allow_guests": True, "approval_required": True,
                  "password": "Guest-pass-123"},
        ).json()
        private_endpoint = base + "/api/groups/" + private["id"]
        guest = browser.new_context()
        assert all(item["id"] != private["id"] for item in guest.request.get(base + "/api/groups/lobby").json()["groups"])
        assert guest.request.get(private_endpoint).status == 401
        assert guest.request.post(private_endpoint + "/guests", data={
            "name": "Watching Guest", "spectator": True, "password": "wrong",
        }).status == 401
        assert guest.request.post(private_endpoint + "/guests", data={
            "name": "Watching Guest", "spectator": True, "password": "Guest-pass-123",
        }).json()["pending"]
        assert guest.request.get(private_endpoint).status == 403
        pending = contexts["host"].request.get(private_endpoint).json()
        guest_member = next(member for member in pending["members"] if member["name"] == "Watching Guest")
        approved = contexts["host"].request.post(private_endpoint + "/members", data={
            "user_id": guest_member["user_id"], "action": "approve",
        })
        assert approved.ok, approved.text()
        assert guest.request.get(private_endpoint).json()["role"] == "spectator"
        assert guest.request.post(private_endpoint + "/actions", data=action(approved.json()["revision"])).status == 403
        assert contexts["player"].request.post(private_endpoint + "/settings", data={"allow_spectators": False}).status == 403
        guest.close()

        # A puzzle guest invitation is scoped to its puzzle and cannot claim a player slot.
        share_group = contexts["host"].request.post(
            base + "/api/puzzles/group-moderation-qa/groups",
            data={"participant_limit": 1, "allow_guests": True},
        ).json()
        share = contexts["host"].request.post(base + "/admin/puzzles/group-moderation-qa/guest-links", form={
            "allow_group_solve": "true", "label": "Spectator test",
        })
        assert share.status == 201, share.text()
        link = re.search(r'<input[^>]*value="([^"]+)"[^>]*data-guest-link-url', share.text())
        assert link is not None
        share_guest = browser.new_context()
        accepted = share_guest.request.post(base + urlsplit(link.group(1)).path, form={
            "display_name": "Share-link Spectator",
        }, max_redirects=0)
        assert accepted.status == 303, accepted.text()
        joined = share_guest.request.post(base + "/api/groups/join", data={
            "code": share_group["code"], "spectator": True,
        })
        assert joined.ok and joined.json()["role"] == "spectator", joined.text()
        assert joined.json()["player_count"] == 1
        assert share_guest.request.get(base + "/api/groups/" + share_group["id"]).json()["role"] == "spectator"
        share_guest.close()


        # The installed Jigsaw module renders authoritative placements on a late join.
        jigsaw = contexts["host"].request.post(
            base + "/api/puzzles/group-spectator-jigsaw/groups", data={"participant_limit": 1},
        ).json()
        jigsaw_endpoint = base + "/api/groups/" + jigsaw["id"]
        piece, slot = jigsaw_placement
        placed = contexts["host"].request.post(jigsaw_endpoint + "/actions", data={
            **action(jigsaw["revision"], piece, slot), "puzzle_id": "group-spectator-jigsaw",
        })
        assert placed.ok, placed.text()
        observer = contexts["spectator"].new_page()
        observer.goto(base + jigsaw["invite_url"] + "?spectator=1")
        observer.wait_for_function("document.querySelector('#group-status')?.textContent.includes('Spectator mode')")
        assert contexts["spectator"].request.get(jigsaw_endpoint).json()["state"]["answers"][piece] == slot
        assert observer.locator(".jigsaw-slot.is-filled").count() == 1
        assert contexts["spectator"].request.post(jigsaw_endpoint + "/actions", data={
            **action(placed.json()["revision"], piece, ""), "puzzle_id": "group-spectator-jigsaw",
        }).status == 403
        observer.close()

        spectator_page.close(); host_page.close(); browser.close()
        print("Join locking, edit pause, spectators, role changes, kick/rejoin, removal blocking, admin override, lobby status, host UI, and moderation audit passed.")
finally:
    server.terminate()
    server.wait(timeout=15)
