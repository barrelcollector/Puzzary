# Run Puzzary on Unraid

Puzzary supports a Compose stack and a native Docker Manager template. Both
install methods use the same Core image. Check the
[published Core image tags](https://github.com/barrelcollector/Puzzary/pkgs/container/puzzary)
before installing. Image-based installation requires a published tag matching
the intended Core release.

## Compose

Create a stack in a Compose v2-compatible Unraid manager, such as
[Compose Manager Plus](https://github.com/mstrhakr/compose_plugin/blob/main/docs/getting-started.md).
Use the repository's `compose.yaml` and copy `.env.example` to `.env` in
the stack directory. No Unraid-specific Compose override is needed.

- Set `PUZZARY_DATA_DIR` to a dedicated local appdata directory, such as
  `/mnt/user/appdata/puzzary`. Use an appdata share backed by a suitable
  local pool and keep the database subdirectory on that same persistent path.
- Replace the database password and session secret with distinct random values.
  Keep the environment file readable only to administrators.
- Set `PUZZARY_BIND_ADDRESS` to the Unraid LAN address if accessing from
  another device, choose a free `PUZZARY_PORT`, and set `APP_BASE_URL` to
  the URL the browser uses. If using a reverse proxy, follow the
  [trusted proxy and HTTPS guide](https-tls.md).
- Pull and start the stack. The database remains on the stack's private
  network. Read the first-run setup link as described in the
  [Docker deployment guide](docker-deployment.md#first-start).

Use a different project name, host port, and data directory if testing
alongside an existing install. Keep the data directory writable by the
application and let PostgreSQL manage ownership of its own subdirectory.
Avoid broad permission changes on the appdata share.

## Native Docker Manager

1. Have a reachable PostgreSQL 16 server with a dedicated database and login
   role that can create and migrate its schema. If using another Unraid
   container, add `postgres:16` via **Docker → Add Container**, give it its
   own persistent data directory at `/var/lib/postgresql/data`, and
   configure `POSTGRES_DB`, `POSTGRES_USER`, and a unique
   `POSTGRES_PASSWORD`. Place both containers on an existing user-defined
   bridge network, or use a reachable database on your private network. A
   user-defined bridge allows name resolution without publishing the
   database port. The Puzzary template supplies only the app container.
2. Download
   [puzzary.xml](https://raw.githubusercontent.com/barrelcollector/Puzzary/main/templates/puzzary.xml)
   and place it in `/boot/config/plugins/dockerMan/templates-user/` using
   Unraid's file manager. Open **Docker → Add Container** and select
   **Puzzary** from the user templates.
3. Confirm the versioned repository tag, choose a free host port, and set the
   appdata path. Set **PostgreSQL URL** to the connection URL using
   `postgresql+psycopg://`. For a shared Docker bridge, use the database
   container name and port `5432`. URL-encode special characters in
   credentials. Set **Session secret** to a unique random value and
   **Public base URL** to the LAN or HTTPS URL people will open.
4. Apply the template, then open the container's **WebUI**. Read the one-time
   setup link from `bootstrap-admin-setup.txt` in the appdata directory
   using Unraid's file manager. The container log points to the file. Follow
   the [initial setup wizard](setup-wizard.md). You can install official
   puzzle modules from **Admin → Plugins** and restart the app from the
   Docker tab after installation.

If the app stops or remains unavailable, open **Logs** from the container's
menu. Check database reachability and credentials first, then the appdata
mapping and published port. The default WebUI shortcut uses the mapped HTTP
port. Use the configured HTTPS address when a reverse proxy serves the app.

## Upgrades and backups

Keep a protected backup of the session secret, the Unraid Docker template or
Compose environment, and application files under the appdata path. Make a
logical PostgreSQL dump with `pg_dump -Fc` and verify it with
`pg_restore --list`. Stop the app before taking the filesystem copy if users
may be uploading files or changing modules. For exact backup, restore, and
rollback commands, see the [Docker deployment guide](docker-deployment.md).

To upgrade a native container, edit its **Repository** to the intended
published tag and apply the template with the same data mapping, database,
and secrets. Recreating the app runs pending migrations. Check its logs,
`/health`, and existing data. To roll back after a schema change, restore
the matching database dump and appdata snapshot before starting the older
image.

## Optional Core update installer

The [host updater script](../scripts/puzzary-core-updater.sh) supports a standalone
Docker app named `puzzary`, a dedicated PostgreSQL container named
`puzzary-db`, and a `puzzary-net` bridge. The app uses HTTP on port 8790 with
`<appdata>/data` mounted at `/data` and a host-owned `<appdata>/.env` file.
The database and role are named `puzzary`. The database role must be able to
create and rename databases for rollback. The updater can also use host-defined
container names, bridge, and published port. Compose-managed or customized
containers use the manual upgrade procedure above.

Create `<appdata>/core-updater/requests` and `<appdata>/core-updater/status`.
Keep the containing directory, the status directory, the app environment
file and the script writable only by the host administrator. Give the
application account write access to the requests directory and read access
to status. Configure these two extra mounts and environment variables on the
app container:

| Host path under appdata | Container path | Mode | Environment variable |
| --- | --- | --- | --- |
| `core-updater/requests` | `/run/puzzary-updater/requests` | Read/write | `PUZZARY_CORE_UPDATE_REQUESTS` |
| `core-updater/status` | `/run/puzzary-updater/status` | Read-only | `PUZZARY_CORE_UPDATE_STATUS` |

Set each variable to its corresponding container path. Run the script with the
absolute appdata path as its only argument, from a host scheduler about once
per minute, and capture its output in a host-only log. Keep the script outside
application-writable mounts. Do not pass the Docker socket to Puzzary. The host
worker accepts version tags from the official Core repository, verifies the
downloaded image against the release commit, and installs only newer versions.

Under **Admin → Settings → Core updates**, check for releases on the desired
channel and select **Install update** when it appears. Allow a short outage while
the app is backed up and restarted. Return to the page to see the result. The
updater keeps checked database and file backups and moves the prior app image
to the `puzzary:managed-rollback` tag. If the new app fails its startup checks,
the worker attempts to restore the previous app and data. An interrupted or
failed rollback requires inspecting the host log, saved container, and backups
before clearing the recorded failure. Leave the PostgreSQL container running.

## Community Applications submission

The public Core repository carries the template under `templates/` and
`ca_profile.xml` at its root. Keep the template tag, release metadata, and
Compose default on the same supported version. Before submitting, verify
that the tagged image pulls without registry credentials and the raw XML
and icon links work on the default branch. Claim the public repository, then
validate and scan it in the [Community Applications submission portal](https://ca.unraid.net/submit).
Track submission and reviewer feedback on
[Core #169](https://github.com/barrelcollector/Puzzary/issues/169).
