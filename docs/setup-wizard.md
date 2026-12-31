# First-run setup wizard

A fresh Puzzary installation uses two connected safeguards:

1. The application writes a one-time initial-administrator setup link to
   `/data/bootstrap-admin-setup.txt`. Possession of that console-accessible file
   is the ownership proof; no anonymous browser can create the administrator.
2. After the password is set, the authenticated administrator enters the
   first-run wizard to configure and check the instance.

The password token is hashed in the database, expires after 24 hours, succeeds
only once even when submitted concurrently, and is removed from the delivery
file after use. The wizard never creates or replaces the initial administrator.

## Wizard steps

- **Welcome:** verifies the database, writable application storage, public URL,
  administrator password, module availability, and email readiness.
- **Instance:** saves the displayed instance name, canonical public base URL,
  IANA timezone, and packaged interface language.
- **Authentication:** selects local, mixed, or SSO-only sign-in. An optional
  OpenID Connect provider draft can be saved with an encrypted secret; it must
  still be tested and enabled before an SSO login mode can be selected.
- **Registration:** configures optional public registration, safe default role,
  optional email verification, encrypted SMTP credentials, and a test email.
- **Modules:** reports installed and loaded puzzle packages and links to the
  module management page. This step also offers the optional [Demo Mode](demo-mode.md)
  switch. Demo puzzle selection and limits are managed in Server Settings.
- **Review:** repeats readiness checks, summarizes the choices, and marks setup
  complete.

Progress is stored in the server database after each successful step, so the
wizard resumes after a browser interruption or application restart. Passwords
and client secrets are never placed in URLs or browser-side resume state.

## Existing installations and recovery

On the first startup containing this feature, Puzzary classifies the instance
once. A database that already has a usable administrator is marked complete and
is not forced through onboarding. Losing a setup-status setting later cannot
reopen the initial administrator claim because the existing password and
account state are authoritative.

After setup, an administrator with server-settings permission can open
**Admin > Settings > Configuration checklist**. This revisit mode can update
non-destructive settings and rerun readiness checks, but it cannot recreate the
initial administrator or reset authentication ownership.

Transport certificate paths, trusted-proxy ranges, secure-cookie overrides,
and other environment-owned settings still require deployment configuration
and an application restart. The wizard reports the effective public URL and
links to the relevant administrator pages rather than storing deployment
secrets in the browser.
