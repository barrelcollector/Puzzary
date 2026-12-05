# Local Docker deployment

This guide runs Puzzary with Docker Compose on a single host. Examples use
generic local names and placeholders; replace them for your environment and do
not commit `.env`, database dumps, or credentials.

## Prerequisites

- Docker Engine
- Docker Compose v2 (`docker compose version`)
- The Core `compose.yaml` and `.env.example` files
- A [published Core image tag](https://github.com/barrelcollector/Puzzary/pkgs/container/puzzary) for image-based installation

## First start

Copy the environment template and fill in the two secrets. Generate
different random values for `SESSION_SECRET` and `POSTGRES_PASSWORD`, for
example with `openssl rand -hex 32`. Keep the session secret during upgrades
so encrypted settings and authenticator secrets remain usable.
Leave `DATABASE_URL` empty to use the included PostgreSQL service. When
overriding it, URL-encode special characters in the credentials.

Set `PUZZARY_VERSION` to the published image version without its leading `v`.
The version is pinned until you change it.
The release workflow builds Linux AMD64 images.

```bash
cp .env.example .env
chmod 600 .env
docker compose config --quiet
docker compose pull
docker compose up -d --wait
docker compose ps
curl --fail http://localhost:8790/health
docker compose exec app cat /data/bootstrap-admin-setup.txt
```

Open the one-time setup link, choose the initial administrator password, and
continue through the [first-run setup wizard](setup-wizard.md). The setup token expires after 24 hours,
is stored in PostgreSQL only as a hash, and cannot be reused. Its delivery file
is mode `0600` where the host filesystem supports Unix permissions and is
deleted after successful setup. Container logs contain only a pointer to the
file, never the setup link itself. Do not copy the file into tickets or chat.
If the link expires before use, restart only the app container and read the
replacement file:

```bash
docker compose restart app
docker compose exec app cat /data/bootstrap-admin-setup.txt
```

Set `PUZZARY_BOOTSTRAP_ADMIN_NAME` in `.env` before the first start if the
initial account should use a name other than `admin`. Existing databases keep
their users and password hashes; the bootstrap file is only created when no
usable administrator password exists.

The wizard stores resumable progress in PostgreSQL and checks the public URL,
timezone, sign-in policy, optional registration/email delivery, and puzzle
module availability. It does not replace environment-owned TLS or proxy
configuration.

Set `APP_BASE_URL` to the externally reachable HTTPS origin before printing QR
codes or using Puzzary behind a reverse proxy.

The web port binds to host loopback by default. Set `PUZZARY_BIND_ADDRESS`
to the desired LAN interface for remote access, and set `PUZZARY_PORT` and
`APP_BASE_URL` consistently. PostgreSQL has no published host port. A reverse
proxy on the Compose network can use the `app` service name.
Follow the [HTTPS and trusted reverse-proxy guide](https-tls.md) for public access.

### Build from source

Use the build override for an unreleased checkout or when an image is
unavailable. Set `PUZZARY_VERSION` to the checkout's `VERSION` value.

```bash
docker compose -f compose.yaml -f compose.build.yaml up -d --build --wait
```

Use the same pair of files for later source builds. Keep the same project
name and data paths when switching between source and image installations.

### Publish a release image

The GitHub **Publish Core container image** workflow builds the published Git
tag and pushes the matching version tag to GHCR. It runs on release publication
and can be run manually for an existing release. The checksummed beta workflow
calls it directly because releases created with the workflow token do not
trigger another release workflow. After the first publication, the package
owner should confirm the package is public and verify an anonymous pull
before advertising image-based installation or submitting the Unraid listing.

## Persistent data

Compose bind-mounts `PUZZARY_DATA_DIR` (default `./data`) at `/data`.
The default directory contains:

- `./data/postgres` contains the PostgreSQL cluster;
- `./data/uploads` contains uploaded work and photos;
- other application-owned files under `/data` survive container replacement.

Use a local, writable filesystem. Leave ownership of the PostgreSQL
subdirectory to the database image and preserve ownership and modes on
restore. Keep `.env`, database dumps, and setup links private. See the
[Unraid guidance](unraid.md) for appdata locations and permissions.

Completed-work uploads are limited to 10 MB and to JPEG, PNG or WebP content. They are private application data, not static web files. Include `./data/uploads` in backups that need to preserve photo submissions; permanently deleting a submission or puzzle removes its corresponding stored photo files.

`docker compose down` removes containers and the private network but leaves
these bind-mounted files intact. Do not use `docker compose down --volumes` as
a data-management strategy, and do not copy a live PostgreSQL data directory as
your only database backup.

## Schema migrations and upgrades

Puzzary uses versioned Alembic migrations. The container entrypoint runs all
pending revisions before starting the web process. The web application lifecycle
does not issue schema DDL. A fresh database is created at the baseline;
an existing unversioned Puzzary database is stamped in place and upgraded without
rebuilding populated tables. The supported direct upgrade path is the published
`v0.1.0-beta.1` schema or any later pre-Alembic main revision to the current
release. For an older or modified schema, first restore a copy and test the exact
upgrade there.

Create and validate a database backup before every upgrade. You can inspect the
installed revision after startup with:

```bash
docker compose exec app alembic current
```

Do not run an older image against a database that has been migrated by newer
code. Baseline and compatibility revisions intentionally have no in-place
downgrade because recreating removed constraints or columns can lose data.

```bash
docker compose pull app
docker compose stop app
docker compose up -d --wait
docker compose ps
curl --fail http://localhost:8790/health
docker compose logs --tail=100 app
```

Change `PUZZARY_VERSION` before pulling. For source installations, check out
the new release and use the build override. Stopping only `app` keeps
PostgreSQL available while the app container is replaced.
After the new core version is healthy, sign in to **Admin -> Plugins**, choose
**Update All Modules**, and restart only `app` once more. This installs the
checksummed package versions paired with the new core catalog. Until that
restart, an incompatible older package is shown as unavailable; its puzzles and
progress remain stored and are not replaced by a core implementation. Verify every
installed puzzle type after the restart before removing the rollback image.

If startup or migration fails, keep the failed logs, restore the matching
pre-upgrade database backup, and return to the previous application revision.

### Rollback procedure

Keep the previous image or source revision until the upgrade has passed health,
login, puzzle, upload, module, and print checks. If the new application cannot
start or a migration check fails:

1. Stop only the application container and preserve its logs.
2. Restore the validated pre-upgrade database dump and matching application-data
   backup into an empty, verified target.
3. Rebuild or retag the exact previous application revision.
4. Start the application and repeat the health and login checks.

Never point an older image at a database already modified by newer code. A
rollback is the previous image **plus** its matching database and file backup.

## Database backup

Use [Admin → Backups](server-backups.md) to create and restore encrypted
application archives from the browser. Keep a separate database dump and
appdata backup for upgrades, larger installations, and disaster recovery.

Choose a backup directory outside `./data/postgres`. Substitute the database
name and user from your `.env` file without putting a password on the command
line.

```bash
mkdir -p backups
DB_USER="<database-user>"
DB_NAME="<database-name>"
docker compose exec -T db pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > backups/puzzary.dump
docker compose exec -T db pg_restore --list < backups/puzzary.dump > /dev/null
test -s backups/puzzary.dump
```

The `pg_restore --list` step validates that PostgreSQL can read the custom-format
archive. Move completed backups to storage outside the Docker host and apply an
appropriate retention policy.

Back up uploads separately from the database:

```bash
tar --exclude='./data/postgres' -czf backups/puzzary-files.tar.gz ./data
```

## Restore drill

Test restores on a disposable installation before relying on them. Restoring
with `--clean` replaces database objects, so stop the application and verify the
target database and backup path first.

```bash
DB_USER="<database-user>"
DB_NAME="<database-name>"
BACKUP_FILE="backups/puzzary.dump"
docker compose stop app
docker compose exec -T db pg_restore --clean --if-exists --no-owner --no-privileges -U "$DB_USER" -d "$DB_NAME" < "$BACKUP_FILE"
docker compose start app
curl --fail http://localhost:8790/health
```

Restore `puzzary-files.tar.gz` only into an empty, verified application data
directory. Never overwrite an unrelated path or a running PostgreSQL data
directory.

## Troubleshooting

```bash
docker compose ps
docker compose logs --tail=200 app db
docker compose config
```

- A database authentication failure usually means `POSTGRES_PASSWORD` and the
  password embedded in `DATABASE_URL` differ.
- An unhealthy public URL does not necessarily mean the local service failed;
  check `http://localhost:8790/health` before troubleshooting a proxy.
- Files owned by a different host user may prevent PostgreSQL or uploads from
  starting. Preserve ownership and permissions when moving `./data`.

For puzzle and game extensions, see
[Puzzle module contributor guide](puzzle-modules.md).
