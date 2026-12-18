"""Deterministic reconciliation of approved changes against issued billing.

Rules (see README "Financial rules"):

* Only *approved* changes with a positive amount and an approval date on or
  before the cutoff are evaluated. Pending, rejected and void changes are
  never treated as approved.
* Only *issued* billing lines with ``period_end`` on or before the cutoff are
  counted. Drafts are shown as context but never counted.
* remainder = approved amount − Σ matching issued period gross.
  remainder > 0 and nothing issued  -> "No billing found"
  remainder > 0 with issued billing -> "Partially billed" (can be normal WIP)
  remainder < 0                     -> "Above approved amount"
  remainder = 0                     -> balanced
* Issued billing whose reference has no approved change is "Billing without
  an approved change" and is totalled separately.
* Credits, negative adjustments, zero-value changes and near-match references
  go to manual review and are excluded from every aggregate.
* Positive balances, amounts above approval and unmatched billing are never
  netted against each other.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from .records import BillingRecord, ChangeRecord
from .values import money, near_key

ZERO = Decimal("0.00")

NO_BILLING = "no_billing"
PARTIAL = "partial"
ABOVE = "above"
BALANCED = "balanced"
UNMATCHED = "unmatched"
MANUAL = "manual"
HISTORY = "history"

KIND_LABELS = {
    NO_BILLING: "No billing found",
    PARTIAL: "Partially billed",
    ABOVE: "Above approved amount",
    BALANCED: "Balanced",
    UNMATCHED: "Billing without approved change",
    MANUAL: "Manual review",
    HISTORY: "History discrepancy",
}
KIND_ORDER = [NO_BILLING, PARTIAL, ABOVE, UNMATCHED, MANUAL, HISTORY, BALANCED]
POSITIVE_KINDS = {NO_BILLING, PARTIAL}


@dataclass
class Evidence:
    file_type: str  # "changes" | "billing"
    row: int
    reference: str
    status: str
    amount: Decimal
    date: dt.date | None
    application_id: str = ""
    line_id: str = ""
    counted: bool = False
    note: str = ""

    def to_json(self) -> dict:
        return {
            "file_type": self.file_type, "row": self.row, "reference": self.reference, "status": self.status,
            "amount": str(self.amount), "date": self.date.isoformat() if self.date else None,
            "application_id": self.application_id, "line_id": self.line_id,
            "counted": self.counted, "note": self.note,
        }


@dataclass
class Finding:
    key: str
    reference: str
    kind: str
    approved_amount: Decimal | None
    issued_total: Decimal
    draft_total: Decimal
    remainder: Decimal | None
    amount_under_review: Decimal | None  # None when excluded from aggregates
    excluded: bool
    reason_detail: str
    arithmetic: list[str]
    question: str
    evidence: list[Evidence] = field(default_factory=list)
    description: str = ""
    # filled in by history.annotate()
    comparison: str = "new"
    change_summary: str = ""

    @property
    def label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def is_open_kind(self) -> bool:
        return self.kind != BALANCED

    @property
    def line_keys(self) -> list[str]:
        return [f"{e.application_id} / {e.line_id}" for e in self.evidence if e.file_type == "billing"]

    def to_json(self) -> dict:
        return {
            "key": self.key, "reference": self.reference, "kind": self.kind,
            "approved_amount": None if self.approved_amount is None else str(self.approved_amount),
            "issued_total": str(self.issued_total), "draft_total": str(self.draft_total),
            "remainder": None if self.remainder is None else str(self.remainder),
            "amount_under_review": None if self.amount_under_review is None else str(self.amount_under_review),
            "excluded": self.excluded, "reason_detail": self.reason_detail, "arithmetic": self.arithmetic,
            "question": self.question, "evidence": [e.to_json() for e in self.evidence],
            "description": self.description, "comparison": self.comparison, "change_summary": self.change_summary,
        }


@dataclass
class Totals:
    positive_balance: Decimal = ZERO
    above_approval: Decimal = ZERO
    unmatched_billing: Decimal = ZERO
    manual_count: int = 0
    history_count: int = 0
    balanced_count: int = 0
    open_count: int = 0

    def to_json(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in self.__dict__.items()}


@dataclass
class Result:
    cutoff: dt.date
    findings: list[Finding]
    totals: Totals
    not_evaluated: list[str]
    exclusions: list[str]

    def by_key(self) -> dict[str, Finding]:
        return {f.key: f for f in self.findings}


def ref_key(reference: str) -> str:
    return f"ref:{reference}"


def _q_amount(value: Decimal) -> str:
    return money(value, cents=False)


def _line_evidence(line: BillingRecord, cutoff: dt.date) -> Evidence:
    counted = line.status == "issued" and line.period_end <= cutoff
    note = ""
    if line.status == "draft":
        note = "Draft — not counted"
    elif line.status == "void":
        note = "Void — not counted"
    elif not counted:
        note = "After cutoff — not counted"
    return Evidence("billing", line.row, line.change_id, line.status, line.period_gross, line.period_end,
                    line.application_id, line.line_id, counted, note)


def _change_evidence(change: ChangeRecord) -> Evidence:
    return Evidence("changes", change.row, change.change_id, change.status, change.amount, change.approved_on,
                    note=change.description)


def reconcile(changes: list[ChangeRecord], lines: list[BillingRecord], cutoff: dt.date) -> Result:
    changes_by_id = {c.change_id: c for c in changes}
    lines_by_ref: dict[str, list[BillingRecord]] = {}
    for line in sorted(lines, key=lambda l: (l.period_end, l.application_id, l.line_id, l.row)):
        lines_by_ref.setdefault(line.change_id, []).append(line)

    # --- near matches: never merged, always routed to manual review -------
    all_refs = set(changes_by_id) | set(lines_by_ref)
    near_groups: dict[str, set[str]] = {}
    for ref in all_refs:
        near_groups.setdefault(near_key(ref), set()).add(ref)
    ambiguous: dict[str, set[str]] = {}
    for group in near_groups.values():
        if len(group) > 1:
            for ref in group:
                ambiguous[ref] = group - {ref}

    findings: list[Finding] = []
    not_evaluated: list[str] = []
    exclusions: list[str] = []

    for ref in sorted(all_refs, key=lambda r: (r.casefold(), r)):
        change = changes_by_id.get(ref)
        ref_lines = lines_by_ref.get(ref, [])
        evidence = ([_change_evidence(change)] if change else []) + [_line_evidence(l, cutoff) for l in ref_lines]
        counted = [l for l in ref_lines if l.status == "issued" and l.period_end <= cutoff]
        issued_total = sum((l.period_gross for l in counted), ZERO)
        draft_total = sum((l.period_gross for l in ref_lines if l.status == "draft"), ZERO)
        description = change.description if change else ""
        approved = change is not None and change.status == "approved"

        def manual(detail: str, question: str, arithmetic: list[str]) -> None:
            findings.append(Finding(
                ref_key(ref), ref, MANUAL, change.amount if approved else None, issued_total, draft_total,
                None, None, True, detail, arithmetic, question, evidence, description))
            exclusions.append(f"{ref}: {detail}")

        if ref in ambiguous:
            others = ", ".join(f"'{o}'" for o in sorted(ambiguous[ref]))
            manual(
                f"Reference '{ref}' is similar to {others}. Similar references are never merged automatically.",
                f"Do '{ref}' and {others} refer to the same change order?",
                ["Excluded from totals until a person confirms whether the references match."],
            )
            continue

        if change is not None and not approved:
            if counted:
                findings.append(Finding(
                    ref_key(ref), ref, UNMATCHED, None, issued_total, draft_total, None, issued_total, False,
                    f"Issued billing references change {ref}, which is {change.status}, not approved.",
                    [f"Issued billing through cutoff: {money(issued_total)}",
                     f"Change {ref} status: {change.status} (not counted as approved)"],
                    f"Billing of {_q_amount(issued_total)} was issued against change {ref}, which is still "
                    f"{change.status}. Has this change been approved, and can you send the approval?",
                    evidence, description))
            else:
                not_evaluated.append(
                    f"Change {ref} ({money(change.amount)}) is {change.status} and was not evaluated. "
                    "Only approved changes are compared with billing.")
            continue

        if change is None:
            if not counted:
                if ref_lines:
                    not_evaluated.append(
                        f"Reference {ref} has only draft or void billing lines and no change record; nothing was counted.")
                continue
            if any(l.period_gross < 0 for l in counted):
                manual("Unmatched billing includes a credit or negative adjustment.",
                       f"Billing for reference {ref} includes a negative adjustment and no matching change. "
                       "Which change order does it relate to?",
                       [f"Issued billing through cutoff: {money(issued_total)}", "Excluded from totals."])
                continue
            findings.append(Finding(
                ref_key(ref), ref, UNMATCHED, None, issued_total, draft_total, None, issued_total, False,
                f"Issued billing references {ref}, but the changes export has no change {ref}.",
                [f"Issued billing through cutoff: {money(issued_total)}", "Approved change amount: none found"],
                f"Issued billing of {_q_amount(issued_total)} references {ref}, which is not in the approved "
                "changes. Which change order should this billing belong to?",
                evidence, description))
            continue

        # approved change
        assert change is not None
        if change.amount <= 0:
            detail = "Zero-value change." if change.amount == 0 else "Credit (negative) change."
            manual(detail + " Credits and zero-value changes are reviewed by a person.",
                   f"Change {ref} is {money(change.amount)}. How should it be reflected in billing?",
                   [f"Approved amount: {money(change.amount)}", f"Issued billing: {money(issued_total)}",
                    "Excluded from totals."])
            continue
        if any(l.period_gross < 0 for l in counted):
            manual("Issued billing includes a negative adjustment.",
                   f"Billing for change {ref} includes a negative adjustment. Was an earlier application corrected?",
                   [f"Approved amount: {money(change.amount)}", f"Net issued billing: {money(issued_total)}",
                    "Excluded from totals."])
            continue

        remainder = change.amount - issued_total
        lines_text = " + ".join(money(l.period_gross) for l in counted) or money(ZERO)
        arithmetic = [
            f"Approved change {ref}: {money(change.amount)}",
            f"Issued billing through cutoff: {lines_text}" + (f" = {money(issued_total)}" if len(counted) > 1 else ""),
            f"Remainder: {money(change.amount)} − {money(issued_total)} = {money(remainder)}",
        ]
        if draft_total:
            arithmetic.append(f"Draft lines (not counted): {money(draft_total)}")
        if remainder > 0 and not counted:
            if draft_total:
                question = (f"Approved change {ref} ({_q_amount(change.amount)}) has no issued billing, but a "
                            f"{_q_amount(draft_total)} draft exists. Should the draft be issued on this application, "
                            "and when will the rest be billed?")
            else:
                question = (f"Approved change {ref} ({_q_amount(change.amount)}) has no issued billing. "
                            "Should it be included on this month's application?")
            findings.append(Finding(ref_key(ref), ref, NO_BILLING, change.amount, issued_total, draft_total, remainder,
                                    remainder, False, "Approved, with no issued billing through the cutoff.",
                                    arithmetic, question, evidence, description))
        elif remainder > 0:
            findings.append(Finding(ref_key(ref), ref, PARTIAL, change.amount, issued_total, draft_total, remainder,
                                    remainder, False,
                                    "Approved and partly billed. A remaining balance can be normal work in progress.",
                                    arithmetic,
                                    f"Is the remaining {_q_amount(remainder)} scheduled for a later application?",
                                    evidence, description))
        elif remainder < 0:
            findings.append(Finding(ref_key(ref), ref, ABOVE, change.amount, issued_total, draft_total, remainder,
                                    -remainder, False, "Issued billing exceeds the approved amount.", arithmetic,
                                    f"Billing for change {ref} is {_q_amount(-remainder)} above the approved "
                                    f"{_q_amount(change.amount)}. Is there an approved revision we have not received, "
                                    "or should a line be corrected?",
                                    evidence, description))
        else:
            findings.append(Finding(ref_key(ref), ref, BALANCED, change.amount, issued_total, draft_total, remainder,
                                    ZERO, False, "Issued billing equals the approved amount.", arithmetic, "",
                                    evidence, description))

    return Result(cutoff, findings, compute_totals(findings), not_evaluated, exclusions)


def compute_totals(findings: list[Finding]) -> Totals:
    t = Totals()
    for f in findings:
        if f.kind in POSITIVE_KINDS and not f.excluded:
            t.positive_balance += f.amount_under_review
        elif f.kind == ABOVE and not f.excluded:
            t.above_approval += f.amount_under_review
        elif f.kind == UNMATCHED and not f.excluded:
            t.unmatched_billing += f.amount_under_review
        elif f.kind == MANUAL:
            t.manual_count += 1
        elif f.kind == HISTORY:
            t.history_count += 1
        if f.kind == BALANCED:
            t.balanced_count += 1
        else:
            t.open_count += 1
    return t


def sort_key(f: Finding):
    return (KIND_ORDER.index(f.kind), -(f.amount_under_review or ZERO), f.reference.casefold())
