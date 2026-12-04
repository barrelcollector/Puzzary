"""Exercise the native template's ports, environment and data mapping on Docker."""
from __future__ import annotations

import argparse
import re
import secrets
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from prove_beta_release import ROOT, PASSWORD, client, free_port, login, post_form, run, wait_for_health


def verify(image):
    template = ET.parse(ROOT / "templates" / "puzzary.xml").getroot()
    configs = {entry.get("Target"): entry for entry in template.findall("Config")}
    internal_port = template.findtext("WebUI").rsplit(":", 1)[1].rstrip("]")
    assert configs[internal_port].get("Type") == "Port"
    assert configs["/data"].get("Mode") == "rw"
    assert template.findtext("Privileged") == "false"

    def docker(*arguments, capture=False):
        return run("docker", *arguments, cwd=ROOT, capture=capture)

    prefix = "puzzary-unraid-proof-" + secrets.token_hex(4)
    database = prefix + "-db"
    app = prefix + "-app"
    secret, password = secrets.token_hex(32), secrets.token_hex(24)
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    env = {
        "DATABASE_URL": f"postgresql+psycopg://puzzary:{password}@{database}:5432/puzzary",
        "SESSION_SECRET": secret,
        "APP_BASE_URL": origin,
        "PUZZARY_INSTALL_METHOD": configs["PUZZARY_INSTALL_METHOD"].text,
        "PUZZARY_CORE_UPDATE_CHECKS": "false",
    }
    docker("network", "create", prefix)
    try:
        with tempfile.TemporaryDirectory(prefix=prefix + "-") as temporary:
            # Use a writable appdata bind and an isolated database volume.
            workspace = Path(temporary)
            data = workspace / "data"
            data.mkdir()
            app_env = workspace / "app.env"
            app_env.write_text("".join(f"{key}={value}\n" for key, value in env.items()), encoding="utf-8")
            db_env = workspace / "db.env"
            db_env.write_text(f"POSTGRES_USER=puzzary\nPOSTGRES_DB=puzzary\nPOSTGRES_PASSWORD={password}\n",
                              encoding="utf-8")
            app_arguments = [
                "--network", prefix, "--publish", f"127.0.0.1:{port}:{internal_port}",
                "--mount", f"type=bind,source={data},target=/data", "--env-file", str(app_env),
            ]
            docker("volume", "create", database)
            try:
                docker("run", "-d", "--name", database, "--network", prefix, "--env-file", str(db_env),
                       "--mount", f"type=volume,source={database},target=/var/lib/postgresql/data", "postgres:16")
                for _ in range(40):
                    ready = docker("exec", database, "sh", "-c",
                                   "pg_isready -h 127.0.0.1 -U puzzary -d puzzary >/dev/null && echo ready || true",
                                   capture=True)
                    if ready == "ready":
                        break
                    time.sleep(1)
                else:
                    raise RuntimeError("Disposable PostgreSQL did not become ready")
                docker("run", "-d", "--name", app, *app_arguments, image)
                wait_for_health(origin)
                record = docker("exec", app, "cat", "/data/bootstrap-admin-setup.txt", capture=True)
                link = next(line.removeprefix("Setup link: ") for line in record.splitlines() if line.startswith("Setup link: "))
                token = urllib.parse.urlsplit(link).fragment.removeprefix("token=")
                with post_form(client(), origin + "/password/setup", {
                    "token": token, "password": PASSWORD, "confirm_password": PASSWORD,
                }) as response:
                    assert response.status == 200
                docker("exec", app, "touch", "/data/template-proof")
                docker("rm", "-f", app)
                docker("run", "-d", "--name", app, *app_arguments, image)
                wait_for_health(origin)
                assert (data / "template-proof").is_file()
                admin = login(origin)
                update_url = origin + "/admin/settings/core-updates"
                with admin.open(update_url, timeout=10) as response:
                    html = response.read().decode()
                    csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
                    assert "Unraid upgrade steps" in html and "Core updates" in html
                with post_form(admin, update_url, {"csrf": csrf, "action": "save", "hours": 6, "channel": "prerelease"}) as response:
                    html = response.read().decode()
                    assert 'value="prerelease" selected' in html and 'value="6"' in html
            finally:
                for name in (app, database):
                    if _container_exists(name):
                        docker("rm", "-f", name)
                docker("volume", "rm", database)
    finally:
        docker("network", "rm", prefix)
    print("Native template port, PostgreSQL, first-run setup, appdata and recreation passed on Docker.")


def _container_exists(name):
    return name in run("docker", "ps", "-a", "--format", "{{.Names}}", cwd=ROOT, capture=True).splitlines()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Locally built image used for this isolated test")
    verify(parser.parse_args().image)
