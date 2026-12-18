# Decisions (record of defaults chosen without asking)

1. **New repository** at `~/Projects/billingdesk`; no existing project to preserve.
2. **No HTMX.** About 200 lines of vanilla JS cover the evidence panel, copy button and navigation
   selects, and every feature works without JS. This avoids vendoring a library and keeps a strict CSP.
3. **One firm per user** (`Membership.user` is one-to-one). Simplest correct model for a pilot.
4. **Review state on a `ReviewThread` keyed by (contract, stable key)**, separate from per-snapshot
   `Finding` rows. History and assignment survive month rollover, and calculations stay immutable.
5. **"Future-dated" means after the cutoff or after today.** Exports must cover history *through* the cutoff.
6. **Blank `change_id` on a billing line is an error** ("exclude base contract lines").
7. **Cumulative/net detection** is header-based (blocking) plus a running-total heuristic (warning).
   Data alone cannot prove an amount is cumulative.
8. **Billing against a pending/rejected/void change** counts as billing without an approved change.
9. **Near matches** use a loose key (case, punctuation, common CO prefixes, leading zeros). It is
   used only to route both references to manual review.
10. **History discrepancies** are excluded from dollar totals and carried forward until reviewed.
11. **Earlier cutoffs lock** when a later one is confirmed, including corrections, per the pilot rule.
12. **Public demo** computes from the real fixture CSVs with the same functions, and stores review
    actions in the session (2-hour expiry, reset button). It never touches workspace tables.
13. **Portfolio freshness:** *overdue* = next cutoff passed without an import for it; *stale* = last import
    more than 35 days before the next cutoff; *missing* = no import.
14. **Pricing shown publicly** ($149 / month / 5 clients) to test willingness to pay honestly. No scarcity.
15. **File-based email in development** (`var/mail/`), so tokens never appear in console logs.
16. **Database cache** for throttles so limits hold across gunicorn workers without Redis.
17. **Django admin excludes financial models** so the admin can't bypass client permissions.
