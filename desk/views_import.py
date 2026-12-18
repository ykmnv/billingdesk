from __future__ import annotations

import datetime as dt
import re

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from recon import engine
from recon.pipeline import validate_tables
from recon.tables import BILLING, CHANGES, FIELDS, FILE_LABELS, Table, TableError, header_drift, read_table, suggest_mapping

from . import permissions as perms
from .forms import CommitForm, ImportStartForm, MappingForm
from .models import ColumnMapping, ImportDraft, Snapshot
from .services import ImportBlocked, calculate, commit_snapshot, today


def _label(name: str) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return (name or "upload.csv")[:160]


def _saved_map(client, file_type, headers):
    saved = ColumnMapping.objects.filter(client=client, file_type=file_type).first()
    if not saved:
        return None, suggest_mapping(file_type, headers), None
    added, removed = header_drift(saved.headers, headers)
    usable = {t: s for t, s in saved.mapping.items() if s in headers}
    drift = (added, removed) if (added or removed) else None
    if drift:
        merged = suggest_mapping(file_type, headers) | usable
        return saved, merged, drift
    return saved, usable, None


def _purge_expired():
    ImportDraft.objects.filter(expires_at__lte=timezone.now()).delete()


@perms.member_required
@require_http_methods(["GET", "POST"])
def import_start(request, pk):
    contract = perms.get_contract(request.member, pk, edit=True)
    _purge_expired()
    today_ = today()
    latest = contract.latest_snapshot()
    form = ImportStartForm(request.POST or None, request.FILES or None, today=today_,
                           initial={"cutoff": contract.next_cutoff if contract.next_cutoff and contract.next_cutoff <= today_ else None})
    if request.method == "POST" and form.is_valid():
        tables = {}
        for field, file_type in (("changes_file", CHANGES), ("billing_file", BILLING)):
            upload = form.cleaned_data[field]
            data = upload.read()
            upload.close()  # raw bytes are discarded after parsing
            try:
                tables[file_type] = read_table(data)
            except TableError as exc:
                form.add_error(field, str(exc))
            del data
        if not form.errors:
            client = contract.project.client
            c_saved, c_map, c_drift = _saved_map(client, CHANGES, tables[CHANGES].headers)
            b_saved, b_map, b_drift = _saved_map(client, BILLING, tables[BILLING].headers)
            auto = bool(c_saved and b_saved and not c_drift and not b_drift)
            draft = ImportDraft.objects.create(
                contract=contract, created_by=request.user, cutoff=form.cleaned_data["cutoff"],
                changes_label=_label(form.cleaned_data["changes_file"].name),
                billing_label=_label(form.cleaned_data["billing_file"].name),
                changes_table=tables[CHANGES].to_json(), billing_table=tables[BILLING].to_json(),
                changes_map=c_map, billing_map=b_map, mapping_confirmed=auto,
                expires_at=timezone.now() + dt.timedelta(minutes=settings.IMPORT_DRAFT_MINUTES))
            if auto:
                messages.info(request, "Saved column mappings for this client were applied. You can still edit them.")
                return redirect("desk:import_preview", draft.pk)
            return redirect("desk:import_map", draft.pk)
    return render(request, "desk/import_start.html", {
        "form": form, "contract": contract, "project": contract.project, "client": contract.project.client,
        "latest": latest, "fields": FIELDS, "labels": FILE_LABELS,
        "mappings": ColumnMapping.objects.filter(client=contract.project.client),
    })


def _draft_or_expired(request, pk):
    draft = perms.get_draft(request.member, pk)
    if draft.expired:
        contract_pk = draft.contract_id
        draft.delete()
        messages.warning(request, "That import preview expired and was discarded. Upload the files again.")
        return None, redirect("desk:import_start", contract_pk)
    return draft, None


