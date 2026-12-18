"""Public sample workspace.

Uses the real fixture CSVs and the exact same parsing, reconciliation,
history and review-state functions as the workspace. Review actions are
stored only in the visitor's session and can be reset at any time. Nothing
here touches workspace tables, uploads files or sends messages.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings

from recon import engine, history, review
from recon.history import PriorFinding, full_run
from recon.pipeline import parse_bytes

FIXTURES = Path(settings.BASE_DIR) / "fixtures" / "demo"
SESSION_KEY = "demo_state_v1"

FIRM = "Ledgerline Bookkeeping (fictional)"
ME = "Avery Cole"
PEOPLE = ["Avery Cole", "Priya Shah", "Jordan Reyes"]

CLIENTS = {
    "linden": {
        "slug": "linden", "name": "Linden Electric", "project": "West Annex", "pm_name": "Dana Whitfield",
        "pm_email": "dana.whitfield@linden-electric.example", "contract": "E-17",
        "months": {
            dt.date(2026, 10, 31): ("linden-e17-changes-2026-10-31.csv", "linden-e17-billing-2026-10-31.csv"),
            dt.date(2026, 11, 30): ("linden-e17-changes-2026-11-30.csv", "linden-e17-billing-2026-11-30.csv"),
        },
    },
    "cedar": {
        "slug": "cedar", "name": "Cedar Grove Electric", "project": "Riverside Clinic", "pm_name": "Marcus Ortega",
        "pm_email": "m.ortega@cedargrove-electric.example", "contract": "RC-2",
        "months": {
            dt.date(2026, 10, 31): ("cedar-rc2-changes-2026-10-31.csv", "cedar-rc2-billing-2026-10-31.csv"),
        },
    },
}

SAMPLE_FILES = sorted(p.name for p in FIXTURES.glob("*.csv")) if FIXTURES.exists() else []


def initial_state() -> dict:
    """The fictional reviewer already left one October note on 007."""
    return {"threads": {"linden": {"ref:007": {
        "state": "open", "assignee": ME, "due_on": None, "deferred_until": None, "reopened": False,
        "reviewed_kind": None, "reviewed_amount": None, "reviewed_reason": "",
        "activity": [{"kind": "comment", "actor_name": ME, "cutoff": "2026-10-31",
                      "text": "Called Dana: the remaining 007 work (Level 2 feeder) is planned for a later application. "
                              "Check again at the November cutoff."}],
    }}, "cedar": {}}}


@dataclass
class Month:
    cutoff: dt.date
    result: engine.Result
    changes_label: str
    billing_label: str
    prior_cutoff: dt.date | None


@lru_cache(maxsize=None)
def months(slug: str) -> tuple[Month, ...]:
    cfg = CLIENTS[slug]
    out = []
    prior = None
    for cutoff, (cfile, bfile) in sorted(cfg["months"].items()):
        today = max(dt.date.today(), cutoff)
        parsed = parse_bytes((FIXTURES / cfile).read_bytes(), (FIXTURES / bfile).read_bytes(),
                             contract_id=cfg["contract"], cutoff=cutoff, today=today)
        if not parsed.ok:  # pragma: no cover - fixtures are tested
            raise RuntimeError(f"Demo fixture {cfile}/{bfile} is invalid: {parsed.errors[:3]}")
        kwargs = {}
        if prior:
            p_parsed, p_month = prior
            kwargs = dict(prior_changes=p_parsed.changes, prior_lines=p_parsed.lines, prior_cutoff=p_month.cutoff,
                          prior_findings={f.key: PriorFinding.from_finding(f) for f in p_month.result.findings})
        result = full_run(parsed.changes, parsed.lines, cutoff, **kwargs)
        month = Month(cutoff, result, cfile, bfile, prior[1].cutoff if prior else None)
        out.append(month)
        prior = (parsed, month)
    return tuple(out)


def get_month(slug: str, cutoff_param: str | None) -> Month:
    ms = months(slug)
    if not cutoff_param:
        return ms[-1] if slug != "linden" else ms[0]
    for m in ms:
        if m.cutoff.isoformat() == cutoff_param:
            return m
    raise KeyError(cutoff_param)


def first_seen(slug: str, key: str) -> dt.date | None:
    for m in months(slug):
        for f in m.result.findings:
            if f.key == key and f.kind != engine.BALANCED:
                return m.cutoff
    return None


def load_state(session) -> dict:
    state = session.get(SESSION_KEY)
    if not state:
        state = initial_state()
        session[SESSION_KEY] = state
    return state


def thread_dict(state: dict, slug: str, key: str) -> dict:
    return state["threads"].setdefault(slug, {}).setdefault(key, {
        "state": "open", "assignee": None, "due_on": None, "deferred_until": None, "reopened": False,
        "reviewed_kind": None, "reviewed_amount": None, "reviewed_reason": "", "activity": []})


def _d(value):
    return dt.date.fromisoformat(value) if value else None


def as_thread_state(t: dict) -> review.ThreadState:
    return review.ThreadState(t["state"], t["reviewed_kind"], Decimal(t["reviewed_amount"]) if t["reviewed_amount"] else None,
                              _d(t["deferred_until"]), t["reopened"])


def apply_resurfacing(state: dict, slug: str, month: Month) -> bool:
    """Same rule as the workspace: a changed balance or reason reopens a reviewed item."""
    changed = False
    for f in month.result.findings:
        t = state["threads"].get(slug, {}).get(f.key)
        if not t:
            continue
        reviewed_at = t.get("reviewed_cutoff")
        if reviewed_at and reviewed_at >= month.cutoff.isoformat():
            continue  # only later cutoffs can resurface an item
        tr = review.resurface(as_thread_state(t), f.kind, f.amount_under_review)
        if tr.message:
            t.update(state="open", reopened=True, reviewed_kind=None, reviewed_amount=None, reviewed_reason="",
                     deferred_until=None, reviewed_cutoff=None)
            t["activity"].append({"kind": "system", "actor_name": "BillingDesk", "cutoff": month.cutoff.isoformat(),
                                  "text": tr.message})
            changed = True
    return changed


def demo_today(month: Month) -> dt.date:
    return max(dt.date.today(), month.cutoff)


def wrap(slug: str, month: Month, f: engine.Finding, t: dict | None):
    t = t or {"state": "open", "assignee": None, "due_on": None, "deferred_until": None, "reopened": False,
              "reviewed_kind": None, "reviewed_amount": None, "activity": []}
    ts = as_thread_state(t)
    today = demo_today(month)
    thread = SimpleNamespace(
        state=t["state"], reopened=t["reopened"], due_on=_d(t["due_on"]), deferred_until=_d(t["deferred_until"]),
        assignee=SimpleNamespace(display_name=t["assignee"]) if t["assignee"] else None, assignee_id=t["assignee"])
    seen = first_seen(slug, f.key) or month.cutoff
    data = f.to_json()
    obj = SimpleNamespace(**{k: v for k, v in data.items() if k not in ("approved_amount", "issued_total", "draft_total",
                                                                       "remainder", "amount_under_review")})
    obj.approved_amount, obj.issued_total, obj.draft_total = f.approved_amount, f.issued_total, f.draft_total
    obj.remainder, obj.amount_under_review = f.remainder, f.amount_under_review
    obj.label = engine.KIND_LABELS[f.kind]
    obj.comparison_label = history.COMPARISON_LABELS[f.comparison]
    obj.is_open_kind = f.kind != engine.BALANCED
    obj.thread = thread
    obj.age_days = (month.cutoff - seen).days if f.kind != engine.BALANCED else 0
    obj.needs_action = obj.is_open_kind and f.comparison != history.RESOLVED and review.needs_action(ts, today)
    obj.state_label = review.effective_label(ts, today)
    obj.select_value = f.reference
    obj.pk = f.reference
    return obj


def activity_for(slug: str, month: Month, key: str, t: dict | None):
    items = []
    for m in months(slug):
        if m.cutoff > month.cutoff:
            break
        for f in m.result.findings:
            if f.key == key and f.comparison in (history.RESOLVED, history.CHANGED) and f.change_summary:
                items.append({"kind": "system", "actor_name": "BillingDesk", "cutoff": m.cutoff.isoformat(),
                              "text": f.change_summary, "order": 0})
    for i, a in enumerate((t or {}).get("activity", [])):
        if a["cutoff"] <= month.cutoff.isoformat():
            items.append({**a, "order": i + 1})
    items.sort(key=lambda a: (a["cutoff"], a["order"]))
    return [SimpleNamespace(kind=a["kind"], actor_name=a["actor_name"], text=a["text"], cutoff=_d(a["cutoff"]))
            for a in items]


def snapshot_view(slug: str, month: Month):
    t = month.result.totals
    return SimpleNamespace(
        cutoff=month.cutoff, positive_balance=t.positive_balance, above_approval=t.above_approval,
        unmatched_billing=t.unmatched_billing, manual_count=t.manual_count, history_count=t.history_count,
        not_evaluated=month.result.not_evaluated, exclusions=month.result.exclusions, version=1,
        changes_label=month.changes_label, billing_label=month.billing_label,
        compared_to=SimpleNamespace(cutoff=month.prior_cutoff) if month.prior_cutoff else None, status="confirmed")
