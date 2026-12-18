from __future__ import annotations

import csv
import datetime as dt
import io
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from recon import engine, history, review
from recon.values import human_date, money

from . import permissions as perms
from .exporting import safe_cell
from .forms import ACTION_FORMS
from django.utils.http import urlencode
from .models import Finding, ReviewActivity, Snapshot
from .services import record_action, today


# --- portfolio ----------------------------------------------------------------

def _contract_status(contract, latest, today_):
    """Data freshness flags for the portfolio."""
    nc = contract.next_cutoff
    if latest is None:
        return "missing", "No confirmed import yet"
    if nc and nc < today_ and latest.cutoff < nc:
        return "overdue", f"Cutoff {nc} passed; last import is {latest.cutoff}"
    if nc and (nc - latest.cutoff).days > 35:
        return "stale", f"Last import {latest.cutoff} misses at least one cutoff before {nc}"
    return "current", "Up to date"


@perms.member_required
@require_GET
def portfolio(request):
    member = request.member
    today_ = today()
    rows = []
    contracts = list(perms.contracts_for(member).order_by("project__client__name", "project__name", "contract_id"))
    client_filter = request.GET.get("client")
    if client_filter:
        client = perms.get_client(member, client_filter)
        contracts = [c for c in contracts if c.project.client_id == client.pk]
    for contract in contracts:
        latest = contract.latest_snapshot()
        open_q = 0
        if latest:
            for f in latest.findings.select_related("thread"):
                if f.is_open_kind and f.comparison != history.RESOLVED and f.thread.needs_action(today_):
                    open_q += 1
        status, status_text = _contract_status(contract, latest, today_)
        days_to = (contract.next_cutoff - today_).days if contract.next_cutoff else None
        rows.append({"contract": contract, "client": contract.project.client, "project": contract.project,
                     "latest": latest, "open": open_q, "status": status, "status_text": status_text,
                     "days_to": days_to})
    rank = {"overdue": 0, "missing": 1, "stale": 2, "current": 3}
    rows.sort(key=lambda r: (rank[r["status"]], r["contract"].next_cutoff or dt.date.max, -r["open"],
                             r["client"].name))
    return render(request, "desk/portfolio.html", {"rows": rows, "today": today_, "client_filter": client_filter,
                                                   "has_clients": perms.clients_for(member).exists()})


# --- contract review -------------------------------------------------------------

AGE_BUCKETS = {"0-30": (0, 30), "31-60": (31, 60), "61+": (61, 10**6)}


def _rows_for(snapshot: Snapshot, today_):
    findings = list(snapshot.findings.select_related("thread", "thread__assignee"))
    for f in findings:
        f.age_days = (snapshot.cutoff - f.thread.first_seen_cutoff).days
        f.needs_action = f.is_open_kind and f.comparison != history.RESOLVED and f.thread.needs_action(today_)
        f.state_label = f.thread.state_label(today_)
    return findings


def _apply_filters(findings, params):
    cmp_ = params.get("status", "")
    state = params.get("state", "")
    assignee = params.get("assignee", "")
    reason = params.get("reason", "")
    age = params.get("age", "")
    out = []
    for f in findings:
        if reason:
            if f.kind != reason:
                continue
        elif f.kind == engine.BALANCED and f.comparison != history.RESOLVED:
            continue  # balanced rows only on request
        if cmp_ == "reopened":
            if not f.thread.reopened:
                continue
        elif cmp_ and f.comparison != cmp_:
            continue
        if state == "action" and not f.needs_action:
            continue
        if state in (review.REVIEWED, review.DEFERRED, review.OPEN) and f.thread.state != state:
            continue
        if assignee == "none" and f.thread.assignee_id:
            continue
        if assignee and assignee != "none" and str(f.thread.assignee_id) != assignee:
            continue
        if age in AGE_BUCKETS:
            lo, hi = AGE_BUCKETS[age]
            if not lo <= f.age_days <= hi:
                continue
        out.append(f)
    return out


