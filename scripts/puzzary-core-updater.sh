#!/usr/bin/env bash
# Run on the Docker host. The web application can write only to requests/.
set -Eeuo pipefail
umask 077

root=${1:?Usage: puzzary-core-updater.sh /absolute/puzzary/appdata}
[[ "$root" = /* ]] || { echo "Use an absolute appdata path." >&2; exit 2; }
base="$root/core-updater"
requests="$base/requests"
status_dir="$base/status"
status_file="$status_dir/status.json"
backup_dir="$root/backups"
app=${PUZZARY_UPDATER_APP:-puzzary}
database=${PUZZARY_UPDATER_DB:-puzzary-db}
db_name=puzzary
db_user=puzzary
network=${PUZZARY_UPDATER_NETWORK:-puzzary-net}
port=${PUZZARY_UPDATER_PORT:-8790}
bind=${PUZZARY_UPDATER_BIND:-}
saved="$app-core-update-previous"
[[ "$app" =~ ^[a-z0-9][a-z0-9-]*$ && "$database" =~ ^[a-z0-9][a-z0-9-]*$ &&
   "$network" =~ ^[a-z0-9][a-z0-9-]*$ && "$port" =~ ^[0-9]{1,5}$ &&
   ( -z "$bind" || "$bind" == 127.0.0.1 ) ]]
registry=ghcr.io/barrelcollector/puzzary
repository=https://github.com/barrelcollector/Puzzary
api=https://api.github.com/repos/barrelcollector/Puzzary
tag_pattern='^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+([.-][0-9A-Za-z]+)*)?$'
job_pattern='^[a-f0-9]{32}$'
job=
tag=
phase=idle

test -d "$requests" && test -d "$status_dir" && test -f "$root/.env"
[[ ! -L "$base" && ! -L "$requests" && ! -L "$status_dir" ]]
exec 9>"$base/worker.lock"
flock -n 9 || exit 0

write_status() {
    phase=$1
    local file
    file=$(mktemp "$status_dir/.status.XXXXXX")
    jq -n --arg phase "$phase" --arg id "$job" --arg tag "$tag" --argjson heartbeat "$(date +%s)" \
        '{phase:$phase, id:$id, tag:$tag, heartbeat:$heartbeat}' > "$file"
    chmod 0644 "$file"
    mv -f "$file" "$status_file"
}

if [[ -f "$status_file" ]]; then
    job=$(jq -r '.id // ""' "$status_file")
    tag=$(jq -r '.tag // ""' "$status_file")
    phase=$(jq -r '.phase // "idle"' "$status_file")
fi
# If a previous process was abruptly interrupted, preserve its container and backups.
if [[ "$phase" =~ ^(preparing|backing_up|installing|rolling_back)$ ]] ||
        docker container inspect "$saved" >/dev/null 2>&1; then
    write_status rollback_failed
    exit 1
fi
if [[ "$phase" == rollback_failed ]]; then
    write_status rollback_failed
    exit 1
fi

# The request is untrusted. Read at most one small record without following a symlink
# or blocking on a special file. The application cannot change the containing host path.
record=$(timeout 3 dd if="$requests/request.json" iflag=nofollow,nonblock bs=4097 count=1 status=none 2>/dev/null) || record=
[[ ${#record} -le 4096 ]] || record=
requested_id=$(jq -er '.id | select(type == "string")' <<< "$record" 2>/dev/null) || requested_id=
requested_tag=$(jq -er '.tag | select(type == "string")' <<< "$record" 2>/dev/null) || requested_tag=
if [[ ! "$requested_id" =~ $job_pattern || ! "$requested_tag" =~ $tag_pattern || ${#requested_tag} -gt 100 ||
      "$requested_id" == "$job" ]]; then
    write_status "$phase"
    exit 0
fi
job=$requested_id
tag=$requested_tag
transition=preparing
backup=
data_backup=
old_schema=

health() {
    curl --fail --silent --max-time 4 "http://127.0.0.1:$port/health"
}
psql_db() {
    docker exec -i "$database" psql -X -v ON_ERROR_STOP=1 -U "$db_user" -d "$1" "${@:2}"
}
schema() {
    psql_db "$db_name" -Atc 'select version_num from alembic_version'
}
wait_for_version() {
    local version=$1
    for _ in $(seq 1 90); do
        if health | jq -e --arg v "$version" '.status == "ok" and .version == $v' >/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}
version_is_newer() {
    jq -en --arg installed "$1" --arg wanted "$2" '
      def version:
        capture("^v?(?<major>[0-9]+)\\.(?<minor>[0-9]+)\\.(?<patch>[0-9]+)(?:-(?<pre>[^+]+))?(?:\\+.*)?$")
        | [(.major|tonumber), (.minor|tonumber), (.patch|tonumber), (if .pre then 0 else 1 end),
           ((.pre // "") | split(".") | map(if test("^[0-9]+$") then [0, tonumber] else [1, .] end))];
      ($wanted | version) > ($installed | version)
    ' >/dev/null
}
restore_database() {
    local restore="puzzary_restore_${job:0:16}" failed="puzzary_failed_${job:0:16}"
    docker exec "$database" createdb -U "$db_user" -T template0 "$restore" &&
    docker exec -i "$database" pg_restore -U "$db_user" --exit-on-error --no-owner -d "$restore" < "$backup" &&
    [[ "$(psql_db "$restore" -Atc 'select version_num from alembic_version')" == "$old_schema" ]] &&
    printf 'BEGIN; ALTER DATABASE %s RENAME TO %s; ALTER DATABASE %s RENAME TO %s; COMMIT;\n' \
        "$db_name" "$failed" "$restore" "$db_name" | psql_db postgres
}
restore_files() {
    local stage
    stage=$(mktemp -d "$root/.rollback-$job.XXXXXX") &&
    tar -xzf "$data_backup" -C "$stage" &&
    mv "$root/data" "$root/data.failed-$job" &&
    mv "$stage/data" "$root/data" &&
    rmdir "$stage"
}
recover() {
    local code=$?
    trap - EXIT HUP INT TERM
    if [[ "$transition" == committed ]]; then
        exit "$code"
    fi
    echo "Puzzary update $tag failed during $phase (exit $code)." >&2
    if [[ "$transition" == replaced ]] || docker container inspect "$saved" >/dev/null 2>&1; then
        write_status rolling_back
        if docker container inspect "$app" >/dev/null 2>&1; then
            if ! docker rm -f "$app" >/dev/null || ! restore_database || ! restore_files; then
                write_status rollback_failed
                exit 2
            fi
        fi
        if ! docker rename "$saved" "$app" || ! docker start "$app" >/dev/null || ! wait_for_version "$old_version"; then
            write_status rollback_failed
            exit 2
        fi
    elif [[ "$transition" == stopped ]]; then
        if ! docker start "$app" >/dev/null || ! wait_for_version "$old_version"; then
            write_status rollback_failed
            exit 2
        fi
    fi
    write_status failed
    exit "$code"
}
trap recover EXIT
trap 'exit 1' HUP INT TERM
write_status preparing

# An application request can choose a version of this public project only.
old_version=$(health | jq -er '.version')
version_is_newer "$old_version" "$tag"
release=$(curl --fail --silent --show-error --max-time 30 "$api/releases/tags/$tag")
jq -e --arg tag "$tag" '.tag_name == $tag and .draft == false and (.published_at | type == "string")' <<< "$release" >/dev/null
revision=$(curl --fail --silent --show-error --max-time 30 "$api/commits/$tag" | jq -er '.sha | select(test("^[a-f0-9]{40}$"))')
candidate="$registry:$tag"
docker pull "$candidate"
docker image inspect "$candidate" | jq -e --arg rev "$revision" --arg version "${tag#v}" --arg source "$repository" '
    .[0].Config.Labels
    | .["org.opencontainers.image.revision"] == $rev
      and .["org.opencontainers.image.version"] == $version
      and .["org.opencontainers.image.source"] == $source
' >/dev/null
image_id=$(docker image inspect "$candidate" --format '{{.Id}}')
old_image=$(docker inspect "$app" --format '{{.Image}}')
docker inspect "$app" | jq -e --arg root "$root" --arg network "$network" --arg port "$port" --arg bind "$bind" '
    .[0] | .State.Running and .HostConfig.RestartPolicy.Name == "unless-stopped"
    and .HostConfig.NetworkMode == $network
    and .HostConfig.PortBindings == {"8790/tcp":[{"HostIp":$bind,"HostPort":$port}]}
    and ([.Mounts[] | {Source,Destination,RW}] | sort_by(.Destination)) ==
      ([{Source:($root+"/data"),Destination:"/data",RW:true},
        {Source:($root+"/core-updater/requests"),Destination:"/run/puzzary-updater/requests",RW:true},
        {Source:($root+"/core-updater/status"),Destination:"/run/puzzary-updater/status",RW:false}]
       | sort_by(.Destination))
' >/dev/null
db_start=$(docker inspect "$database" --format '{{.State.StartedAt}}')
old_schema=$(schema)
test -n "$old_schema"
old_count=$(psql_db "$db_name" -Atc 'select count(*) from puzzles')
mkdir -p "$backup_dir"
backup="$backup_dir/core-update-$job.dump"
data_backup="$backup_dir/core-update-$job-files.tar.gz"

write_status backing_up
docker tag "$old_image" "$app:managed-rollback"
transition=stopped
docker stop "$app" >/dev/null
docker exec "$database" pg_dump -U "$db_user" -d "$db_name" -Fc > "$backup.part"
test -s "$backup.part"
docker exec -i "$database" pg_restore --list < "$backup.part" >/dev/null
mv "$backup.part" "$backup"
tar -C "$root" -czf "$data_backup.part" data
tar -tzf "$data_backup.part" >/dev/null
mv "$data_backup.part" "$data_backup"

write_status installing
docker rename "$app" "$saved"
transition=replaced
docker run -d --pull never --name "$app" --restart unless-stopped --network "$network" -p "${bind:+$bind:}$port:8790" \
    --env-file "$root/.env" \
    --env PUZZARY_INSTALL_METHOD=unraid \
    --env PUZZARY_CORE_UPDATE_REQUESTS=/run/puzzary-updater/requests \
    --env PUZZARY_CORE_UPDATE_STATUS=/run/puzzary-updater/status \
    --volume "$root/data:/data" \
    --volume "$requests:/run/puzzary-updater/requests" \
    --volume "$status_dir:/run/puzzary-updater/status:ro" "$candidate" >/dev/null
wait_for_version "${tag#v}"
test "$(docker inspect "$app" --format '{{.Image}}')" = "$image_id"
test "$(docker inspect "$database" --format '{{.State.StartedAt}}')" = "$db_start"
test "$(psql_db "$db_name" -Atc 'select count(*) from puzzles')" -ge "$old_count"
curl --fail --silent --max-time 10 "http://127.0.0.1:$port/login" >/dev/null
docker rm "$saved" >/dev/null
transition=committed
write_status succeeded
printf 'Installed %s from %s. Backups: %s and %s.\n' "$tag" "$revision" "$backup" "$data_backup"
