from __future__ import annotations

import csv
import datetime as dt
import io
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.cache import cache
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from desk.exporting import safe_cell
from desk.forms import CommentForm, DeferForm, DueForm, ReopenForm, ReviewForm
from desk.views_manage import _client_ip, throttle_key
from desk.views_review import AGE_BUCKETS, _apply_filters
from recon import engine, history, review
from recon.values import human_date, money

from . import demo
from .models import PilotRequest

DEMO_SESSION_SECONDS = 2 * 60 * 60


# --- home -------------------------------------------------------------------------

@require_GET
def home(request):
    month_param = request.GET.get("month")
    try:
        month = demo.get_month("linden", month_param)
    except KeyError:
        raise Http404()
    rows = [f for f in month.result.findings if f.kind != engine.BALANCED or f.comparison == history.RESOLVED]
    rows += [f for f in month.result.findings if f.kind == engine.BALANCED and f.comparison != history.RESOLVED]
    cfg = demo.CLIENTS["linden"]
    return render(request, "public/home.html", {
        "month": month, "rows": rows, "cfg": cfg, "months": demo.months("linden"),
        "kinds": engine.KIND_LABELS, "comparisons": history.COMPARISON_LABELS,
    })


# --- sample workspace ---------------------------------------------------------------

def _demo_scope(request, slug=None, month_param=None):
    slug = slug or request.GET.get("client") or "linden"
    if slug not in demo.CLIENTS:
        raise Http404()
    try:
        month = demo.get_month(slug, month_param if month_param is not None else request.GET.get("month"))
    except KeyError:
        raise Http404()
    if not request.user.is_authenticated:
        request.session.set_expiry(DEMO_SESSION_SECONDS)
    state = demo.load_state(request.session)
    if demo.apply_resurfacing(state, slug, month):
        request.session.modified = True
    return slug, month, state


def _demo_common(slug, month, state):
    cfg = demo.CLIENTS[slug]
    client = type("C", (), {"name": cfg["name"], "pk": slug})()
    project = type("P", (), {"name": cfg["project"], "pm_name": cfg["pm_name"], "pm_email": cfg["pm_email"]})()
    contract = type("K", (), {"contract_id": cfg["contract"], "pk": slug})()
    base = reverse("demo")
    ms = demo.months(slug)
    return {
        "demo": {"firm": demo.FIRM, "me": demo.ME, "client_slug": slug,
                 "clients": [{"slug": c["slug"], "name": c["name"]} for c in demo.CLIENTS.values()]},
        "client": client, "project": project, "contract": contract,
        "snapshot": demo.snapshot_view(slug, month),
        "cutoff_options": [{"value": m.cutoff.isoformat(), "label": f"{m.cutoff:%b} {m.cutoff.day}, {m.cutoff.year}",
                            "url": f"{base}?{urlencode({'client': slug, 'month': m.cutoff.isoformat()})}",
                            "selected": m.cutoff == month.cutoff} for m in ms],
        "cutoff_param": "month", "cutoff_hidden": [("client", slug)], "list_url_base": base,
    }


def _demo_rows(slug, month, state):
    threads = state["threads"].get(slug, {})
    return [demo.wrap(slug, month, f, threads.get(f.key)) for f in month.result.findings]