def _review_context(request, contract, snapshot, selected=None):
    member = request.member
    today_ = today()
    all_rows = _rows_for(snapshot, today_) if snapshot else []
    rows = _apply_filters(all_rows, request.GET) if snapshot else []
    snapshots = list(contract.confirmed_snapshots())
    filters_active = any(request.GET.get(k) for k in ("status", "state", "assignee", "reason", "age"))
    base = reverse("desk:contract", args=[contract.pk])
    superseded_view = bool(snapshot and snapshot.status != Snapshot.CONFIRMED)
    if superseded_view:
        scope = [("snapshot", str(snapshot.pk))]
    elif snapshot:
        scope = [("cutoff", snapshot.cutoff.isoformat())]
    else:
        scope = []
    from django.utils.http import urlencode
    scope_qs = urlencode(scope)
    filter_qs = request.GET.copy()
    filter_qs.pop("partial", None)
    for k, _ in scope:
        filter_qs.pop(k, None)
    full_qs = "&".join(x for x in (scope_qs, filter_qs.urlencode()) if x)
    for f in all_rows:
        f.select_value = str(f.pk)
        f.url = reverse("desk:finding", args=[f.pk]) + (f"?{full_qs}" if full_qs else "")
    if selected is not None:
        selected.select_value = str(selected.pk)
    members = perms.assignable_members(contract.project.client)
    cutoff_options = [{"value": s.cutoff.isoformat(), "label": f"{s.cutoff:%b} {s.cutoff.day}, {s.cutoff.year}" + (" (latest)" if i == 0 else ""),
                       "url": f"{base}?cutoff={s.cutoff.isoformat()}", "selected": snapshot and s.pk == snapshot.pk}
                      for i, s in enumerate(snapshots)]
    can_edit = member.can_edit
    return {
        "contract": contract, "client": contract.project.client, "project": contract.project,
        "snapshot": snapshot, "snapshots": snapshots, "rows": rows, "all_count": len(all_rows),
        "selected": selected, "today": today_,
        "kinds": [(k, engine.KIND_LABELS[k]) for k in engine.KIND_ORDER],
        "comparisons": [("new", "New"), ("carried", "Carried forward"), ("changed", "Changed"),
                        ("reopened", "Reopened"), ("resolved", "Resolved")],
        "states": [("action", "Needs action"), ("open", "Open"), ("deferred", "Deferred"), ("reviewed", "Reviewed")],
        "ages": list(AGE_BUCKETS),
        "assignee_options": [(m.pk, m.display_name) for m in members],
        "filters": request.GET, "filters_active": filters_active,
        "list_url": base + (f"?{full_qs}" if full_qs else ""), "list_url_base": base,
        "clear_url": base + (f"?{scope_qs}" if scope_qs else ""),
        "cutoff_options": cutoff_options if not superseded_view else [],
        "cutoff_fixed": snapshot.cutoff if superseded_view else None,
        "cutoff_hidden": [], "keep_cutoff": snapshot.cutoff.isoformat() if snapshot and not superseded_view else "",
        "output_hidden": scope,
        "links": {
            "import": reverse("desk:import_start", args=[contract.pk]) if can_edit else None,
            "history": reverse("desk:history", args=[contract.pk]),
            "settings": reverse("desk:contract_settings", args=[contract.pk]) if can_edit else None,
            "sheet": reverse("desk:meeting_sheet", args=[contract.pk]),
            "email": reverse("desk:email_draft", args=[contract.pk]),
            "csv": reverse("desk:export_csv", args=[contract.pk]) if can_edit else None,
        },
        "can_edit": can_edit, "is_latest": bool(snapshot and snapshots and snapshot.pk == snapshots[0].pk),
        "is_superseded_view": superseded_view,
        "needs_action_count": sum(1 for r in all_rows if r.needs_action),
    }


@perms.member_required
@require_GET
def contract_review(request, pk):
    contract = perms.get_contract(request.member, pk)
    snapshot = _pick_snapshot(contract, request)
    return render(request, "desk/review.html", _review_context(request, contract, snapshot))


def _pick_snapshot(contract, request):
    snap_id = request.GET.get("snapshot")
    if snap_id:
        try:
            return contract.snapshots.get(pk=int(snap_id))
        except (Snapshot.DoesNotExist, ValueError):
            raise Http404("Unknown snapshot.")
    return perms.snapshot_for(contract, request.GET.get("cutoff"))


