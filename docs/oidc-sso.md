# Optional OpenID Connect sign-in

Puzzary's built-in accounts remain the default account system. OpenID Connect (OIDC) is an optional integration for deployments that already operate an identity provider.

## Safety model

- New installations use **Puzzary accounts only** until an administrator deliberately changes the login mode.
- An OIDC provider must complete a signed test login before it can be enabled.
- The local `admin` account and the administrator recovery login remain available in every mode.
- The recommended provisioning mode is **explicit linking**. A user signs in with their existing Puzzary account, opens **Account**, and links the external identity.
- Optional just-in-time (JIT) provisioning uses a configurable default role that must be no more powerful than **Player**. Claim mappings may grant more access only through explicit, audited configuration; high-privilege targets require a separate approval and a manually granted break-glass administrator.
- Accounts are mapped by the validated OIDC `iss` and `sub` pair. Puzzary never merges accounts only because email addresses match.
- Client secrets are encrypted at rest using the server's `SESSION_SECRET` and are never returned by the web UI or API. Back up `SESSION_SECRET` with the application configuration; changing it requires re-entering OIDC client secrets.

## Configure a provider

1. Set Puzzary's public base URL to its HTTPS origin under **Admin > Settings**.
2. Copy the exact callback URL shown under **OpenID Connect Providers**.
3. In the identity provider, create a confidential OIDC client using authorization code flow and PKCE S256. Register only the displayed callback URL.
4. In Puzzary, add the issuer URL, client ID, client secret, and `openid profile email` scopes.
5. Save the provider, select **Test Provider**, complete the identity-provider flow, then enable it.
6. Choose either **Puzzary accounts and single sign-on** or **Single sign-on for users; local admin recovery**.

Provider discovery, authorization, token, user-info, and JWKS endpoints must use HTTPS. HTTP is accepted only for localhost test providers.

## Authentik example

- Application slug: `puzzary-test`
- Provider type: OAuth2/OpenID Connect
- Client type: confidential
- Grant types: authorization code and refresh token
- Redirect URI: the exact callback URL shown by Puzzary
- Scopes: `openid profile email`
- Issuer example: `https://auth.example.com/application/o/puzzary-test/`

## Login modes

- `local`: built-in Puzzary accounts only; this is the default.
- `mixed`: built-in accounts and enabled OIDC providers appear together.
- `oidc`: regular users use OIDC. The local form is hidden behind **Administrator recovery login**, and the server rejects local login for non-administrators.

Logging out ends the Puzzary session. It does not end the identity provider's browser session. Disabling a Puzzary account invalidates its Puzzary sessions.

## JIT provisioning, admission, and access mapping

JIT is independently enabled per provider with **Account provisioning**. On a
first authorized login Puzzary creates one account for the validated issuer and
subject pair. Concurrent callbacks are made idempotent by the database identity
constraint, and later logins always reuse the stored pair. Neither email nor
username is used to find an existing account; use the explicit linking flow for
an existing Puzzary account.

An optional admission claim controls who may sign in. Set a stable claim name
(for example `groups`) and one or more exact allowed values. Authentication and
admission are separate: a valid provider login that lacks an allowed value is
denied before any account is created. In Authentik, add the applicable scope or
property mapping so the configured claim is included in the signed ID token or
UserInfo response.

Claim-to-access mappings match a source claim and exact external identifier,
then grant either a local role or an access group. Access groups bundle one or
more roles and are managed under **Admin > Roles**. Use **Preview claims** to
check admission and effective matches without changing an account. Claim input
is bounded and malformed structures fail closed.

Puzzary currently uses login-only synchronization:

- a present claim is authoritative, so removing a mapped value removes that
  mapping's derived grant at the next login;
- a missing claim is treated as unavailable, not empty, so existing grants from
  that claim are preserved;
- manual roles and manual access-group memberships are stored separately and
  are never removed by claim synchronization;
- each mapping has its own managed grant, so overlapping mappings remain
  deterministic;
