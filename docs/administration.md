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
left it blank, the recipient chooses their own. Setup links expire after 24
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

Roles provide reusable permission sets. Per-account allows and denies refine
those sets, with an explicit deny taking precedence. Review the effective
permission preview before saving elevated access.

Built-in accounts are the default. Deployments with an existing identity
provider can optionally configure [OpenID Connect](oidc-sso.md) while retaining
a local administrator recovery path.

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

## API access

API tokens are shown once and stored only as hashes. Give automation accounts
only the permissions they require, and separate read-only printing from content
generation when practical. The running server publishes its exact OpenAPI
schema at `/docs`; common automation patterns are covered by the
[API client guide](api-clients.md).
