"""Month-over-month comparison.

Each import is a complete snapshot. We never add the prior snapshot's totals;
we compare the two snapshots record by record, keyed by the stable scoped
change ID (and application/line for billing lines).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .engine import BALANCED, HISTORY, KIND_LABELS, Evidence, Finding, Result, compute_totals
from .records import BillingRecord, ChangeRecord
from .values import money

NEW = "new"
CARRIED = "carried"
CHANGED = "changed"
RESOLVED = "resolved"
BALANCED_CMP = "balanced"

COMPARISON_LABELS = {
    NEW: "New",
    CARRIED: "Carried forward",
    CHANGED: "Changed",
    RESOLVED: "Resolved",
    BALANCED_CMP: "Balanced",
}


@dataclass(frozen=True)
class PriorFinding:
    """Minimal view of a finding from the previous confirmed cutoff."""
    key: str
    kind: str
    amount_under_review: Decimal | None
    approved_amount: Decimal | None
    issued_total: Decimal
    line_keys: tuple[str, ...]

    @classmethod
    def from_finding(cls, f: Finding) -> "PriorFinding":
        return cls(f.key, f.kind, f.amount_under_review, f.approved_amount, f.issued_total, tuple(f.line_keys))


def history_findings(prior_changes: list[ChangeRecord], prior_lines: list[BillingRecord], prior_cutoff: dt.date,
                     changes: list[ChangeRecord], lines: list[BillingRecord]) -> list[Finding]:
    """Flag prior records that disappeared or changed. Never resolve silently."""
    out: list[Finding] = []
    current_changes = {c.change_id: c for c in changes}
    for prior in sorted(prior_changes, key=lambda c: c.change_id):
        if prior.change_id not in current_changes:
            out.append(Finding(
                f"history:change:{prior.change_id}", prior.change_id, HISTORY,
                prior.amount if prior.status == "approved" else None, Decimal("0.00"), Decimal("0.00"), None, None,
                True,
                f"Source record missing: change {prior.change_id} ({prior.status}, {money(prior.amount)}) was in "
                f"the {prior_cutoff} export but is not in this one.",
                [f"Prior export ({prior_cutoff}), row {prior.row}: {prior.status} {money(prior.amount)}",
                 "Current export: no record", "Not counted in totals until reviewed."],
                f"Change {prior.change_id} was in the {prior_cutoff} changes export but is missing now. "
                "Was it voided or removed, and is there documentation?",
                [Evidence("changes", prior.row, prior.change_id, prior.status, prior.amount, prior.approved_on,
                          note=f"Prior export ({prior_cutoff})")],
                prior.description))
    current_lines = {(l.application_id, l.line_id): l for l in lines}
    for prior in sorted(prior_lines, key=lambda l: (l.application_id, l.line_id)):
        if prior.status != "issued" or prior.period_end > prior_cutoff:
            continue
        now = current_lines.get((prior.application_id, prior.line_id))
        label = f"{prior.application_id} / {prior.line_id}"
        prior_ev = Evidence("billing", prior.row, prior.change_id, prior.status, prior.period_gross,
                            prior.period_end, prior.application_id, prior.line_id, False,
                            f"Prior export ({prior_cutoff})")
        if now is None:
            out.append(Finding(
                f"history:line:{prior.application_id}/{prior.line_id}", prior.change_id, HISTORY, None,
                prior.period_gross, Decimal("0.00"), None, None, True,
                f"Previously issued line {label} ({money(prior.period_gross)}, change {prior.change_id}) is missing "
                "from this export.",
                [f"Prior export: issued {money(prior.period_gross)} on {prior.period_end}",
                 "Current export: no line", "Not counted in totals until reviewed."],
                f"Issued line {label} for change {prior.change_id} ({money(prior.period_gross)}) is no longer in the "
                "billing export. Was the application revised or the line deleted?",
                [prior_ev]))
            continue
        diffs = []
        if now.period_gross != prior.period_gross:
            diffs.append(f"amount {money(prior.period_gross)} → {money(now.period_gross)}")
        if now.status != prior.status:
            diffs.append(f"status {prior.status} → {now.status}")
        if now.change_id != prior.change_id:
            diffs.append(f"change {prior.change_id} → {now.change_id}")
        if now.period_end != prior.period_end:
            diffs.append(f"period end {prior.period_end} → {now.period_end}")
        if diffs:
            out.append(Finding(
                f"history:line:{prior.application_id}/{prior.line_id}", prior.change_id, HISTORY, None,
                now.period_gross, Decimal("0.00"), None, None, True,
                f"Previously issued line {label} changed since {prior_cutoff}: " + "; ".join(diffs) + ".",
                [f"Prior export: {prior.status} {money(prior.period_gross)}, change {prior.change_id}",
                 f"Current export: {now.status} {money(now.period_gross)}, change {now.change_id}",
                 "Totals use the current export; the change itself needs review."],
                f"Issued line {label} changed since the {prior_cutoff} cutoff ({'; '.join(diffs)}). "
                "Was an issued application revised?",
                [prior_ev, Evidence("billing", now.row, now.change_id, now.status, now.period_gross, now.period_end,
                                    now.application_id, now.line_id, False, "Current export")]))
    return out


def annotate(result: Result, prior: dict[str, PriorFinding] | None, prior_cutoff: dt.date | None) -> None:
    """Set comparison status and a plain-language explanation of changes."""
    for f in result.findings:
        p = prior.get(f.key) if prior else None
        if prior is None or p is None:
            f.comparison = BALANCED_CMP if f.kind == BALANCED else NEW
            if prior is not None and f.kind != BALANCED:
                f.change_summary = f"First flagged at this cutoff." if f.kind != HISTORY else ""
            continue
        if f.kind == BALANCED:
            if p.kind == BALANCED:
                f.comparison = BALANCED_CMP
            else:
                f.comparison = RESOLVED
                new_lines = [e for e in f.evidence if e.file_type == "billing" and e.counted
                             and f"{e.application_id} / {e.line_id}" not in p.line_keys]
                if new_lines:
                    parts = ", ".join(f"{e.application_id} / {e.line_id} ({money(e.amount)}, period ending {e.date})"
                                      for e in new_lines)
                    f.change_summary = (f"Resolved by new issued billing: {parts}. Was "
                                        f"{KIND_LABELS[p.kind].lower()} at {prior_cutoff}.")
                elif p.approved_amount is not None and f.approved_amount != p.approved_amount:
                    f.change_summary = (f"Resolved because the approved amount changed from {money(p.approved_amount)} "
                                        f"to {money(f.approved_amount)}.")
                else:
                    f.change_summary = f"Now balanced; was {KIND_LABELS[p.kind].lower()} at {prior_cutoff}."
            continue
        same_amount = (f.amount_under_review or Decimal(0)) == (p.amount_under_review or Decimal(0))
        if p.kind == f.kind and same_amount:
            f.comparison = CARRIED
            f.change_summary = f"Unchanged since {prior_cutoff}."
            continue
        f.comparison = CHANGED
        parts = []
        if p.kind != f.kind:
            parts.append(f"reason changed from {KIND_LABELS[p.kind].lower()} to {KIND_LABELS[f.kind].lower()}")
        if p.amount_under_review != f.amount_under_review:
            parts.append(f"amount under review changed from {money(p.amount_under_review)} to "
                         f"{money(f.amount_under_review)}")
        if p.approved_amount != f.approved_amount and p.approved_amount is not None and f.approved_amount is not None:
            parts.append(f"approved amount {money(p.approved_amount)} → {money(f.approved_amount)}")
        if p.issued_total != f.issued_total:
            new_lines = [e for e in f.evidence if e.file_type == "billing" and e.counted
                         and f"{e.application_id} / {e.line_id}" not in p.line_keys]
            text = f"issued billing {money(p.issued_total)} → {money(f.issued_total)}"
            if new_lines:
                text += " (new: " + ", ".join(f"{e.application_id} / {e.line_id} {money(e.amount)}" for e in new_lines) + ")"
            parts.append(text)
        f.change_summary = "Since " + str(prior_cutoff) + ": " + "; ".join(parts) + "."


def full_run(changes, lines, cutoff, *, prior_changes=None, prior_lines=None, prior_cutoff=None,
             prior_findings: dict[str, PriorFinding] | None = None,
             unresolved_history: list[Finding] | None = None) -> Result:
    """Reconcile, add history discrepancies and annotate comparisons.

    ``unresolved_history`` are history findings from the prior cutoff that no
    person has marked reviewed. They are carried forward so a discrepancy is
    never resolved silently just because a newer export was imported.
    """
    from .engine import reconcile, sort_key

    result = reconcile(changes, lines, cutoff)
    if prior_changes is not None and prior_lines is not None and prior_cutoff is not None:
        result.findings.extend(history_findings(prior_changes, prior_lines, prior_cutoff, changes, lines))
    present = {f.key for f in result.findings}
    for old in unresolved_history or []:
        if old.key not in present:
            old.change_summary = ""
            old.reason_detail = old.reason_detail.rstrip(".") + ". Carried forward until reviewed."
            result.findings.append(old)
    annotate(result, prior_findings, prior_cutoff)
    result.findings.sort(key=sort_key)
    result.totals = compute_totals(result.findings)
    return result
