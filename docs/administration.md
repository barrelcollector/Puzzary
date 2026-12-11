# Administering Puzzary

The web interface under **Admin** is the primary management surface. The API
supports automation but does not replace a required web workflow.

Fresh installations continue from the console-delivered administrator link into
the [first-run setup wizard](setup-wizard.md). After completion, administrators
can rerun its non-destructive readiness checks from **Admin > Settings >
Configuration checklist**.

## Accounts, roles, and sign-in

Puzzary does not enable public self-registration by default. Administrators
create and deactivate accounts, issue one-time password setup links, revoke
sessions, and rotate API tokens under **Admin > Users**. Deployments that want
verified public signup can enable and configure [public account
registration](public-registration.md) under **Admin > Settings**. Do not remove
the last active account with the permissions needed to administer users, roles,
and server settings.

In **Add User**, enter a username and password to create the account immediately.
Leave the password blank to create a one-time setup link. After creating it,
choose **Copy link** or **Share via email**. An email address is required only
for email delivery. If you entered a username, the recipient keeps it. If you
left it blank, the recipient chooses their own. An email address you set is shown
as read-only during setup and stays on the account. Setup links expire after 24
hours and work with public self-registration off.

API clients can set `email` and `email_invite` on `POST /api/users` to have
Puzzary send the link and check `invite_email_sent` in the response.

To delete an account, open it under **Admin > Users**, expand **Delete user**,
and confirm. This clears the user's login credentials, email, and account
access, and retains authored puzzles and activity under a deleted-user label.
Use **Enabled** in the profile for a reversible suspension. Deletion requires
both user-disable and role-management permissions and cannot delete the signed-in
account or the last active administrator. Authorized API clients can use
`DELETE /api/users/{id}`.

When SMTP and the Public Base URL are configured, **Forgot password?** appears
on the local sign-in form. Active accounts with a local password and a
verified email address can request a 30-minute, single-use reset link.
Public registration can remain off. Resetting a password ends the user's
existing browser sessions. Users who sign in through an external identity
provider recover their account there.

Roles provide reusable permission sets. Per-account allows and denies refine
those sets, with an explicit deny taking precedence. Review the effective
permission preview before saving elevated access.

Built-in accounts are the default. Deployments with an existing identity
provider can optionally configure [OpenID Connect](oidc-sso.md) while retaining
a local administrator recovery path.

### Passkeys and multi-factor authentication

Open **Account > Sign-in security** shortly after signing in locally. Add a
passkey for passwordless sign-in, a physical security key for verification
after a password, or a TOTP authenticator app. A compatible FIDO2 hardware key
can also be enrolled as a passwordless passkey if it supports discoverable
credentials and user verification such as a PIN. For a TOTP app, scan the QR
code or use the manual setup key, then enter a code to confirm enrollment.

You can register multiple authenticators and choose which verification method
appears first after entering a password. Once you enroll, password sign-in
requires an additional factor for your account. Generate recovery codes and
save them securely when displayed. Each works once with your password, and
generating a new set invalidates the previous set. A password reset by email
preserves your enrolled authenticators and still requires MFA at sign-in.

In **Admin > Settings > Local MFA policy**, set enrollment to optional,
required for all local accounts, or required for selected roles. Role selection
includes roles inherited through access groups. The grace period gives users
time to enroll before they must do so to finish signing in. An enrolled user
subject to the policy must add a replacement before removing their last
authenticator. The identity provider manages MFA for SSO sessions. Authorized
API tokens continue to work under their assigned permissions.

If a user loses their authenticators and recovery codes, an administrator with
user reset and role-management permissions can open that user's **Security**
tab and require new authenticator setup after a recent local sign-in. This
action is audited, revokes browser sessions, and clears the old authenticators
and codes. Confirm the user's identity before initiating recovery. The user
must prove control of their local password and register an authenticator before
regaining access.

Set **Public Base URL** to the HTTPS origin users open in their browsers. With
a reverse proxy, use the browser-facing HTTPS address even if it forwards to
Puzzary over HTTP on a private network. A LAN-only install can use a local DNS
hostname and an HTTPS certificate trusted by its clients. HTTP on
`localhost` is supported for development. A hostname change requires
re-enrolling WebAuthn credentials for the new hostname. Keep a TOTP
authenticator or recovery codes available for the move. Keep the instance's
session secret with its protected backups so Puzzary can decrypt stored TOTP
secrets after a restore.

## Puzzle version history

Open **Admin > Puzzles > Version history** to preview a recorded version, compare
it with another version, or restore it. The puzzle editor accepts an optional
change note. History records the editing account and publication state at the
time of each save. A scheduled puzzle becomes public at its existing publish
time, even if its latest recorded revision says **Scheduled**.

Edits to published puzzles take effect when saved. Restoring appends a revision
while retaining the current publication, schedule, archive, visibility, offline,
and access settings. Restoring a non-draft puzzle requires publish permission.
Select **Compare** to review content changes before applying a restore.

Compatible edits keep current attempts, saves, and Group Solve state. Changes to
playable content or answers start a new play version, retain earlier attempts
and saves as historical records, and require players to reload. Close any active
Group Solve session using the puzzle before saving an incompatible edit. This
also applies to puzzles that the session visited earlier. A closed session
keeps its revision reference and can no longer load its board after an
incompatible edit.

