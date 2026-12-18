"""Transactional services: committing snapshots and recording review actions."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from recon import engine, history, review
from recon.history import PriorFinding, full_run
from recon.pipeline import content_hash
from recon.records import BillingRecord, ChangeRecord

from .models import (BillingRow, ChangeRow, Contract, Finding, Membership, ReviewActivity, ReviewThread, Snapshot)


class ImportBlocked(Exception):
    """The import cannot be committed; message is safe to show."""


@dataclass
class CommitResult:
    snapshot: Snapshot
    replay: bool = False
    superseded: Snapshot | None = None


def today() -> dt.date:
    return timezone.localdate()


def _prior_context(contract: Contract, cutoff: dt.date):
    prior = (Snapshot.objects.filter(contract=contract, status=Snapshot.CONFIRMED, cutoff__lt=cutoff)
             .order_by("-cutoff").first())
    if prior is None:
        return None, {}
    kwargs = dict(
        prior_changes=[c.to_record() for c in prior.changes.all()],
        prior_lines=[l.to_record() for l in prior.lines.all()],
        prior_cutoff=prior.cutoff,
    )
    prior_findings = {}
    unresolved = []
    for f in prior.findings.select_related("thread"):
        ef = f.to_engine()
        prior_findings[f.key] = PriorFinding.from_finding(ef)
        if f.kind == engine.HISTORY and f.thread.state != review.REVIEWED:
            unresolved.append(ef)
    kwargs["prior_findings"] = prior_findings
    kwargs["unresolved_history"] = unresolved
    return prior, kwargs


def calculate(contract: Contract, cutoff: dt.date, changes: list[ChangeRecord], lines: list[BillingRecord]):
    """Dry-run calculation used by the import preview (same path as commit)."""
    prior, kwargs = _prior_context(contract, cutoff)
    return prior, full_run(changes, lines, cutoff, **kwargs)


def commit_snapshot(*, contract: Contract, cutoff: dt.date, changes: list[ChangeRecord], lines: list[BillingRecord],
                    changes_label: str, billing_label: str, user, zero_billing_confirmed: bool = False,
                    supersede_reason: str = "") -> CommitResult:
    """Atomically store a complete snapshot of both exports.

    * identical replays return the existing snapshot (idempotent, also under
      concurrency: the contract row is locked for the duration);
    * a different import for an already-confirmed cutoff requires an explicit
      supersession reason and keeps the prior version immutable;
    * cutoffs earlier than the latest confirmed cutoff cannot be changed.
    """
    digest = content_hash(contract.scope_key(), cutoff, changes, lines)
    if not lines and not zero_billing_confirmed:
        raise ImportBlocked("The billing export has no lines. Confirm that there are zero issued lines through the cutoff.")
    try:
        with transaction.atomic():
            locked = Contract.objects.select_for_update().get(pk=contract.pk)
            confirmed = Snapshot.objects.filter(contract=locked, status=Snapshot.CONFIRMED)
            existing = confirmed.filter(cutoff=cutoff).first()
            if existing and existing.content_hash == digest:
                return CommitResult(existing, replay=True)
            later = confirmed.filter(cutoff__gt=cutoff).order_by("-cutoff").first()
            if later:
                raise ImportBlocked(
                    f"A later cutoff ({later.cutoff}) is already confirmed. Earlier cutoffs are locked during the pilot "
                    "so history stays consistent.")
            if existing and not supersede_reason.strip():
                raise ImportBlocked(
                    f"Cutoff {cutoff} already has confirmed version {existing.version} with different data. To correct "
                    "it, choose “Replace this cutoff” and give a reason. The earlier version is kept for audit.")
            version = 1
            last = Snapshot.objects.filter(contract=locked, cutoff=cutoff).order_by("-version").first()
            if last:
                version = last.version + 1
            if existing:
                existing.status = Snapshot.SUPERSEDED
                existing.save(update_fields=["status"])

            prior, kwargs = _prior_context(locked, cutoff)
            result = full_run(changes, lines, cutoff, **kwargs)
            snap = Snapshot.objects.create(
                contract=locked, cutoff=cutoff, version=version, status=Snapshot.CONFIRMED, content_hash=digest,
                changes_label=changes_label[:160], billing_label=billing_label[:160],
                changes_rows=len(changes), billing_rows=len(lines), zero_billing_confirmed=zero_billing_confirmed,
                compared_to=prior, supersedes=existing, supersede_reason=supersede_reason.strip() if existing else "",
                confirmed_by=user, positive_balance=result.totals.positive_balance,
                above_approval=result.totals.above_approval, unmatched_billing=result.totals.unmatched_billing,
                manual_count=result.totals.manual_count, history_count=result.totals.history_count,
                not_evaluated=result.not_evaluated, exclusions=result.exclusions,
            )
            ChangeRow.objects.bulk_create([
                ChangeRow(snapshot=snap, change_id=c.change_id, status=c.status, amount=c.amount,
                          approved_on=c.approved_on, description=c.description[:500], source_row=c.row)
                for c in changes])
            BillingRow.objects.bulk_create([
                BillingRow(snapshot=snap, application_id=l.application_id, line_id=l.line_id, change_id=l.change_id,
                           period_end=l.period_end, status=l.status, period_gross=l.period_gross, source_row=l.row)
                for l in lines])
            _store_findings(snap, result, user)
            if existing:
                for thread in ReviewThread.objects.filter(contract=locked, findings__snapshot=snap).distinct():
                    ReviewActivity.objects.create(
                        thread=thread, actor=user, actor_name=_name(user), kind=ReviewActivity.SYSTEM, cutoff=cutoff,
                        text=f"Cutoff {cutoff} replaced by version {version}: {supersede_reason.strip()}")
            return CommitResult(snap, superseded=existing)
    except IntegrityError:
        # A concurrent identical submission won the race; return its result.
        snap = Snapshot.objects.filter(contract=contract, cutoff=cutoff, status=Snapshot.CONFIRMED,
                                       content_hash=digest).first()
        if snap:
            return CommitResult(snap, replay=True)
        raise ImportBlocked("Another import for this cutoff was confirmed at the same time. Reload and review it.")


def _name(user) -> str:
    member = getattr(user, "membership", None) if user else None
    return member.display_name if member else (user.get_username() if user else "System")


def _store_findings(snap: Snapshot, result, user) -> None:
    contract = snap.contract
    threads = {t.key: t for t in ReviewThread.objects.filter(contract=contract, key__in=[f.key for f in result.findings])}
    for order, f in enumerate(result.findings):
        thread = threads.get(f.key)
        if thread is None:
            thread = ReviewThread.objects.create(contract=contract, key=f.key, reference=f.reference,
                                                 first_seen_cutoff=snap.cutoff)
            threads[f.key] = thread
        else:
            transition = review.resurface(thread.as_state(), f.kind, f.amount_under_review)
            if transition.message:
                s = transition.state
                thread.state, thread.reviewed_kind, thread.reviewed_amount = s.state, "", None
                thread.deferred_until, thread.reopened, thread.reviewed_reason = None, True, ""
                thread.save()
                ReviewActivity.objects.create(thread=thread, kind=ReviewActivity.SYSTEM, cutoff=snap.cutoff,
                                              actor_name="BillingDesk", text=transition.message)
        if f.comparison == history.RESOLVED:
            ReviewActivity.objects.create(thread=thread, kind=ReviewActivity.SYSTEM, cutoff=snap.cutoff,
                                          actor_name="BillingDesk", text=f.change_summary)
        elif f.comparison == history.CHANGED:
            ReviewActivity.objects.create(thread=thread, kind=ReviewActivity.SYSTEM, cutoff=snap.cutoff,
                                          actor_name="BillingDesk", text=f.change_summary)
        Finding.objects.create(
            snapshot=snap, thread=thread, key=f.key, reference=f.reference, kind=f.kind, comparison=f.comparison,
            approved_amount=f.approved_amount, issued_total=f.issued_total, draft_total=f.draft_total,
            remainder=f.remainder, amount_under_review=f.amount_under_review, excluded=f.excluded,
            reason_detail=f.reason_detail, change_summary=f.change_summary, question=f.question,
            description=f.description[:500], arithmetic=f.arithmetic,
            evidence=[e.to_json() for e in f.evidence], sort_order=order)


# --- review actions ---------------------------------------------------------

ACTIONS = ("assign", "due", "comment", "defer", "review", "reopen")


def record_action(*, finding: Finding, member: Membership, action: str, data: dict) -> str:
    """Apply one review action. Never modifies the calculated finding."""
    thread = finding.thread
    cutoff = finding.snapshot.cutoff
    user = member.user
    log = lambda kind, text: ReviewActivity.objects.create(thread=thread, actor=user, actor_name=member.display_name,
                                                           kind=kind, text=text, cutoff=cutoff)
    with transaction.atomic():
        thread = ReviewThread.objects.select_for_update().get(pk=thread.pk)
        if action == "assign":
            assignee = data["assignee"]
            thread.assignee = assignee
            thread.save(update_fields=["assignee", "updated_at"])
            log(ReviewActivity.ASSIGN, f"Assigned to {assignee.display_name}." if assignee else "Unassigned.")
            return "Assignment saved."
        if action == "due":
            thread.due_on = data["due_on"]
            thread.save(update_fields=["due_on", "updated_at"])
            log(ReviewActivity.DUE, f"Due date set to {thread.due_on}." if thread.due_on else "Due date cleared.")
            return "Due date saved."
        if action == "comment":
            log(ReviewActivity.COMMENT, data["text"])
            return "Note added."
        if action == "defer":
            thread.state, thread.deferred_until = review.DEFERRED, data["until"]
            thread.save(update_fields=["state", "deferred_until", "updated_at"])
            note = f" {data['text']}" if data.get("text") else ""
            log(ReviewActivity.DEFER, f"Deferred until {thread.deferred_until}. Amounts stay in the totals.{note}")
            return f"Deferred until {thread.deferred_until}."
        if action == "review":
            reason = data["reason"]
            thread.state, thread.reviewed_reason = review.REVIEWED, reason
            thread.reviewed_kind, thread.reviewed_amount = finding.kind, finding.amount_under_review
            thread.deferred_until, thread.reopened = None, False
            thread.save()
            note = f" {data['text']}" if data.get("text") else ""
            log(ReviewActivity.REVIEW, f"Marked reviewed: {review.REVIEW_REASONS[reason]}.{note}")
            return "Marked reviewed. It will reopen if the balance or reason changes."
        if action == "reopen":
            thread.state, thread.deferred_until, thread.reopened = review.OPEN, None, True
            thread.reviewed_kind, thread.reviewed_amount, thread.reviewed_reason = "", None, ""
            thread.save()
            note = f" {data['text']}" if data.get("text") else ""
            log(ReviewActivity.REOPEN, f"Reopened.{note}")
            return "Reopened."
    raise ValueError("Unknown action")