def _demo_review_context(request, slug, month, state, selected_ref=None):
    ctx = _demo_common(slug, month, state)
    all_rows = _demo_rows(slug, month, state)
    rows = _apply_filters(all_rows, request.GET)
    scope = {"client": slug, "month": month.cutoff.isoformat()}
    filter_qs = request.GET.copy()
    for k in ("client", "month", "partial"):
        filter_qs.pop(k, None)
    fq = filter_qs.urlencode()
    for f in all_rows:
        f.url = reverse("demo_finding", args=[slug, month.cutoff.isoformat(), f.reference]) + (f"?{fq}" if fq else "")
    base = reverse("demo")
    filters_active = any(request.GET.get(k) for k in ("status", "state", "assignee", "reason", "age"))
    ctx.update({
        "rows": rows, "all_count": len(all_rows), "filters": request.GET, "filters_active": filters_active,
        "kinds": [(k, engine.KIND_LABELS[k]) for k in engine.KIND_ORDER if k != engine.HISTORY],
        "comparisons": [("new", "New"), ("carried", "Carried forward"), ("changed", "Changed"),
                        ("reopened", "Reopened"), ("resolved", "Resolved")],
        "states": [("action", "Needs action"), ("open", "Open"), ("deferred", "Deferred"), ("reviewed", "Reviewed")],
        "ages": list(AGE_BUCKETS), "assignee_options": [(p, p) for p in demo.PEOPLE],
        "list_url": f"{base}?{urlencode(scope)}" + (f"&{fq}" if fq else ""),
        "clear_url": f"{base}?{urlencode(scope)}",
        "keep_cutoff": month.cutoff.isoformat(), "output_hidden": list(scope.items()),
        "links": {"sheet": reverse("demo_sheet"), "email": reverse("demo_email"), "csv": reverse("demo_csv")},
        "can_edit": True, "needs_action_count": sum(1 for r in all_rows if r.needs_action),
        "demo_notice": None if month.prior_cutoff or slug != "linden" else
        "Try it: open 007 to trace the two billing lines, then switch the cutoff to November 30 to see what carried forward.",
    })
    if selected_ref is not None:
        match = [r for r in all_rows if r.reference == selected_ref]
        if not match:
            raise Http404()
        ctx["selected"] = match[0]
        ctx.update(_demo_panel_context(request, slug, month, state, match[0]))
    return ctx


def _demo_panel_context(request, slug, month, state, f):
    t = state["threads"].get(slug, {}).get(f.key)
    cfg = demo.CLIENTS[slug]
    qs = request.GET.copy()
    qs.pop("partial", None)
    scope = {"client": slug, "month": month.cutoff.isoformat()}
    return {
        "f": f, "thread": f.thread, "activity": demo.activity_for(slug, month, f.key, t),
        "can_edit": True, "assign_options": [(p, p, f.thread.assignee_id == p) for p in demo.PEOPLE],
        "reasons": list(review.REVIEW_REASONS.items()), "state_label": f.state_label,
        "is_superseded": False, "has_later": month.cutoff < demo.months(slug)[-1].cutoff,
        "action_base": reverse("demo_action", args=[slug, month.cutoff.isoformat(), f.reference, "x"])[:-2],
        "back_qs": f"?{qs.urlencode()}" if qs else "",
        "list_url": f"{reverse('demo')}?{urlencode(scope)}" + (f"&{qs.urlencode()}" if qs else ""),
    }


@require_GET
def demo_view(request):
    slug, month, state = _demo_scope(request)
    return render(request, "public/demo.html", _demo_review_context(request, slug, month, state))


@require_GET
def demo_finding(request, slug, month, ref):
    slug, month_obj, state = _demo_scope(request, slug, month)
    ctx = _demo_review_context(request, slug, month_obj, state, selected_ref=ref)
    if request.GET.get("partial") == "1":
        return render(request, "partials/finding_panel.html", ctx)
    return render(request, "public/demo.html", ctx)


class DemoAssignForm(forms.Form):
    assignee = forms.ChoiceField(choices=[("", "Unassigned")] + [(p, p) for p in demo.PEOPLE], required=False)