def _detail_context(request, finding):
    member = request.member
    today_ = today()
    contract = finding.snapshot.contract
    thread = finding.thread
    activity = list(thread.activity.all())
    finding.age_days = (finding.snapshot.cutoff - thread.first_seen_cutoff).days
    finding.select_value = str(finding.pk)
    project = contract.project
    members = perms.assignable_members(project.client)
    later = (Snapshot.objects.filter(contract=contract, status=Snapshot.CONFIRMED, cutoff__gt=finding.snapshot.cutoff)
             .exists())
    qs = request.GET.copy()
    qs.pop("partial", None)
    back_qs = f"?{qs.urlencode()}" if qs else ""
    list_qs = qs.copy()
    if finding.snapshot.status == Snapshot.CONFIRMED:
        list_qs.pop("snapshot", None)
        list_qs["cutoff"] = finding.snapshot.cutoff.isoformat()
    return {
        "f": finding, "thread": thread, "activity": activity, "contract": contract, "project": project,
        "client": project.client, "snapshot": finding.snapshot, "can_edit": member.can_edit,
        "assign_options": [(m.pk, m.display_name, m.pk == thread.assignee_id) for m in members],
        "reasons": list(review.REVIEW_REASONS.items()), "today": today_,
        "state_label": thread.state_label(today_),
        "is_superseded": finding.snapshot.status != Snapshot.CONFIRMED, "has_later": later,
        "action_base": reverse("desk:finding_action", args=[finding.pk, "x"])[:-2],
        "back_qs": back_qs,
        "list_url": reverse("desk:contract", args=[contract.pk]) + f"?{list_qs.urlencode()}",
    }


@perms.member_required
@require_GET
def finding_detail(request, pk):
    finding = perms.get_finding(request.member, pk)
    ctx = _detail_context(request, finding)
    if request.GET.get("partial") == "1":
        return render(request, "desk/_finding_panel.html", ctx)
    contract = finding.snapshot.contract
    review_ctx = _review_context(request, contract, finding.snapshot, selected=finding)
    review_ctx.update(ctx)
    return render(request, "desk/review.html", review_ctx)


@perms.member_required
@require_POST
def finding_action(request, pk, action):
    finding = perms.get_finding(request.member, pk, edit=True)
    if action not in ACTION_FORMS:
        raise Http404()
    if finding.snapshot.status != Snapshot.CONFIRMED:
        raise PermissionDenied("This version was superseded. Review actions belong on the current version.")
    today_ = today()
    members = perms.assignable_members(finding.snapshot.contract.project.client)
    cls = ACTION_FORMS[action]
    if action == "assign":
        form = cls(request.POST, members=members)
    elif action == "defer":
        form = cls(request.POST, today=today_)
    else:
        form = cls(request.POST)
    target = reverse("desk:finding", args=[finding.pk])
    back = request.POST.get("back", "")
    if back.startswith("?") and "\n" not in back:
        target += back
    if not form.is_valid():
        errors = "; ".join(e for errs in form.errors.values() for e in errs)
        messages.error(request, f"Not saved: {errors}")
        return redirect(target + "#panel")
    msg = record_action(finding=finding, member=request.member, action=action, data=form.cleaned_data)
    messages.success(request, msg)
    return redirect(target + "#panel")


# --- outputs ------------------------------------------------------------------------

def _selected_findings(request, snapshot):
    ids = request.GET.getlist("f")
    qs = snapshot.findings.select_related("thread", "thread__assignee")
    if ids:
        try:
            wanted = {int(i) for i in ids}
        except ValueError:
            raise Http404()
        found = [f for f in qs if f.pk in wanted]
        if len(found) != len(wanted):
            raise Http404("Finding not in this cutoff.")  # forged or cross-contract id
        return found, True
    today_ = today()
    return [f for f in qs if f.is_open_kind and f.comparison != history.RESOLVED], False


def _out_context(request, pk):
    contract = perms.get_contract(request.member, pk)
    snapshot = _pick_snapshot(contract, request)
    if snapshot is None:
        raise Http404("No confirmed import.")
    findings, explicit = _selected_findings(request, snapshot)
    include_notes = request.GET.get("notes") == "1"
    for f in findings:
        f.notes = [a for a in f.thread.activity.all() if a.kind in (ReviewActivity.COMMENT, ReviewActivity.REVIEW,
                                                                     ReviewActivity.DEFER)] if include_notes else []
    total_review = sum((f.amount_under_review or Decimal(0)) for f in findings
                       if f.kind in engine.POSITIVE_KINDS and not f.excluded)
    return {"contract": contract, "project": contract.project, "client": contract.project.client,
            "snapshot": snapshot, "findings": findings, "explicit": explicit, "include_notes": include_notes,
            "selected_positive": total_review, "generated": today(), "member": request.member,
            "ids": [f.pk for f in findings],
            "back_url": reverse("desk:contract", args=[contract.pk]) + (
                f"?cutoff={snapshot.cutoff.isoformat()}" if snapshot.status == Snapshot.CONFIRMED else f"?snapshot={snapshot.pk}")}


