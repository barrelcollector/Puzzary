# Public demo server

The demo runs on its own Linux host and uses a disposable PostgreSQL database and appdata directory. The login page offers one-click sign-in to four demo accounts. Publisher opens Puzzary's creation and puzzle management screens. Player browses the library and can start a live Group Solve. Guest can browse and play sample puzzles. Moderator opens a read-only room and can inspect its controls. The demo boundary protects published puzzles, account settings, and server configuration.

Choose a puzzle on the login page, in the Player library, or in the Group Solve lobby. Select **Start live Group Solve**, then copy the invite link. Up to six browsers can share a Maze, Sudoku, or Minesweeper board and see each other's moves and cursors for 45 minutes. Selecting the same puzzle again resumes your existing room. Invites sign visitors into the Player account when needed. Each browser receives a distinct participant in the room. Live rooms are invite-only and removed when they expire or the server resets. Solo play is separate and also temporary.

## Prepare a new deployment

Use Docker Engine with Compose, Bash, OpenSSL, and systemd. Start with 2–4 GB RAM and 40 GB of disk space. The Compose example caps application, database, and HTTPS proxy memory. Build or pull the intended Core image and keep its revision fixed. Use a dedicated hostname resolving to this host with TCP ports 80 and 443 reachable.

Copy the contents of `deploy/server-demo` to `/opt/puzzary-public-demo` on the dedicated host. From that directory, run:

```sh
sudo bash prepare.sh demo.example.org puzzary:your-verified-revision
sudo bash reset.sh capture
sudo install -m 0644 puzzary-server-demo-*.service puzzary-server-demo-reset.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now puzzary-server-demo-reset.timer puzzary-server-demo-operator.service
sudo docker compose up -d edge
```

The preparation command generates secrets, installs three checksum-verified official modules, and starts the app and database on an internal Docker network. Caddy alone publishes public ports. Capture the baseline before starting Caddy so the snapshot contains no visitor sessions. Puzzary requires the explicit demo flag and matching identities in the database and data directory. It refuses to start a normal server against demo storage. Build a new production deployment from clean storage if you want to self-host.

## Reset the demo

The host timer runs at 04:00 UTC daily. To open the operator page, connect through an SSH tunnel:

```sh
ssh -N -L 8780:127.0.0.1:8780 your-operator@demo.example.org
```

Open `http://127.0.0.1:8780`. Sign in as `operator` with the value of the root-only `operator-password` file in the deployment directory. Confirm **Reset Demo Server** to restore the baseline. Visitors cannot access this page. Each visitor can separately reset their own puzzle progress.

The reset validates database, file, and image identities and serializes maintenance with a host lock. It temporarily stops the app, restores PostgreSQL in a transaction, replaces writable files, and waits for health before serving traffic again. If interrupted, the operator can rerun the same reset service. Inspect `journalctl -u puzzary-server-demo-reset.service` if recovery is needed. A baseline belongs to one Core image and schema. Build a fresh isolated deployment and capture a new baseline when upgrading.

Registration, SMTP, external sign-in, push, arbitrary module installation, and public uploads are outside the demo surface. The host keeps app and database ports private, applies request and session limits, and rotates container logs. Watch memory and disk use when increasing the visitor limit.
