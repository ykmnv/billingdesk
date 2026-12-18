"""From raw bytes to validated records, without any framework."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field

from .records import BillingRecord, ChangeRecord, RowError, cumulative_warning, validate_billing, validate_changes
from .tables import BILLING, CHANGES, Table, apply_mapping, mapping_problems, read_table, suggest_mapping


@dataclass
class Parsed:
    changes: list[ChangeRecord] = field(default_factory=list)
    lines: list[BillingRecord] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    mapping_errors: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not any(self.mapping_errors.values())

    @property
    def header_only_billing(self) -> bool:
        return self.ok and not self.lines

    @property
    def issued_count(self) -> int:
        return sum(1 for l in self.lines if l.status == "issued")


def validate_tables(changes_table: Table, billing_table: Table, changes_map: dict, billing_map: dict, *,
                    contract_id: str, cutoff: dt.date, today: dt.date) -> Parsed:
    parsed = Parsed()
    parsed.mapping_errors = {
        CHANGES: mapping_problems(CHANGES, changes_table.headers, changes_map),
        BILLING: mapping_problems(BILLING, billing_table.headers, billing_map),
    }
    if any(parsed.mapping_errors.values()):
        return parsed
    parsed.changes, ch_err = validate_changes(apply_mapping(changes_table, changes_map), contract_id=contract_id,
                                              cutoff=cutoff, today=today)
    parsed.lines, bl_err = validate_billing(apply_mapping(billing_table, billing_map), contract_id=contract_id,
                                            cutoff=cutoff, today=today)
    parsed.errors = ch_err + bl_err
    if not changes_table.rows:
        parsed.errors.append(RowError(CHANGES, 1, "", "The changes export has no data rows. Export the full change log."))
    warn = cumulative_warning(parsed.lines)
    if warn:
        parsed.warnings.append(warn)
    return parsed


def parse_bytes(changes_bytes: bytes, billing_bytes: bytes, *, contract_id: str, cutoff: dt.date,
                today: dt.date) -> Parsed:
    """Convenience path used by tests and the demo: standard headers."""
    ct, bt = read_table(changes_bytes), read_table(billing_bytes)
    return validate_tables(ct, bt, suggest_mapping(CHANGES, ct.headers), suggest_mapping(BILLING, bt.headers),
                           contract_id=contract_id, cutoff=cutoff, today=today)


def content_hash(contract_key: str, cutoff: dt.date, changes: list[ChangeRecord], lines: list[BillingRecord]) -> str:
    """Hash of normalized content (row numbers excluded) for idempotent replays."""
    payload = {
        "contract": contract_key,
        "cutoff": cutoff.isoformat(),
        "changes": sorted(([c.change_id, c.status, str(c.amount), c.approved_on.isoformat() if c.approved_on else "",
                            c.description] for c in changes)),
        "lines": sorted(([l.application_id, l.line_id, l.change_id, l.period_end.isoformat(), l.status,
                          str(l.period_gross)] for l in lines)),
    }
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