Older puzzles acquire a baseline snapshot on the first recorded edit or gameplay
write. Preexisting activity without a recorded revision is preserved with its
original play version. Revision snapshots are compressed and retained until the
puzzle is deleted. History covers the puzzle definition and its settings.
Custom thumbnail files and guest-link settings have their own management
controls. Access secrets and raw historical solutions are excluded from the
history views.

## Share links and guest activity

Enable **Public sharing preview** for a published puzzle to share its title,
puzzle type, and safe thumbnail in messaging apps. Public puzzle URLs and
eligible guest links use the same preview. Guest links for unlisted or
password-protected puzzles use the site preview, and the public card URLs
never contain the guest token. An opted-in series and a public collection
have their own preview URLs. Collections can use their public cover.

Use **Admin → Puzzles → Guest share links → Link and activity** to recover an
active URL. An older link stored only as a hash becomes recoverable after a
new guest joins with it. Expired and revoked links retain their history.
Admins with activity review permission can open a guest to see saved progress,
answer checks, and completed solve snapshots, including solves before a reset.
These records are for solo guest play through a link. Signed-in and Group Solve
activity use their existing histories.

External crawlers need to reach the configured public HTTPS URL and its image.
Telegram and other platforms may reuse a previously cached preview.

## Puzzle modules

Puzzle implementations and optional content packages are installed under
**Admin > Plugins**. Use **Update All Modules** to install or update the official
catalog, or install a reviewed GitHub release or ZIP with its published SHA-256
digest. Each puzzle module can be enabled, disabled, or updated independently.

Module code runs with the same process access as Puzzary. Install only trusted
packages. A restart is required after installing, updating, uninstalling, or
restoring executable module code. The
[official module repository](https://github.com/barrelcollector/puzzary-official-plugins)
contains the maintained puzzle catalog; the [module contract](puzzle-modules.md)
documents third-party packaging and lifecycle rules.

## Library content

Administrators can create and organize puzzles, categories, tags, word banks,
and vocabulary records. Word-bank and dictionary management are shared core
services used only by modules that declare those source requirements; puzzle
implementations and packaged vocabulary data are not bundled into core.

Use the web import preview before committing external word-bank data. It shows
mapping, duplicate handling, warnings, attribution, and rejected rows. See the
[word-bank transfer guide](word-bank-imports.md) for supported formats and
network security limits.

The puzzle administration list is paginated in the database. Search, status,
type, sorting, and page-size controls apply to the full matching library rather
than only the visible page. Puzzle tags appear as removable chips; **Add Tag**
opens a keyboard-accessible search that requests at most 20 tags at a time.
This avoids embedding the complete tag catalog in every puzzle card.

Administrators can switch between **New** and **Old** layouts from the admin
navigation. The preference is stored per account. Both layouts use the same
paginated queries, permissions, forms, and actions; the Old layout remains
available for comparison until its removal is explicitly approved.

The [admin performance benchmark](admin-performance.md) records query limits
and comparable timings for small and large libraries and concurrent tabs.

The large-library regression fixture uses 65 puzzles and 40 tags. The previous
puzzle page rendered all 65 puzzle cards and up to 2,600 tag checkboxes in its
initial response. The default page now renders 25 puzzle cards (10 in the
fixture's strict check), no unassigned tag catalog, and no more than 20 tag
search results per request. The fixture also checks filtering across the full
library, responsive layout classes, and persisted layout selection.

Portable puzzle imports carry a one-use browser request identifier. Retrying a
request after the server committed data but failed to render its response
returns the existing imported puzzle instead of creating a second copy—even
when **Import as copy** was selected. Import summaries distinguish imported,
unsupported, and duplicate rows and retain actionable parse errors.

## Publishing and print output

Publishing tools assemble printable puzzles and text sections into ordered
issues. Publishing freezes the print snapshots used by that issue so later
puzzle or module changes do not silently alter the published edition. See
[publishing and printing](publishing-and-printing.md).

## Appearance, feeds, and notifications

- Manage the server default and portable custom themes under **Admin > Themes**.
  See [appearance themes](appearance-themes.md).
- Users create their own revocable private feeds; see
  [RSS and Atom feeds](rss-atom-feeds.md).
- Browser notification delivery requires HTTPS outside localhost; see
  [browser notifications](browser-notifications.md).

**Admin → Settings → Core updates** checks published GitHub releases in the
background and shows the installed version and release notes. Automatic
checks default to every 24 hours on the stable channel. Administrators can
include prereleases, change the interval, check manually, or dismiss the
dashboard notice for the available version. Checks send a request to the
official releases API using a fixed user agent. The previous result remains
visible during an outage. For a network-isolated installation, disable
automatic checks in the UI or set the initial environment default
`PUZZARY_CORE_UPDATE_CHECKS=false`.

On installations with the [host updater](unraid.md#optional-core-update-installer),
**Install update** appears when a newer release is available. It sends the chosen
version to the host and shows the status on this page. The host validates the
release, takes backups, and restarts Puzzary. The corresponding admin-token
endpoints are `GET /api/core/updates` and `POST /api/core/updates/install`
with a JSON body such as `{"target":"v0.1.0-beta.3"}`.

## API access

API tokens are shown once and stored only as hashes. Give automation accounts
only the permissions they require, and separate read-only printing from content
generation when practical. The running server publishes its exact OpenAPI
schema at `/docs`; common automation patterns are covered by the
[API client guide](api-clients.md).
