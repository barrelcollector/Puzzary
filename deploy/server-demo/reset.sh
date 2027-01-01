#!/usr/bin/env bash
# Run from the dedicated demo Compose directory, as the server operator.
set -euo pipefail
umask 077

action=${1:-}
case "$action" in capture|reset) ;; *) echo "Usage: $0 capture|reset" >&2; exit 2;; esac
test -f .env
docker compose config --quiet
test -d data
test ! -L data
exec 9>data/.demo-reset.lock
flock -n 9 || { echo "A demo maintenance operation is already running." >&2; exit 1; }

# Compare the database identity to the disposable volume before stopping anything.
db_identity() {
    docker compose exec -T db psql -XAt -v ON_ERROR_STOP=1 -U puzzary_demo -d puzzary_server_demo \
        -c 'select identity from puzzary_server_demo_identity' </dev/null
}
identity=$(db_identity)
[[ "$identity" =~ ^[0-9a-f]{32}$ ]]
if [[ -e data/app ]]; then
    test ! -L data/app
    test "$(cat data/app/.puzzary-server-demo)" = "$identity"
else
    test "$action" = reset
fi
instance_image=$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["app"]["image"])')
revision=$(docker image inspect "$instance_image" --format '{{.Id}}')
schema=$(docker compose exec -T db psql -XAt -v ON_ERROR_STOP=1 -U puzzary_demo -d puzzary_server_demo \
    -c 'select version_num from alembic_version' </dev/null)
stage=$(mktemp -d data/.demo-maintenance.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT

if [[ "$action" = capture ]]; then
    test ! -e data/baseline
    test -z "$(docker compose ps --status running -q edge)"
    users=$(docker compose exec -T db psql -XAt -v ON_ERROR_STOP=1 -U puzzary_demo -d puzzary_server_demo \
        -c "select count(*) = 4 and bool_and(registration_source = 'server_demo' and is_active and not is_admin and password_hash is null and api_token_hash is null) and not exists (select from demo_sessions) and not exists (select from demo_start_windows) and not exists (select from group_solves where id like 'demo-live-%') from users" </dev/null)
    test "$users" = t
    # Capture before the public edge is enabled, so no visitor state is included.
    docker compose stop app
    trap 'docker compose up -d --wait app; rm -rf -- "$stage"' EXIT
    docker compose exec -T db pg_dump -U puzzary_demo -Fc --no-owner --no-acl puzzary_server_demo > "$stage/database.dump"
    docker compose exec -T db pg_restore --list < "$stage/database.dump" >/dev/null
    tar -C data/app -czf "$stage/appdata.tar.gz" .
    tar -tzf "$stage/appdata.tar.gz" >/dev/null
    printf '%s\n%s\n%s\n' "$identity" "$revision" "$schema" > "$stage/identity"
    (cd "$stage"; sha256sum database.dump appdata.tar.gz identity > SHA256SUMS)
    mv -- "$stage" data/baseline
    docker compose up -d --wait app
    trap - EXIT
    echo "Captured and verified the seeded demo database and files."
    exit 0
fi

(cd data/baseline; sha256sum -c SHA256SUMS)
test "$(cat data/baseline/identity)" = "$(printf '%s\n%s\n%s\n' "$identity" "$revision" "$schema")"
mkdir "$stage/app"
tar -xzf data/baseline/appdata.tar.gz -C "$stage/app"
test "$(cat "$stage/app/.puzzary-server-demo")" = "$identity"
docker compose stop app
# A failed restore leaves the app stopped. The transaction and checksummed baseline
# let the operator safely rerun this command after an interruption.
docker compose exec -T db pg_restore -U puzzary_demo --dbname puzzary_server_demo \
    --clean --if-exists --single-transaction --exit-on-error --no-owner --no-acl < data/baseline/database.dump
if [[ -e data/app ]]; then mv -- data/app "$stage/previous"; fi
mv -- "$stage/app" data/app
test "$(db_identity)" = "$identity"
docker compose up -d --wait --force-recreate app
echo "Demo reset completed and application health verified."
