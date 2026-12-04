"""Verify release precedence and update checks using a disposable database and mocked GitHub."""
from __future__ import annotations

import json
import os
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from qa_runtime import qa_directory


root = qa_directory("core-updates")
database = root / "updates.sqlite"
database.unlink(missing_ok=True)
os.environ.update(DATABASE_URL=f"sqlite:///{database.as_posix()}", UPLOAD_DIR=str(root / "uploads"),
                  SESSION_SECRET="isolated-core-updates-fixture", PUZZARY_CORE_UPDATE_CHECKS="true")

from app import core_updates as updates
from app.database import Base, SessionLocal, engine


def entry(tag, **options):
    return {"tag_name": tag, "published_at": "2026-01-01T00:00:00Z", **options}


def state():
    with SessionLocal() as db:
        return updates.update_status(db)


def configure(**options):
    with SessionLocal() as db:
        settings = updates.preferences(db)
        settings.update(options)
        updates.core().set_app_setting(db, updates.SETTINGS, json.dumps(settings))
        db.commit()


def github_error(code, **headers):
    response_headers = Message()
    for key, value in headers.items():
        response_headers[key.replace("_", "-")] = value
    return HTTPError(updates.API, code, "fixture", response_headers, None)


def github_page(items, **headers):
    response = BytesIO(json.dumps(items).encode())
    response.headers = headers
    return response


def run():
    version = updates.semantic_version
    assert version("v1.2.3+build") == version("1.2.3")
    assert version("2.0.0-beta.2") < version("2.0.0-beta.10") < version("2.0.0")
    assert version("2.0.0-1") < version("2.0.0-rc") < version("2.0.0-rc.1")
    for invalid in ("sha-a4a1c12", "1.0", "1.01.0", "1.0.0-01", "1.0.0+"):
        assert version(invalid) is None
    choices = updates.release_choices([
        entry("v1.0.0"), entry("v1.9.0"), entry("v2.0.0-beta.10", prerelease=True),
        entry("v2.0.0-beta.2"), entry("v9.0.0", draft=True), {"tag_name": "v8.0.0"},
    ])
    assert choices == {"stable": "v1.9.0", "prerelease": "v2.0.0-beta.10"}
    with patch.object(updates, "urlopen", return_value=github_page([entry("v1.0.0")], ETag='"new"')) as request:
        assert updates.github_releases('"previous"') == ({"stable": "v1.0.0", "prerelease": "v1.0.0"}, '"new"')
        sent = request.call_args.args[0]
        assert sent.get_header("If-none-match") == '"previous"'
        assert sent.get_header("Authorization") is None
    with patch.object(updates, "urlopen", side_effect=[
        github_page([entry("v1.0.0")], Link='<https://api.github.com/page2>; rel="next"'),
        github_page([entry("v1.1.0")], ETag='"page2"'),
    ]):
        assert updates.github_releases(None) == ({"stable": "v1.1.0", "prerelease": "v1.1.0"}, "")

    Base.metadata.create_all(engine)
    now = 1_800_000_000
    with (
        patch.object(updates, "__version__", "1.0.0"),
        patch.object(updates.time, "time", return_value=now) as clock,
        patch.object(updates, "github_releases", return_value=(choices, '"etag"')) as fetch,
    ):
        updates.check()
        assert state()["notice"] and state()["available"] and state()["latest"] == "v1.9.0"
        assert state()["release_url"].endswith("/tag/v1.9.0")
        updates.check()
        updates.check(manual=True)
        fetch.assert_called_once_with(None)
        configure(dismissed="v1.9.0")
        assert state()["available"] and not state()["notice"]
        configure(channel="prerelease")
        assert state()["notice"] and state()["latest"] == "v2.0.0-beta.10"
        with patch.object(updates, "__version__", "2.0.0"):
            assert state()["ahead"] and not state()["available"]
        with patch.object(updates, "__version__", "unknown"):
            assert not state()["installed_known"] and not state()["available"]

        clock.return_value = now + 3600
        updates.check()
        assert fetch.call_count == 1
        configure(hours=1)
        fetch.side_effect = github_error(304)
        updates.check()
        fetch.assert_called_with('"etag"')
        assert state()["checked_at"].timestamp() == now + 3600 and not state()["error"]
        configure(enabled=False)
        clock.return_value = now + 7200
        updates.check()
        assert fetch.call_count == 2
        fetch.side_effect = github_error(429, Retry_After="120")
        updates.check(manual=True)
        assert state()["error"] and state()["retry_at"].timestamp() == now + 7320
        assert state()["latest"] == "v2.0.0-beta.10"
        clock.return_value = now + 7210
        updates.check(manual=True)
        assert fetch.call_count == 3
        clock.return_value = now + 7320
        fetch.side_effect = URLError("offline fixture")
        updates.check(manual=True)
        assert "Could not check" in state()["error"] and state()["available"]
        assert state()["checked_at"].timestamp() == now + 3600
    print("Core update SemVer, channels, dismissal, scheduled and manual checks, cache, rate limits, and offline handling passed.")


if __name__ == "__main__":
    run()
