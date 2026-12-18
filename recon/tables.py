"""Bounded, untrusted CSV reading and column mapping.

Row numbers follow spreadsheet convention: the header is row 1 and the first
data record is row 2, which is what a bookkeeper sees when the file is opened
in Excel (a quoted multi-line cell still counts as one row).
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
MAX_FIELD = 500
MAX_COLUMNS = 60

CHANGES = "changes"
BILLING = "billing"

FIELDS = {
    CHANGES: ["contract_id", "change_id", "status", "amount", "approved_on", "description"],
    BILLING: ["contract_id", "application_id", "line_id", "change_id", "period_end", "status", "period_gross"],
}
OPTIONAL = {CHANGES: {"description", "approved_on"}, BILLING: set()}
FILE_LABELS = {CHANGES: "Approved changes export", BILLING: "Billing lines export"}

# Common source header spellings, used only to *suggest* a mapping.
ALIASES = {
    "contract_id": ["contract", "contract no", "contract number", "contract #", "job contract"],
    "change_id": ["change", "change order", "co", "co #", "co number", "change no", "change number", "pco", "cor"],
    "status": ["state", "co status", "line status"],
    "amount": ["approved amount", "change amount", "value", "co amount"],
    "approved_on": ["approved date", "approval date", "date approved", "approved"],
    "description": ["desc", "scope", "title", "notes"],
    "application_id": ["application", "pay app", "pay application", "app", "app #", "application no"],
    "line_id": ["line", "line no", "line number", "sov line", "item", "item no"],
    "period_end": ["period end", "period ending", "period to", "billing period end", "period"],
    "period_gross": ["this period", "work this period", "gross this period", "period amount", "current gross"],
}

# Headers that indicate the wrong kind of billing amount was exported.
CUMULATIVE_WORDS = ("cumulative", "to date", "todate", "total completed", "completed and stored", "previous", "prior")
NET_WORDS = ("net", "retainage", "retention", "amount due", "payment due", "current due")


class TableError(ValueError):
    """The file as a whole cannot be read."""


@dataclass
class Table:
    headers: list[str]
    rows: list[tuple[int, list[str]]]  # (spreadsheet row number, cells)
    blank_rows: int = 0

    def to_json(self) -> dict:
        return {"headers": self.headers, "rows": [[n, cells] for n, cells in self.rows], "blank_rows": self.blank_rows}

    @classmethod
    def from_json(cls, data: dict) -> "Table":
        return cls(headers=list(data["headers"]), rows=[(int(n), list(c)) for n, c in data["rows"]], blank_rows=int(data.get("blank_rows", 0)))


def read_table(data: bytes, *, max_bytes: int = MAX_BYTES, max_rows: int = MAX_ROWS, max_field: int = MAX_FIELD) -> Table:
    if len(data) > max_bytes:
        raise TableError(f"The file is larger than {max_bytes // (1024 * 1024)} MB. Export only this contract.")
    if not data.strip():
        raise TableError("The file is empty. Export it again with a header row.")
    if b"\x00" in data:
        raise TableError("The file contains binary data. Save it as CSV (UTF-8) and try again.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise TableError("The file is not UTF-8 text. In Excel choose 'CSV UTF-8 (Comma delimited)'.")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        raw_headers = next(reader)
    except (StopIteration, csv.Error):
        raise TableError("The header row could not be read.")
    headers = [h.strip() for h in raw_headers]
    while headers and headers[-1] == "":
        headers.pop()
    if not headers:
        raise TableError("The header row is empty.")
    if len(headers) > MAX_COLUMNS:
        raise TableError(f"The file has more than {MAX_COLUMNS} columns.")
    if "" in headers:
        raise TableError(f"Column {headers.index('') + 1} has no header name. Name every column.")
    lowered = [h.casefold() for h in headers]
    dupes = sorted({h for h in headers if lowered.count(h.casefold()) > 1})
    if dupes:
        raise TableError("Duplicate column headers: " + ", ".join(dupes[:5]) + ". Rename them so each is unique.")
    for h in headers:
        if len(h) > 100:
            raise TableError("A column header is longer than 100 characters.")
    rows: list[tuple[int, list[str]]] = []
    blank = 0
    row_number = 1
    try:
        for cells in reader:
            row_number += 1
            if not any(c.strip() for c in cells):
                blank += 1
                continue
            if len(rows) >= max_rows:
                raise TableError(f"The file has more than {max_rows:,} data rows. Export one contract at a time.")
            # Allow trailing empty cells beyond the header width (common Excel artefact).
            if len(cells) > len(headers):
                extra = cells[len(headers):]
                if any(c.strip() for c in extra):
                    rows.append((row_number, cells[: len(headers)] + ["\x00TOO_MANY"]))
                    continue
                cells = cells[: len(headers)]
            for c in cells:
                if len(c) > max_field:
                    raise TableError(f"Row {row_number} has a value longer than {max_field} characters.")
            rows.append((row_number, cells))
    except csv.Error:
        raise TableError(f"Row {row_number} could not be parsed (check for an unclosed quote).")
    return Table(headers=headers, rows=rows, blank_rows=blank)


def _norm(h: str) -> str:
    return " ".join(h.casefold().replace("_", " ").replace("-", " ").split())


def suggest_mapping(file_type: str, headers: list[str]) -> dict[str, str]:
    """Return {target_field: source_header} for confident matches only."""
    by_norm = {_norm(h): h for h in headers}
    result: dict[str, str] = {}
    for target in FIELDS[file_type]:
        candidates = [_norm(target)] + [_norm(a) for a in ALIASES.get(target, [])]
        for cand in candidates:
            if cand in by_norm and by_norm[cand] not in result.values():
                result[target] = by_norm[cand]
                break
    return result


def mapping_problems(file_type: str, headers: list[str], mapping: dict[str, str]) -> list[str]:
    problems = []
    used: dict[str, str] = {}
    for target in FIELDS[file_type]:
        source = mapping.get(target) or ""
        if not source:
            if target not in OPTIONAL[file_type]:
                problems.append(f"Choose a column for {target}.")
            continue
        if source not in headers:
            problems.append(f"Column '{source}' for {target} is not in this file.")
            continue
        if source in used:
            problems.append(f"Column '{source}' is mapped to both {used[source]} and {target}.")
        used[source] = target
    if file_type == BILLING:
        gross = _norm(mapping.get("period_gross") or "")
        if gross:
            padded = f" {gross} "
            if any(f" {w} " in padded or w in gross.replace(" ", "") for w in CUMULATIVE_WORDS):
                problems.append(
                    f"'{mapping['period_gross']}' looks like a cumulative (to-date) amount. BillingDesk needs the "
                    "gross amount billed in each period, before retainage. Export the 'work this period' column."
                )
            elif any(f" {w} " in padded for w in NET_WORDS):
                problems.append(
                    f"'{mapping['period_gross']}' looks like a net or retainage-adjusted amount. Export the period "
                    "gross before retainage instead (the 'work completed this period' column on a G702/G703)."
                )
    return problems


def header_drift(saved_headers: list[str], headers: list[str]) -> tuple[list[str], list[str]]:
    saved, now = set(saved_headers), set(headers)
    return sorted(now - saved), sorted(saved - now)


def apply_mapping(table: Table, mapping: dict[str, str]) -> list[tuple[int, dict[str, str]]]:
    index = {h: i for i, h in enumerate(table.headers)}
    out = []
    for number, cells in table.rows:
        if cells and cells[-1] == "\x00TOO_MANY":
            out.append((number, {"__too_many__": "1"}))
            continue
        padded = cells + [""] * (len(table.headers) - len(cells))
        record = {}
        for target, source in mapping.items():
            if source and source in index:
                record[target] = padded[index[source]]
        out.append((number, record))
    return out
