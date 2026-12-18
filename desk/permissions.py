"""Server-side authorization. Every workspace query is scoped through here.

* Owners see and manage every client in their firm.
* Reviewers and read-only members see only clients they were granted.
* Only owners and reviewers can change anything; viewers get a 403 page.
* Objects outside the member's scope always produce a 404 so that forged
  identifiers reveal nothing about other firms or clients.
"""
from __future__ import annotations

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import render

from .models import Client, Contract, Finding, ImportDraft, Membership, ReviewThread, Snapshot


class NoMembership(Exception):
    pass


def member_required(view):
    """Login + active membership. Attaches ``request.member``."""

    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        member = getattr(request.user, "membership", None)
        if member is None or not member.is_active:
            return render(request, "desk/no_access.html", status=403)
        request.member = member
        try:
            return view(request, *args, **kwargs)
        except PermissionDenied as exc:
            return render(request, "desk/permission_denied.html", {"reason": str(exc) or None}, status=403)

    return wrapper


def owner_required(view):
    @member_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.member.is_owner:
            raise PermissionDenied("Only firm owners can manage clients and team members.")
        return view(request, *args, **kwargs)

    return wrapper


def clients_for(member: Membership):
    qs = Client.objects.filter(firm_id=member.firm_id)
    if not member.is_owner:
        qs = qs.filter(access__membership=member)
    return qs.distinct()


def contracts_for(member: Membership):
    return (Contract.objects.filter(project__client__in=clients_for(member))
            .select_related("project", "project__client", "project__client__lead_reviewer"))


def get_contract(member: Membership, pk, *, edit: bool = False) -> Contract:
    try:
        contract = contracts_for(member).get(pk=pk)
    except (Contract.DoesNotExist, ValueError, TypeError):
        raise Http404("Contract not found.")
    if edit and not member.can_edit:
        raise PermissionDenied("Your role is read-only for this client.")
    return contract


def get_finding(member: Membership, pk, *, edit: bool = False) -> Finding:
    try:
        finding = (Finding.objects.select_related("snapshot", "snapshot__contract", "thread", "thread__assignee",
                                                  "snapshot__contract__project", "snapshot__contract__project__client")
                   .get(pk=pk, snapshot__contract__in=contracts_for(member)))
    except (Finding.DoesNotExist, ValueError, TypeError):
        raise Http404("Finding not found.")
    if edit and not member.can_edit:
        raise PermissionDenied("Your role is read-only for this client.")
    return finding


def get_draft(member: Membership, pk) -> ImportDraft:
    if not member.can_edit:
        raise PermissionDenied("Read-only members cannot import files.")
    try:
        return ImportDraft.objects.select_related("contract", "contract__project", "contract__project__client").get(
            pk=pk, created_by=member.user, contract__in=contracts_for(member))
    except (ImportDraft.DoesNotExist, ValueError, TypeError):
        raise Http404("Import not found or expired.")


def get_client(member: Membership, pk) -> Client:
    try:
        return clients_for(member).get(pk=pk)
    except (Client.DoesNotExist, ValueError, TypeError):
        raise Http404("Client not found.")


def assignable_members(client: Client):
    """Members who may be assigned follow-up on this client (scoped FK choices)."""
    firm_members = Membership.objects.filter(firm_id=client.firm_id, is_active=True, role__in=["owner", "reviewer"])
    return (firm_members.filter(role="owner") | firm_members.filter(client_access__client=client)).distinct().order_by("display_name")


def snapshot_for(contract: Contract, cutoff_param: str | None) -> Snapshot | None:
    qs = contract.confirmed_snapshots()
    if cutoff_param:
        import datetime as dt
        try:
            cutoff = dt.date.fromisoformat(cutoff_param)
        except ValueError:
            raise Http404("Unknown cutoff.")
        snap = qs.filter(cutoff=cutoff).first()
        if snap is None:
            raise Http404("No confirmed import for that cutoff.")
        return snap
    return qs.first()