@require_POST
def demo_action(request, slug, month, ref, action):
    slug, month_obj, state = _demo_scope(request, slug, month)
    finding = next((f for f in month_obj.result.findings if f.reference == ref), None)
    if finding is None:
        raise Http404()
    today = demo.demo_today(month_obj)
    forms_map = {"assign": DemoAssignForm, "due": DueForm, "comment": CommentForm, "defer": DeferForm,
                 "review": ReviewForm, "reopen": ReopenForm}
    if action not in forms_map:
        raise Http404()
    form = forms_map[action](request.POST, today=today) if action == "defer" else forms_map[action](request.POST)
    target = reverse("demo_finding", args=[slug, month_obj.cutoff.isoformat(), ref])
    back = request.POST.get("back", "")
    if back.startswith("?") and "\n" not in back:
        target += back
    if not form.is_valid():
        messages.error(request, "Not saved: " + "; ".join(e for errs in form.errors.values() for e in errs))
        return redirect(target + "#panel")
    d = form.cleaned_data
    t = demo.thread_dict(state, slug, finding.key)
    log = lambda kind, text: t["activity"].append({"kind": kind, "actor_name": demo.ME,
                                                   "cutoff": month_obj.cutoff.isoformat(), "text": text})
    if action == "assign":
        t["assignee"] = d["assignee"] or None
        log("assign", f"Assigned to {d['assignee']}." if d["assignee"] else "Unassigned.")
        msg = "Assignment saved (sample only)."
    elif action == "due":
        t["due_on"] = d["due_on"].isoformat() if d["due_on"] else None
        log("due", f"Due date set to {d['due_on']}." if d["due_on"] else "Due date cleared.")
        msg = "Due date saved (sample only)."
    elif action == "comment":
        log("comment", d["text"])
        msg = "Note added (sample only)."
    elif action == "defer":
        t.update(state="deferred", deferred_until=d["until"].isoformat())
        log("defer", f"Deferred until {d['until']}. Amounts stay in the totals." + (f" {d['text']}" if d.get("text") else ""))
        msg = f"Deferred until {d['until']}."
    elif action == "review":
        t.update(state="reviewed", reviewed_kind=finding.kind, reviewed_reason=d["reason"], deferred_until=None,
                 reviewed_amount=str(finding.amount_under_review) if finding.amount_under_review is not None else None,
                 reopened=False, reviewed_cutoff=month_obj.cutoff.isoformat())
        log("review", f"Marked reviewed: {review.REVIEW_REASONS[d['reason']]}." + (f" {d['text']}" if d.get("text") else ""))
        msg = "Marked reviewed. It reopens if the balance or reason changes at a later cutoff."
    else:
        t.update(state="open", deferred_until=None, reopened=True, reviewed_kind=None, reviewed_amount=None,
                 reviewed_reason="", reviewed_cutoff=None)
        log("reopen", "Reopened." + (f" {d['text']}" if d.get("text") else ""))
        msg = "Reopened."
    request.session.modified = True
    messages.success(request, msg)
    return redirect(target + "#panel")


@require_POST
def demo_reset(request):
    request.session.pop(demo.SESSION_KEY, None)
    messages.success(request, "Sample reset to its starting state.")
    return redirect("demo")


def _demo_outputs(request):
    slug, month, state = _demo_scope(request)
    ctx = _demo_common(slug, month, state)
    rows = _demo_rows(slug, month, state)
    ids = request.GET.getlist("f")
    if ids:
        wanted = set(ids)
        findings = [r for r in rows if r.reference in wanted]
        if len(findings) != len(wanted):
            raise Http404()
    else:
        findings = [r for r in rows if r.is_open_kind and r.comparison != history.RESOLVED]
    include_notes = request.GET.get("notes") == "1"
    threads = state["threads"].get(slug, {})
    for f in findings:
        f.notes = [a for a in demo.activity_for(slug, month, f.key, threads.get(f.key))
                   if a.kind in ("comment", "review", "defer")] if include_notes else []
    ctx.update({"findings": findings, "include_notes": include_notes, "generated": dt.date.today(),
                "selected_positive": sum((f.amount_under_review or Decimal(0)) for f in findings
                                         if f.kind in engine.POSITIVE_KINDS and not f.excluded),
                "back_url": f"{reverse('demo')}?{urlencode({'client': slug, 'month': month.cutoff.isoformat()})}"})
    return ctx


@require_GET
def demo_sheet(request):
    return render(request, "desk/meeting_sheet.html", _demo_outputs(request))


@require_GET
def demo_email(request):
    ctx = _demo_outputs(request)
    project, snap = ctx["project"], ctx["snapshot"]
    asked = [f for f in ctx["findings"] if f.question]
    lines = [f"Hi {project.pm_name.split()[0]},", "",
             f"Before we submit the next {ctx['client'].name} application for {project.name} (contract "
             f"{ctx['contract'].contract_id}), could you help with {'this question' if len(asked) == 1 else 'these questions'}? "
             f"Figures are from the exports as of {human_date(snap.cutoff)}.", ""]
    for i, f in enumerate(asked, 1):
        amount = money(f.amount_under_review) if f.amount_under_review is not None else "amount under review"
        due = f" (needed by {human_date(f.thread.due_on)})" if f.thread.due_on else ""
        lines += [f"{i}. Change {f.reference} — {f.label}, {amount}{due}", f"   {f.question}", ""]
    lines += ["These are open questions from our reconciliation, not conclusions that anything is billable or owed.",
              "", "Thanks,", demo.ME]
    ctx.update({"subject": f"{project.name} / {ctx['contract'].contract_id}: billing questions as of {human_date(snap.cutoff)}",
                "body": "\n".join(lines), "to": project.pm_email, "cutoff_options": []})
    return render(request, "desk/email_draft.html", ctx)


