# STATUS

_Last updated: 2026-12-19_

## Slices

| Slice | State |
| --- | --- |
| 1. Arithmetic + two-month demo, proven by tests (`recon/`) | Done |
| 2. Auth (invites, roles, reset, throttling), real imports (map → preview → confirm), snapshots, corrections | Done |
| 3. Portfolio, review table + filters, evidence panel, follow-up actions, meeting sheet, CSV, email draft | Done |
| 4. Public page, interactive demo, pilot form, staff list, polish, browser tests, docs, CI | Done |

## Last verified (local, PostgreSQL 17 in Docker, Python 3.12 image)

* `manage.py check`: no issues. `makemigrations --check`: no changes.
* `manage.py test`: **73 tests OK**. Pure engine (27) and workspace/HTTP/access/snapshots (46).
* `check --deploy` (DEBUG off): only W021 (HSTS preload is opt-in on purpose).
* Playwright `e2e/`: **5 passed** (public demo and full two-month workspace flow at 1366px and 390px, pilot form).
* Production mode (gunicorn, DEBUG off, manifest static) smoke-tested.
* Backup → restore into a scratch DB: passed.

## Not done / known gaps

* `docker compose` itself was not executed on the dev machine (the Compose plugin isn't installed).
  The same images, env and commands were run with plain `docker run`. The CI workflow hasn't run on GitHub yet.
* No 2FA, no audit export, no per-firm billing/payment. Single firm per user.
* Imports are synchronous (fine up to the 5,000-row limit).
* No accessibility audit with a screen reader; semantics, labels, focus and error summaries were built in but not tested with AT.

## Resume here

Run the app per README. The next product step is customer discovery (PILOT.md), not features.
