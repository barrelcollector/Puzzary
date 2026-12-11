# Changelog

Puzzary follows [Semantic Versioning](https://semver.org/). This file records
user-visible changes to the core application. Puzzle modules and integrations
are versioned independently in their own repositories.

## [Unreleased]

### Added

- Offline puzzle auto-downloads with saved simple filters and advanced rules.
  From the Offline library, choose this device or your account for a rule or
  an individual puzzle. Account-wide requests also work through the API.
  Devices download eligible puzzles when Puzzary is open and online.
- Guest share previews for eligible puzzles, series, and collections, plus
  admin access to guest links and recorded guest solve activity.

## [0.1.0-beta.2] - 2026-12-04

### Added

- A secure, resumable first-run setup wizard with instance, authentication,
  registration/email, module-health, and readiness steps plus an administrator
  configuration-check mode for established servers.
- Optional, administrator-controlled public account registration with optional
  email verification, safe default roles, web and API signup, abuse controls,
  audit history, and explicit separation from OpenID Connect identity linking.

- Native passkeys and MFA, password recovery, and email or link invitations for
  local accounts.
- Core release notifications with configurable GitHub checks and prerelease support.
- Install options for Docker Compose and Unraid Docker Manager.
- Offline solving for supported puzzles, with per-puzzle controls for offline access.
- Opt-in public social previews for puzzles and series.
- Responsive library previews, player progress, and custom thumbnail uploads.

### Changed

- Puzzle implementations, templates, browser assets, module-specific guides,
  and packaged content now have one canonical home in the official package
  repository. Core loads installed packages and reports missing modules without
  silently substituting a core implementation.

- Faster admin pages and less background polling across open tabs.
- In-place validation and styled error pages for browser workflows.
- Group Solve moderation and spectator controls, plus blank and current-state printing.

## [0.1.0-beta.1] - 2026-11-20

### Added

- First-run administrator setup without a universal default password.
- An independently installable catalog of official puzzle types.
- Web and API workflows for puzzle generation, play, progress, groups,
  publishing, printable PDF/PNG output, uploads, themes, feeds, notifications,
  permissions, OIDC sign-in, and module management.
- Portable core CI, dependency auditing, Python security scanning, and a
  full-history secret scan.
- Apache-2.0 licensing, contribution guidance, security policy, and public-beta
  deployment documentation.

### Release status

- Public beta. Back up the PostgreSQL database and application data before
  upgrading.

[Unreleased]: https://github.com/barrelcollector/Puzzary/compare/v0.1.0-beta.2...HEAD
[0.1.0-beta.2]: https://github.com/barrelcollector/Puzzary/releases/tag/v0.1.0-beta.2
[0.1.0-beta.1]: https://github.com/barrelcollector/Puzzary/releases/tag/v0.1.0-beta.1
