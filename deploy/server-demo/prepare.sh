#!/usr/bin/env bash
# Provision local storage and verified modules before opening the public edge.
set -euo pipefail
umask 077
host=${1:?Usage: prepare.sh demo.example.org verified-core-image}
image=${2:?Supply a locally available Core image built with server demo support}
[[ "$host" =~ ^[a-z0-9.-]+$ && "$image" =~ ^[a-zA-Z0-9./:@_-]+$ ]]
docker image inspect "$image" >/dev/null
install -d -m 700 data/app modules
if [[ ! -e .env ]]; then
    test -z "$(ls -A data/app)"
    identity=$(openssl rand -hex 16)
    printf '%s\n' "$identity" > data/app/.puzzary-server-demo
    printf 'DEMO_HOST=%s\nPUZZARY_DEMO_IMAGE=%s\nPUZZARY_SERVER_DEMO_ID=%s\nPOSTGRES_PASSWORD=%s\nSESSION_SECRET=%s\n' \
        "$host" "$image" "$identity" "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" > .env
fi
if [[ ! -e operator-password ]]; then openssl rand -hex 32 > operator-password; fi
grep -qxF "DEMO_HOST=$host" .env
grep -qxF "PUZZARY_DEMO_IMAGE=$image" .env
if [[ -z "$(ls -A modules)" ]]; then
    docker run --rm -i -v "$PWD/modules:/demo-modules" --entrypoint python "$image" - <<'PY'
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve

from app.plugin_installer import install_plugin_archive
from app.server_demo import MODULES

catalog = json.loads(Path("/app/app/official_plugins.json").read_text())
packages = {entry["slug"]: entry for entry in catalog["plugins"]}
with TemporaryDirectory() as directory:
    for slug in MODULES:
        entry = packages[slug]
        archive = Path(directory) / f"{slug}.zip"
        urlretrieve(entry["url"], archive)
        _, manifest = install_plugin_archive(archive, entry["sha256"], Path("/demo-modules"), source_url=entry["url"])
        print(f"Installed {slug} {manifest['version']}")
PY
fi
docker compose up -d --wait app </dev/null
