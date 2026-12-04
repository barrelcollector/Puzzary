"""Exchange Core update requests with an opt-in updater running on the Docker host."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from app.web_errors import WebFormError

if os.name == "posix":
    import fcntl

REQUESTS_ENV = "PUZZARY_CORE_UPDATE_REQUESTS"
STATUS_ENV = "PUZZARY_CORE_UPDATE_STATUS"
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?", re.ASCII)
JOB = re.compile(r"[a-f0-9]{32}", re.ASCII)
BUSY = {"queued", "preparing", "backing_up", "installing", "rolling_back"}
MESSAGES = {
    "queued": "The update is queued. Reload this page to check progress.",
    "preparing": "The host is downloading and verifying the update.",
    "backing_up": "The host is backing up the database and application files.",
    "installing": "Puzzary is restarting. Reload this page in a moment.",
    "rolling_back": "The update failed and the host is restoring the previous version.",
    "succeeded": "The update was installed and passed its health check.",
    "failed": "The update failed. The previous installation is running. Check the host updater log for details.",
    "rollback_failed": "The update was interrupted or rollback needs attention. Check the host updater log and retained backups.",
}
LOCAL_LOCK = Lock()


def read_record(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as source:
            value = json.loads(source.read(4097))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def valid_tag(value) -> bool:
    return isinstance(value, str) and len(value) <= 100 and TAG.fullmatch(value) is not None


def installer_status() -> dict:
    requests, status_dir = os.getenv(REQUESTS_ENV), os.getenv(STATUS_ENV)
    if not requests or not status_dir:
        return {"ready": False, "busy": False, "phase": "unconfigured", "target": "", "message": ""}
    reported = read_record(Path(status_dir) / "status.json")
    request = read_record(Path(requests) / "request.json")
    phase = reported.get("phase", "unavailable")
    if not isinstance(phase, str) or phase not in MESSAGES.keys() | {"idle"}:
        phase = "unavailable"
    tag = reported.get("tag", "")
    request_id = request.get("id")
    if isinstance(request_id, str) and JOB.fullmatch(request_id) and request_id != reported.get("id") and phase != "rollback_failed":
        phase, tag = "queued", request.get("tag")
    heartbeat = reported.get("heartbeat")
    healthy = type(heartbeat) is int and -15 <= time.time() - heartbeat <= 180
    return {
        "ready": healthy and phase not in {"unavailable", "rollback_failed"} and Path(requests).is_dir(),
        "busy": phase in BUSY,
        "phase": phase,
        "target": tag if valid_tag(tag) else "",
        "message": MESSAGES.get(phase, ""),
    }


@contextmanager
def request_lock(directory: Path):
    # The Linux containers share a filesystem lock if multiple web workers enqueue at once.
    with LOCAL_LOCK, (directory / ".request.lock").open("a+b") as lock:
        if os.name == "posix":
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def queue_install(status: dict, target: str) -> str:
    if not status["available"] or target != status["latest"] or not valid_tag(target):
        raise WebFormError("Check for updates and choose the current release.", status_code=409)
    if not installer_status()["ready"]:
        raise WebFormError("The host updater is unavailable. Check its status before retrying.", status_code=503)
    directory = Path(os.environ[REQUESTS_ENV])
    job = uuid.uuid4().hex
    try:
        with request_lock(directory):
            if installer_status()["busy"]:
                raise WebFormError("A Core update is already in progress.", status_code=409)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=directory, prefix=".request-", mode="w", encoding="utf-8",
                                                 delete=False) as output:
                    temporary = Path(output.name)
                    json.dump({"id": job, "tag": target}, output)
                temporary.replace(directory / "request.json")
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
    except OSError as error:
        raise WebFormError("The update request could not be saved. Check the host updater connection.", status_code=503) from error
    return job
