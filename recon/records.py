"""Row-level validation of the two exports into typed records."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .tables import BILLING, CHANGES, FIELDS, OPTIONAL
from .values import clean_identifier, parse_amount, parse_iso_date, short

CHANGE_STATUSES = ("approved", "pending", "rejected", "void")
BILLING_STATUSES = ("issued", "draft", "void")
MAX_ID = 64


@dataclass(frozen=True)
class ChangeRecord:
    change_id: str
    status: str
    amount: Decimal
    approved_on: dt.date | None
    description: str
    row: int

    def to_json(self) -> dict:
        return {
            "change_id": self.change_id, "status": self.status, "amount": str(self.amount),
            "approved_on": self.approved_on.isoformat() if self.approved_on else None,
            "description": self.description, "row": self.row,
        }

    @classmethod
    def from_json(cls, d: dict) -> "ChangeRecord":
        return cls(d["change_id"], d["status"], Decimal(d["amount"]),
                   dt.date.fromisoformat(d["approved_on"]) if d.get("approved_on") else None,
                   d.get("description", ""), int(d["row"]))


@dataclass(frozen=True)
class BillingRecord:
    application_id: str
    line_id: str
    change_id: str
    period_end: dt.date
    status: str
    period_gross: Decimal
    row: int

    @property
    def line_key(self) -> str:
        return f"{self.application_id} / {self.line_id}"

    def to_json(self) -> dict:
        return {
            "application_id": self.application_id, "line_id": self.line_id, "change_id": self.change_id,
            "period_end": self.period_end.isoformat(), "status": self.status,
            "period_gross": str(self.period_gross), "row": self.row,
        }

    @classmethod
    def from_json(cls, d: dict) -> "BillingRecord":
        return cls(d["application_id"], d["line_id"], d["change_id"], dt.date.fromisoformat(d["period_end"]),
                   d["status"], Decimal(d["period_gross"]), int(d["row"]))


@dataclass(frozen=True)
class RowError:
    file_type: str
    row: int
    column: str
    message: str

    def to_json(self) -> dict:
        return {"file_type": self.file_type, "row": self.row, "column": self.column, "message": self.message}


@dataclass
class Validated:
    changes: list[ChangeRecord]
    lines: list[BillingRecord]
    errors: list[RowError]
    warnings: list[str]


def _status(raw: str, allowed: tuple[str, ...]) -> str:
    value = (raw or "").strip().casefold()
    if not value:
        raise ValueError("Status is required.")
    if value not in allowed:
        raise ValueError(f"Unknown status '{short(raw)}'. Use one of: {', '.join(allowed)}.")
    return value


def _ident(raw: str, label: str) -> str:
    value = clean_identifier(raw)
    if not value:
        raise ValueError(f"{label} is required.")
    if len(value) > MAX_ID:
        raise ValueError(f"{label} is longer than {MAX_ID} characters.")
    return value


def _contract(raw: str, expected: str) -> None:
    value = clean_identifier(raw)
    if not value:
        raise ValueError("contract_id is required.")
    if value != expected:
        raise ValueError(
            f"Row belongs to contract '{short(value)}', not '{expected}'. Export only contract {expected}, "
            "or import this file under the correct contract."
        )


def validate_changes(records, *, contract_id: str, cutoff: dt.date, today: dt.date) -> tuple[list[ChangeRecord], list[RowError]]:
    out: list[ChangeRecord] = []
    errors: list[RowError] = []
    seen: dict[str, int] = {}
    for row, rec in records:
        if "__too_many__" in rec:
            errors.append(RowError(CHANGES, row, "", "Row has more cells than the header. Check for an unquoted comma."))
            continue
        row_errors: list[RowError] = []

        def attempt(column, fn):
            try:
                return fn()
            except ValueError as exc:
                row_errors.append(RowError(CHANGES, row, column, str(exc)))
                return None

        attempt("contract_id", lambda: _contract(rec.get("contract_id", ""), contract_id))
        change_id = attempt("change_id", lambda: _ident(rec.get("change_id", ""), "change_id"))
        status = attempt("status", lambda: _status(rec.get("status", ""), CHANGE_STATUSES))
        amount = attempt("amount", lambda: parse_amount(rec.get("amount", "")))
        approved_raw = (rec.get("approved_on") or "").strip()
        approved_on = None
        if approved_raw:
            approved_on = attempt("approved_on", lambda: parse_iso_date(approved_raw))
        elif status == "approved":
            row_errors.append(RowError(CHANGES, row, "approved_on", "Approved changes need an approval date (YYYY-MM-DD)."))
        if approved_on:
            if approved_on > today:
                row_errors.append(RowError(CHANGES, row, "approved_on", f"Approval date {approved_on} is in the future."))
            elif approved_on > cutoff:
                row_errors.append(RowError(
                    CHANGES, row, "approved_on",
                    f"Approval date {approved_on} is after the cutoff {cutoff}. Export history through the cutoff only, "
                    "or choose the correct cutoff."))
        description = (rec.get("description") or "").strip()
        if change_id:
            if change_id in seen:
                row_errors.append(RowError(
                    CHANGES, row, "change_id",
                    f"Change '{short(change_id)}' already appears on row {seen[change_id]}. Each change must appear once."))
            else:
                seen[change_id] = row
        if row_errors:
            errors.extend(row_errors)
            continue
        out.append(ChangeRecord(change_id, status, amount, approved_on, description, row))
    return out, errors


def validate_billing(records, *, contract_id: str, cutoff: dt.date, today: dt.date) -> tuple[list[BillingRecord], list[RowError]]:
    out: list[BillingRecord] = []
    errors: list[RowError] = []
    seen: dict[tuple[str, str], int] = {}
    for row, rec in records:
        if "__too_many__" in rec:
            errors.append(RowError(BILLING, row, "", "Row has more cells than the header. Check for an unquoted comma."))
            continue
        row_errors: list[RowError] = []

        def attempt(column, fn):
            try:
                return fn()
            except ValueError as exc:
                row_errors.append(RowError(BILLING, row, column, str(exc)))
                return None

        attempt("contract_id", lambda: _contract(rec.get("contract_id", ""), contract_id))
        app = attempt("application_id", lambda: _ident(rec.get("application_id", ""), "application_id"))
        line = attempt("line_id", lambda: _ident(rec.get("line_id", ""), "line_id"))
        change_raw = clean_identifier(rec.get("change_id", ""))
        change_id = None
        if not change_raw:
            row_errors.append(RowError(
                BILLING, row, "change_id",
                "change_id is blank. Base contract lines must be excluded from this export; "
                "include only lines billed against change orders."))
        else:
            change_id = attempt("change_id", lambda: _ident(change_raw, "change_id"))
        period_end = attempt("period_end", lambda: parse_iso_date(rec.get("period_end", "")))
        status = attempt("status", lambda: _status(rec.get("status", ""), BILLING_STATUSES))
        gross = attempt("period_gross", lambda: parse_amount(rec.get("period_gross", "")))
        if period_end:
            if period_end > today:
                row_errors.append(RowError(BILLING, row, "period_end", f"Period end {period_end} is in the future."))
            elif period_end > cutoff:
                row_errors.append(RowError(
                    BILLING, row, "period_end",
                    f"Period end {period_end} is after the cutoff {cutoff}. Export billing through the cutoff only."))
        if app and line:
            key = (app, line)
            if key in seen:
                row_errors.append(RowError(
                    BILLING, row, "line_id",
                    f"Application '{short(app)}' line '{short(line)}' already appears on row {seen[key]}. "
                    "Each line must be unique per application."))
            else:
                seen[key] = row
        if row_errors:
            errors.extend(row_errors)
            continue
        out.append(BillingRecord(app, line, change_id, period_end, status, gross, row))
    return out, errors


def cumulative_warning(lines: list[BillingRecord]) -> str | None:
    """Heuristic: issued amounts for one change that never decrease across 3+
    applications and whose last value is at least the sum of the earlier ones
    look like running totals rather than period amounts."""
    by_change: dict[str, list[BillingRecord]] = {}
    for line in lines:
        if line.status == "issued":
            by_change.setdefault(line.change_id, []).append(line)
    suspicious = 0
    for items in by_change.values():
        items = sorted(items, key=lambda r: (r.period_end, r.application_id))
        if len(items) < 3:
            continue
        vals = [i.period_gross for i in items]
        if all(b > a for a, b in zip(vals, vals[1:])) and vals[-1] >= sum(vals[:-1]):
            suspicious += 1
    if suspicious:
        return ("Some issued amounts rise every period like running totals. Confirm period_gross is the amount "
                "billed in that period only, not a cumulative to-date figure.")
    return None


def field_list(file_type: str) -> list[tuple[str, bool]]:
    return [(f, f not in OPTIONAL[file_type]) for f in FIELDS[file_type]]