@perms.member_required
@require_http_methods(["GET", "POST"])
def import_map(request, pk):
    draft, bounce = _draft_or_expired(request, pk)
    if bounce:
        return bounce
    ct, bt = Table.from_json(draft.changes_table), Table.from_json(draft.billing_table)
    client = draft.contract.project.client
    _, _, c_drift = _saved_map(client, CHANGES, ct.headers)
    _, _, b_drift = _saved_map(client, BILLING, bt.headers)
    form = MappingForm(request.POST or None, changes_headers=ct.headers, billing_headers=bt.headers,
                       initial_changes=draft.changes_map, initial_billing=draft.billing_map)
    problems = {}
    if request.method == "POST" and form.is_valid():
        from recon.tables import mapping_problems
        c_map, b_map = form.mapping(CHANGES), form.mapping(BILLING)
        problems = {CHANGES: mapping_problems(CHANGES, ct.headers, c_map),
                    BILLING: mapping_problems(BILLING, bt.headers, b_map)}
        draft.changes_map, draft.billing_map = c_map, b_map
        if not any(problems.values()):
            draft.mapping_confirmed = True
            draft.save()
            if form.cleaned_data.get("save_mapping"):
                for file_type, headers, mapping in ((CHANGES, ct.headers, c_map), (BILLING, bt.headers, b_map)):
                    ColumnMapping.objects.update_or_create(
                        client=client, file_type=file_type,
                        defaults={"headers": headers, "mapping": mapping, "updated_by": request.user})
            return redirect("desk:import_preview", draft.pk)
        draft.save()
    groups = []
    for (file_type, names), table, drift in zip(form.groups, (ct, bt), (c_drift, b_drift)):
        groups.append({"file_type": file_type, "label": FILE_LABELS[file_type],
                       "file_label": draft.changes_label if file_type == CHANGES else draft.billing_label,
                       "fields": [form[n] for n in names], "headers": table.headers, "sample": table.rows[:3],
                       "drift": drift, "problems": problems.get(file_type, []), "row_count": len(table.rows)})
    return render(request, "desk/import_map.html", {"draft": draft, "form": form, "groups": groups,
                                                    **_ctx(draft)})


def _ctx(draft):
    contract = draft.contract
    return {"contract": contract, "project": contract.project, "client": contract.project.client}


def _validate(draft):
    ct, bt = Table.from_json(draft.changes_table), Table.from_json(draft.billing_table)
    return validate_tables(ct, bt, draft.changes_map, draft.billing_map, contract_id=draft.contract.contract_id,
                           cutoff=draft.cutoff, today=today())


@perms.member_required
@require_http_methods(["GET", "POST"])
def import_preview(request, pk):
    draft, bounce = _draft_or_expired(request, pk)
    if bounce:
        return bounce
    if not draft.mapping_confirmed:
        return redirect("desk:import_map", draft.pk)
    contract = draft.contract
    parsed = _validate(draft)
    confirmed = contract.snapshots.filter(status=Snapshot.CONFIRMED)
    existing = confirmed.filter(cutoff=draft.cutoff).first()
    later = confirmed.filter(cutoff__gt=draft.cutoff).order_by("-cutoff").first()
    form = CommitForm(request.POST or None)
    result = prior = None
    if parsed.ok:
        prior, result = calculate(contract, draft.cutoff, parsed.changes, parsed.lines)
    if request.method == "POST":
        if not parsed.ok:
            messages.error(request, "Fix the errors below before confirming.")
        elif form.is_valid():
            if not parsed.lines and not form.cleaned_data["zero_billing"]:
                form.add_error("zero_billing", "Confirm that the billing export really has zero lines.")
            else:
                try:
                    outcome = commit_snapshot(
                        contract=contract, cutoff=draft.cutoff, changes=parsed.changes, lines=parsed.lines,
                        changes_label=draft.changes_label, billing_label=draft.billing_label, user=request.user,
                        zero_billing_confirmed=form.cleaned_data["zero_billing"],
                        supersede_reason=form.cleaned_data["supersede_reason"] if existing else "")
                except ImportBlocked as exc:
                    form.add_error(None, str(exc))
                else:
                    draft.delete()
                    snap = outcome.snapshot
                    if outcome.replay:
                        messages.info(request, f"These files are identical to confirmed version {snap.version} for "
                                               f"{snap.cutoff}. Nothing changed.")
                    elif outcome.superseded:
                        messages.success(request, f"Cutoff {snap.cutoff} replaced: version {snap.version} is now "
                                                  f"current. Version {outcome.superseded.version} is kept for audit.")
                    else:
                        messages.success(request, f"Import confirmed for {snap.cutoff}.")
                    return redirect(reverse("desk:contract", args=[contract.pk]) + f"?cutoff={snap.cutoff}")
    errors_by_row = {}
    for e in parsed.errors:
        errors_by_row.setdefault((e.file_type, e.row), []).append(e)
    ct, bt = Table.from_json(draft.changes_table), Table.from_json(draft.billing_table)
    return render(request, "desk/import_preview.html", {
        "draft": draft, "parsed": parsed, "form": form, "result": result, "prior": prior,
        "existing": existing, "later": later, "errors_by_row": errors_by_row,
        "error_count": len(parsed.errors), "changes_preview": parsed.changes[:200], "lines_preview": parsed.lines[:200],
        "changes_total_rows": len(ct.rows), "billing_total_rows": len(bt.rows),
        "kinds": engine.KIND_LABELS, **_ctx(draft),
    })


@perms.member_required
@require_POST
def import_cancel(request, pk):
    draft = perms.get_draft(request.member, pk)
    contract_pk = draft.contract_id
    draft.delete()
    messages.info(request, "Import cancelled. Uploaded data was discarded and the last confirmed import is unchanged.")
    return redirect("desk:contract", contract_pk)