@require_GET
def demo_csv(request):
    ctx = _demo_outputs(request)
    buf = io.StringIO()
    w = csv.writer(buf)
    header = ["as_of", "client", "project", "contract", "reference", "reason", "vs_prior_cutoff", "amount_under_review",
              "approved_amount", "issued_total", "suggested_action", "owner", "due_date", "review_state"]
    if ctx["include_notes"]:
        header.append("internal_notes")
    w.writerow(header)
    for f in ctx["findings"]:
        row = [ctx["snapshot"].cutoff.isoformat(), ctx["client"].name, ctx["project"].name, ctx["contract"].contract_id,
               safe_cell(f.reference), f.label, f.comparison_label,
               "" if f.amount_under_review is None else f"{f.amount_under_review:.2f}",
               "" if f.approved_amount is None else f"{f.approved_amount:.2f}", f"{f.issued_total:.2f}",
               safe_cell(f.question or f.reason_detail),
               safe_cell(f.thread.assignee.display_name if f.thread.assignee else ""),
               f.thread.due_on.isoformat() if f.thread.due_on else "", f.state_label]
        if ctx["include_notes"]:
            row.append(safe_cell(" | ".join(f"{a.cutoff} {a.actor_name}: {a.text}" for a in f.notes)))
        w.writerow(row)
    resp = HttpResponse("﻿" + buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="billingdesk-sample-{ctx["snapshot"].cutoff.isoformat()}.csv"'
    return resp


@require_GET
def demo_samples(request):
    return render(request, "public/samples.html", {"files": demo.SAMPLE_FILES,
                                                   "demo": {"firm": demo.FIRM, "me": demo.ME, "client_slug": "linden",
                                                            "clients": [{"slug": c["slug"], "name": c["name"]} for c in demo.CLIENTS.values()]}})


@require_GET
def sample_csv(request, name):
    if name not in demo.SAMPLE_FILES:
        raise Http404()
    resp = FileResponse(open(demo.FIXTURES / name, "rb"), as_attachment=True, filename=name, content_type="text/csv")
    return resp


# --- pilot requests ---------------------------------------------------------------

class PilotForm(forms.ModelForm):
    website = forms.CharField(required=False, label="Leave this empty", widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))

    class Meta:
        model = PilotRequest
        fields = ["email", "firm", "active_clients", "current_process", "process_notes"]
        widgets = {"process_notes": forms.Textarea(attrs={"rows": 4, "maxlength": 1000}),
                   "active_clients": forms.NumberInput(attrs={"min": 1, "max": 1000})}
        help_texts = {
            "active_clients": "Clients you prepare progress billing for in a typical month.",
            "process_notes": "Describe the process only. Please don't paste client names, amounts or records.",
        }

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_firm(self):
        return self.cleaned_data["firm"].strip()


@require_http_methods(["GET", "POST"])
def pilot(request):
    form = PilotForm(request.POST or None)
    if request.method == "POST":
        key = throttle_key("pilot", _client_ip(request))
        if cache.get(key, 0) >= settings.PILOT_REQUEST_LIMIT:
            form.add_error(None, "Too many requests from this network. Please try again in an hour.")
            return render(request, "public/pilot.html", {"form": form}, status=429)
        if form.is_valid():
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, settings.PILOT_REQUEST_WINDOW)
            if not form.cleaned_data.get("website"):  # honeypot filled = silently dropped
                form.save()
            return redirect("pilot_thanks")
    return render(request, "public/pilot.html", {"form": form})


@require_GET
def pilot_thanks(request):
    return render(request, "public/pilot_thanks.html")


@staff_member_required
@require_http_methods(["GET", "POST"])
def staff_pilots(request):
    if request.method == "POST":
        try:
            req = PilotRequest.objects.get(pk=int(request.POST.get("id", "")))
        except (PilotRequest.DoesNotExist, ValueError):
            raise Http404()
        req.handled = request.POST.get("handled") == "1"
        req.save(update_fields=["handled"])
        messages.success(request, "Updated.")
        return redirect("staff_pilots")
    return render(request, "public/staff_pilots.html", {"requests": PilotRequest.objects.all()[:500]})


# --- errors -------------------------------------------------------------------------

def error_403(request, exception=None):
    return render(request, "errors/403.html", status=403)


def error_404(request, exception=None):
    return render(request, "errors/404.html", status=404)


def error_500(request):
    return render(request, "errors/500.html", status=500)
