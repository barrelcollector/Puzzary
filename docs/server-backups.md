# Server backups and migration

Open **Admin → Backups** with an account that can manage server settings and roles. Use the server's HTTPS address for backup operations. Choose a unique passphrase of at least 12 characters, create the archive, and download it from **Saved backups**. Keep an off-host copy. Keep the passphrase and the source server's `SESSION_SECRET` in separate protected storage.

To automate encrypted backups, enable **Scheduled backups**, set a UTC hour and choose how many scheduled archives to retain. Puzzary runs at most once per UTC day after that hour while the app is running. Retention applies to scheduled archives after a successful run. Manual and recovery archives can be downloaded or deleted individually. The scheduling passphrase is stored encrypted using the instance secret. The schedule page shows the last attempt and its result.

## What an archive includes

| Data | Treatment |
| --- | --- |
| Puzzles, definitions, publication state, series, collections when present, word banks, and themes | Included as logical database records. |
| Accounts, roles, linked SSO identities, puzzle progress, notifications, activity and audit history | Included as database records. Existing puzzle and user IDs are preserved. |
| Uploaded puzzle photos and thumbnails | Included. Photo paths are remapped to the target upload directory. |
| Module settings and registered plugin data stored in application tables | Included. The manifest records loaded puzzle and content package versions. Install matching trusted packages on the target before restore. |
| Password hashes, passkey and TOTP enrollment, persistent API and feed token hashes, saved SMTP/OIDC/plugin credentials, and other database secrets | Included inside the encrypted archive. Settings already encrypted by Puzzary still require the source instance secret. Passkeys remain bound to their registered site. |
| Active logins, one-time authentication state, push subscriptions, and backup schedules | Browser sessions and guest session credentials are invalidated. Password reset and email verification tokens, authentication challenges, and push subscriptions are cleared. Configure new schedules after restoration. |

The archive excludes host-managed files such as Docker configuration, `.env`, certificates, PostgreSQL files, installed plugin executables, and unrelated files in appdata. Keep those deployment inputs separately. The archive also excludes prior backup files and temporary previews.

## Restore or move an instance

1. Start a clean target with a new data directory/database, one bootstrap administrator, and the same Puzzary database revision. Set its public URL and use the same `SESSION_SECRET` as the source. Install the exact plugin packages listed by the preview when it reports a mismatch.
2. Sign in on the target and upload the `.pzyb` file in **Restore from a backup**. Enter its passphrase and select **Preview restore**. The preview authenticates the archive, checks the schema and package versions, and lists record counts and conflicts.
3. Verify that you know a password-enabled administrator login from the source. Use an idle target. Enter the passphrase and type **RESTORE**. This replaces the target's database records, including the bootstrap account and default content. The target public URL is preserved. Puzzary selects local sign-in when the source and target URLs differ so you can update and verify SSO on the new address.
4. Sign in with the restored account. Check library records, photos, settings, themes, and plugin availability. Re-enroll site-bound passkeys, re-subscribe to push notifications, and reissue expired or one-time links as needed. Verify external services before enabling them on the new address.

The target takes an encrypted recovery snapshot before the replacement. Database changes and the success audit entry commit together. A failed restore rolls back the database and discards the files staged for that attempt. If the process is interrupted abruptly, PostgreSQL or SQLite rolls back the open transaction. An interrupted attempt can leave an unreferenced `.restore-*` directory under uploads. Verify that no restored photo record points to it before removing it. Keep the recovery archive until after the restore checks pass.

For a schema mismatch, restore using the matching source revision first and then upgrade the restored installation through Puzzary's normal migrations. The logical format can move across SQLite and PostgreSQL when the schema and module requirements match. Use the existing puzzle and word-bank import/export tools for selective transfers into a populated instance.

## Format, storage, and operations

- The versioned `puzzary.server.backup.v1` manifest records the source app version, Alembic revision, plugin versions, SHA-256 checksums, entry sizes, and row counts. Puzzary derives an AES-256-GCM key from the passphrase using scrypt with a fresh salt. It authenticates the complete archive before reading its contents.
- A consistent database read transaction captures records. Photos use the paths recorded by that snapshot. The operation fails if a referenced photo is missing or removed during the backup, so it can be retried.
- In a standard Docker setup the encrypted archives live in `/data/server-backups`, beside the upload directory. Scratch files for compression and verification use private temporary files on that volume. Allow enough free space for both the encrypted archive and temporary work. The in-app limit is 512 MiB per encrypted archive and 2 GiB of uncompressed entries. Use [host-side backups](docker-deployment.md#database-backup) for larger installations, for external infrastructure, or when the app is unavailable.
- Backups and restores are logged in the permission audit log. The installed server's `/docs` describes the **Backups** API, including creation, download, scheduling, preview, and confirmed restore. API requests require an administrator token with `api.use`; browser mutations use session authentication and CSRF protection.