@perms.member_required
@require_GET
def meeting_sheet(request, pk):
    return render(request, "desk/meeting_sheet.html", _out_context(request, pk))


@perms.member_required
@require_GET
def export_csv(request, pk):
    if not request.member.can_edit:
        raise PermissionDenied("Read-only members cannot export.")
    ctx = _out_context(request, pk)
    buf = io.StringIO()
    w = csv.writer(buf)
    header = ["as_of", "client", "project", "contract", "reference", "reason", "vs_prior_cutoff",
              "amount_under_review", "approved_amount", "issued_total", "suggested_action", "owner", "due_date",
              "review_state"]
    if ctx["include_notes"]:
        header.append("internal_notes")
    w.writerow(header)
    snap = ctx["snapshot"]
    today_ = today()
    for f in ctx["findings"]:
        row = [snap.cutoff.isoformat(), safe_cell(ctx["client"].name), safe_cell(ctx["project"].name),
               safe_cell(ctx["contract"].contract_id), safe_cell(f.reference), f.label, f.comparison_label,
               "" if f.amount_under_review is None else f"{f.amount_under_review:.2f}",
               "" if f.approved_amount is None else f"{f.approved_amount:.2f}", f"{f.issued_total:.2f}",
               safe_cell(f.question or f.reason_detail),
               safe_cell(f.thread.assignee.display_name if f.thread.assignee else ""),
               f.thread.due_on.isoformat() if f.thread.due_on else "", f.thread.state_label(today_)]
        if ctx["include_notes"]:
            row.append(safe_cell(" | ".join(f"{a.cutoff or ''} {a.actor_name}: {a.text}" for a in f.notes)))
        w.writerow(row)
    response = HttpResponse("﻿" + buf.getvalue(), content_type="text/csv; charset=utf-8")
    name = f"billingdesk-{ctx['contract'].pk}-{snap.cutoff.isoformat()}.csv"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@perms.member_required
@require_GET
def email_draft(request, pk):
    ctx = _out_context(request, pk)
    project, snap = ctx["project"], ctx["snapshot"]
    asked = [f for f in ctx["findings"] if f.question]
    greeting = project.pm_name.split()[0] if project.pm_name else "there"
    lines = [f"Hi {greeting},", "",
             f"Before we submit the next {ctx['client'].name} application for {project.name} (contract "
             f"{ctx['contract'].contract_id}), could you help with {'this question' if len(asked) == 1 else 'these questions'}? "
             f"Figures are from the exports as of {human_date(snap.cutoff)}.", ""]
    for i, f in enumerate(asked, 1):
        amount = money(f.amount_under_review) if f.amount_under_review is not None else "amount under review"
        due = f" (needed by {human_date(f.thread.due_on)})" if f.thread.due_on else ""
        lines.append(f"{i}. Change {f.reference} — {f.label}, {amount}{due}")
        lines.append(f"   {f.question}")
        lines.append("")
    lines += ["These are open questions from our reconciliation, not conclusions that anything is billable or owed.",
              "", "Thanks,", ctx["member"].display_name]
    ctx["subject"] = f"{project.name} / {ctx['contract'].contract_id}: billing questions as of {human_date(snap.cutoff)}"
    ctx["body"] = "\n".join(lines)
    ctx["to"] = project.pm_email
    return render(request, "desk/email_draft.html", ctx)


@perms.member_required
@require_GET
def contract_history(request, pk):
    contract = perms.get_contract(request.member, pk)
    snaps = contract.snapshots.select_related("confirmed_by", "supersedes", "compared_to").order_by("-cutoff", "-version")
    return render(request, "desk/history.html", {"contract": contract, "project": contract.project,
                                                 "client": contract.project.client, "snaps": snaps})
