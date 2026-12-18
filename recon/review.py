"""Human review state, kept separate from the calculated balance.

Review decisions never change amounts. Deferral hides an item from the
"needs action" queue until a date but never removes dollars from totals.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from .values import money

OPEN = "open"
REVIEWED = "reviewed"
DEFERRED = "deferred"
STATE_LABELS = {OPEN: "Open", REVIEWED: "Reviewed", DEFERRED: "Deferred"}

REVIEW_REASONS = {
    "scheduled": "Scheduled for a later application",
    "explained": "Explained by project manager",
    "corrected": "Billing to be corrected",
    "not_billable": "Bookkeeper decided not billable",
    "duplicate": "Duplicate or data entry issue",
    "other": "Other (see comment)",
}


@dataclass
class ThreadState:
    state: str = OPEN
    reviewed_kind: str | None = None
    reviewed_amount: Decimal | None = None
    deferred_until: dt.date | None = None
    reopened: bool = False


@dataclass
class Transition:
    state: ThreadState
    message: str | None = None  # system activity text when something changed


def resurface(thread: ThreadState, kind: str, amount: Decimal | None) -> Transition:
    """Apply a newly calculated finding to an existing review thread.

    A changed balance or changed reason resurfaces a reviewed or deferred
    item, even if a person marked it reviewed earlier.
    """
    if thread.state == OPEN:
        return Transition(thread)
    if thread.state == REVIEWED:
        changed_kind = thread.reviewed_kind != kind
        changed_amount = (thread.reviewed_amount or Decimal(0)) != (amount or Decimal(0))
        if changed_kind or changed_amount:
            why = []
            if changed_kind:
                why.append("reason changed")
            if changed_amount:
                why.append(f"amount changed from {money(thread.reviewed_amount)} to {money(amount)}")
            return Transition(ThreadState(OPEN, None, None, None, True),
                              "Reopened automatically: " + " and ".join(why) + " since it was marked reviewed.")
        return Transition(thread)
    if thread.state == DEFERRED:
        return Transition(thread)
    return Transition(thread)


def needs_action(thread: ThreadState, today: dt.date) -> bool:
    if thread.state == OPEN:
        return True
    if thread.state == DEFERRED:
        return thread.deferred_until is None or thread.deferred_until <= today
    return False


def effective_label(thread: ThreadState, today: dt.date) -> str:
    if thread.state == DEFERRED and thread.deferred_until:
        if thread.deferred_until <= today:
            return f"Deferral ended {thread.deferred_until}"
        return f"Deferred until {thread.deferred_until}"
    if thread.state == OPEN and thread.reopened:
        return "Reopened"
    return STATE_LABELS[thread.state]