- display-name and verified-email refresh are separate opt-in settings.

The user security page shows managed grants and the latest mapping result. The
provider page shows recent allowed and denied decisions using a one-way subject
hash. Mapping audits contain claim names, configured identifiers, target IDs,
and counts, but never tokens, raw subjects, or complete login claim payloads.

## Session logout and identity deactivation

Each saved provider displays two provider-specific URLs in **Admin > Settings**:

- Configure the **Back-channel logout URL** as the provider's OIDC back-channel
  logout URI. Puzzary validates the signed logout token and revokes that user's
  browser sessions. Replayed logout token IDs are ignored.
- Configure the **Lifecycle webhook URL** when disabled identities must lose
  access immediately. Save a random secret of at least 32 characters in
  Puzzary, enable lifecycle synchronization, and send the same value as
  `Authorization: Bearer <secret>` from the identity provider. Puzzary encrypts
  the saved secret and never displays it again.

The lifecycle endpoint accepts this JSON contract:

```json
{
  "event_id": "the-provider-event-uuid",
  "issuer": "https://auth.example.com/application/o/puzzary",
  "subject": "the-exact-oidc-sub-value",
  "active": false,
  "occurred_at": "2026-11-29T18:30:00Z"
}
```

Events match only the stored issuer and subject. Event IDs and subjects are
hashed in Puzzary's lifecycle audit records; duplicate and out-of-order events
do not repeat account changes. Events can be delivered up to seven days late,
and future timestamps beyond five minutes are rejected.

For authentik, use a Generic Webhook notification transport and a header
mapping that adds the bearer secret. Use a body mapping that emits the contract
above from the notification event. Authentik's default hashed-user-ID OIDC
subject is its stable user `uid`; if the provider uses another Subject mode,
the mapping must emit the exact `sub` stored when the identity was linked.
Filter the notification rule to user activation/deactivation events and test
both directions before relying on it. Also select Back-channel as the OAuth2
provider's logout method and copy Puzzary's back-channel URL into authentik.

By default, deactivation disables the entire linked Puzzary account and revokes
all browser sessions, the account API token, private feed tokens, and push
subscriptions. An administrator can instead retain fresh local-password access;
existing sessions and credentials are still revoked and OIDC remains blocked.
Local-only accounts are never affected. Reactivation permits a fresh login but
never restores old sessions or tokens. A Puzzary account manually disabled by
an administrator is never re-enabled by an external event.

Puzzary does not persist identity-provider access or refresh tokens after the
authorization callback, so there are no stored OIDC refresh tokens to revoke.

Lifecycle delivery is event-driven. Expected revocation latency is the identity
provider's webhook delivery time plus normal request processing; Puzzary does
not disable users merely because the provider is temporarily unreachable.

## API

Administrators with `settings.manage` can use:

- `GET /api/admin/oidc/providers`
- `POST /api/admin/oidc/providers`
- `PATCH /api/admin/oidc/providers/{id}`
- `DELETE /api/admin/oidc/providers/{id}`
- `POST /api/admin/oidc/providers/{id}/test`
- `POST /api/admin/oidc/providers/{id}/mappings`
- `PUT /api/admin/oidc/providers/{id}/mappings/{mapping_id}`
- `DELETE /api/admin/oidc/providers/{id}/mappings/{mapping_id}`
- `POST /api/admin/oidc/providers/{id}/preview`
- `GET /api/admin/access-groups`
- `POST /api/admin/access-groups`
- `PUT /api/admin/access-groups/{group_id}`
- `DELETE /api/admin/access-groups/{group_id}`
- `PUT /api/admin/oidc/settings`

Provider responses are redacted and never include client secrets. The test endpoint returns an authorization URL that must be completed interactively in a browser.

## Recovery

Open `/login?local=1` to reach the local administrator form. Keep at least one active local administrator with a tested password. In single-sign-on-only mode, regular users must retain at least one linked identity; in mixed mode, a local password or another linked identity is sufficient.
