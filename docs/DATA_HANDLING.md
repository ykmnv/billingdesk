# Data handling, retention and recovery

BillingDesk is a pilot. It has **no certifications** (no SOC 2, no ISO 27001). Read
"Before accepting confidential data" below before importing real client exports.

## What is stored

| Data | Where | Kept |
| --- | --- | --- |
| Uploaded CSV bytes | Process memory only (`MemoryFileUploadHandler`, ≤2 MB) | Discarded immediately after parsing; never written to disk |
| Parsed preview rows | `desk_importdraft` | Until confirm or cancel, or 60 minutes (deleted on next import and by `purge_import_drafts`) |
| Normalized changes and billing lines | `desk_changerow`, `desk_billingrow` per snapshot | Until the client is deleted |
| Findings, review threads, notes | `desk_finding`, `desk_reviewthread`, `desk_reviewactivity` | Until the client is deleted |
| Source file names | `desk_snapshot.changes_label/billing_label` | Shown as evidence labels; until the client is deleted |
| Pilot requests | `public_pilotrequest` | Staff-only; delete in admin when no longer needed |
| Invitation tokens | SHA-256 hash only | Indefinitely (useless after use/expiry) |
| Sessions (incl. public demo state) | `django_session` | Demo: 2 hours; signed-in: 10 hours. Run `manage.py clearsessions` daily |

Never logged: request bodies, uploaded content, amounts, file names, client details,
invitation and reset tokens (URL tokens are redacted by `desk.logging.ScrubFilter`;
gunicorn access logs are off by default).

## Client deletion

Owners delete a client at **Clients → client → Delete client**, typing the client's
name to confirm. Deletion runs in one transaction and removes projects, contracts,
every snapshot version, imported rows, findings, review notes and saved mappings.
It does not reach backups; backups age out by the rotation below.

## Backups

* `scripts/backup.sh` writes a compressed `pg_dump` custom-format file with mode 600.
* Suggested rotation for a pilot: daily, keep 14 days, stored encrypted off-host.
  Deleted clients therefore disappear from backups within 14 days. Tell pilot firms this.

## Restore test

`scripts/restore_test.sh <dump>` restores into a scratch database
(`billingdesk_restore_test`), prints row counts, runs a sanity query, and drops the
scratch database. It never touches the live database. Run it monthly and after any
schema change. Last run during development: 2026-12-19, passed (13 snapshots,
61 findings, 17 activity rows restored).

## Before accepting confidential data

Review these items before a pilot firm uploads real exports:

1. Hosting: managed PostgreSQL with encryption at rest, TLS everywhere
   (`DJANGO_BEHIND_TLS_PROXY=1`), and a private network between app and DB.
2. Secrets: `DJANGO_SECRET_KEY` and DB credentials from a secrets manager, never in the repo.
3. Email: a transactional provider for invitations and resets only, with SPF/DKIM.
4. Access: staff superusers limited to founders, 2FA on hosting and email accounts
   (BillingDesk itself has no 2FA yet).
5. Admin: consider `BILLINGDESK_ADMIN_ENABLED=0` in production; admin never shows client financial data.
6. A short written agreement with each pilot firm: purpose, retention, deletion on
   request, sub-processors (host, email), breach notification, no use of their data for anything else.
7. Start with redacted exports where possible; confirm with the firm that their client
   agreements allow sharing billing exports with a processor.
8. Schedule `purge_import_drafts` hourly and `clearsessions` daily.
