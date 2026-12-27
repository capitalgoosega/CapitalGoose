# Database backups

A Railway cron service (`db-backup`) builds this folder and runs `backup.sh` every night at
07:17 UTC (2:17 AM Eastern). Each run:

1. dumps the production database with `pg_dump` (Postgres 18, custom format),
2. checks the dump can be read and has table data,
3. encrypts it with GPG (AES-256) using `BACKUP_PASSPHRASE`,
4. uploads it to the `cg-db-backups` bucket (a separate storage service, in Virginia; the
   database lives in California), and checks the uploaded size,
5. deletes daily copies older than 35 days. The copy from the 1st of each month is also kept
   under `monthly/` for a year.

Uploaded documents are stored in the database already encrypted with `DOCUMENT_ENCRYPTION_KEY`,
so a backup holds them encrypted twice. **To restore documents you need both the backup
passphrase and `DOCUMENT_ENCRYPTION_KEY`.** Keep a copy of both somewhere outside Railway
(a password manager), since a backup is useless without them.

A failed run shows as a failed deployment of `db-backup` in Railway.

## Variables on the db-backup service

| Name | Value |
|---|---|
| DATABASE_URL | `${{Postgres.DATABASE_URL}}` |
| S3_ENDPOINT, S3_BUCKET, S3_REGION | `${{cg-db-backups.ENDPOINT}}`, `${{cg-db-backups.BUCKET}}`, `${{cg-db-backups.REGION}}` |
| S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY | `${{cg-db-backups.ACCESS_KEY_ID}}`, `${{cg-db-backups.SECRET_ACCESS_KEY}}` |
| BACKUP_PASSPHRASE | long random string, set once; never change it without keeping the old one |

## Restoring

Download a file from the bucket (Railway dashboard, bucket, Files), then on a machine with
Postgres 18 tools:

```sh
gpg --decrypt capitalgoose-2026-12-27T0717Z.dump.gpg > db.dump      # asks for BACKUP_PASSPHRASE
pg_restore --list db.dump | head                                    # look before restoring
# Restore into a NEW, empty database first and check it, before touching production:
pg_restore --no-owner --no-acl --dbname "postgresql://...new-db..." db.dump
```

Then point the app's `DATABASE_URL` at the restored database (or restore into production's
database after taking a fresh dump of it).
