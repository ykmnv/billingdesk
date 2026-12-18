from __future__ import annotations

import datetime as dt
import hashlib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from . import permissions as perms
from .forms import (AcceptInviteForm, AccessForm, ClientForm, ContractForm, DeleteClientForm, InviteForm,
                    MemberRoleForm, ProjectContractForm, ProjectForm)
from .models import Client, ClientAccess, Contract, Invitation, Membership, Project, Snapshot

User = get_user_model()


# --- clients -------------------------------------------------------------------

@perms.member_required
def clients(request):
    member = request.member
    items = perms.clients_for(member).prefetch_related("projects__contracts", "access__membership").select_related("lead_reviewer")
    return render(request, "desk/clients.html", {"clients": items, "is_owner": member.is_owner})


@perms.owner_required
@require_http_methods(["GET", "POST"])
def client_new(request):
    firm = request.member.firm
    form = ClientForm(request.POST or None, firm=firm)
    pc = ProjectContractForm(request.POST or None, prefix="pc")
    if request.method == "POST" and form.is_valid() and pc.is_valid():
        with transaction.atomic():
            client = form.save(commit=False)
            client.firm = firm
            client.save()
            project = Project.objects.create(client=client, name=pc.cleaned_data["project_name"].strip(),
                                             pm_name=pc.cleaned_data["pm_name"].strip(),
                                             pm_email=pc.cleaned_data["pm_email"])
            Contract.objects.create(project=project, contract_id=pc.cleaned_data["contract_id"],
                                    next_cutoff=pc.cleaned_data["next_cutoff"])
            if client.lead_reviewer and client.lead_reviewer.role != Membership.OWNER:
                ClientAccess.objects.get_or_create(client=client, membership=client.lead_reviewer)
        messages.success(request, f"Client {client.name} created.")
        return redirect("desk:client_edit", client.pk)
    return render(request, "desk/client_form.html", {"form": form, "pc": pc, "new": True})


@perms.owner_required
@require_http_methods(["GET", "POST"])
def client_edit(request, pk):
    member = request.member
    client = perms.get_client(member, pk)
    form = ClientForm(request.POST or None if request.POST.get("section") == "client" else None, instance=client, firm=member.firm)
    access = AccessForm(request.POST if request.POST.get("section") == "access" else None, firm=member.firm,
                        initial={"members": [a.membership_id for a in client.access.all()]})
    pc = ProjectContractForm(request.POST if request.POST.get("section") == "contract" else None, prefix="pc")
    if request.method == "POST":
        section = request.POST.get("section")
        if section == "client" and form.is_valid():
            form.save()
            if client.lead_reviewer and client.lead_reviewer.role != Membership.OWNER:
                ClientAccess.objects.get_or_create(client=client, membership=client.lead_reviewer)
            messages.success(request, "Client saved.")
            return redirect("desk:client_edit", client.pk)
        if section == "access" and access.is_valid():
            chosen = set(access.cleaned_data["members"])
            with transaction.atomic():
                ClientAccess.objects.filter(client=client).exclude(membership__in=chosen).delete()
                for m in chosen:
                    ClientAccess.objects.get_or_create(client=client, membership=m)
            messages.success(request, "Access updated.")
            return redirect("desk:client_edit", client.pk)
        if section == "contract" and pc.is_valid():
            project, _ = Project.objects.get_or_create(
                client=client, name=pc.cleaned_data["project_name"].strip(),
                defaults={"pm_name": pc.cleaned_data["pm_name"].strip(), "pm_email": pc.cleaned_data["pm_email"]})
            if Contract.objects.filter(project=project, contract_id=pc.cleaned_data["contract_id"]).exists():
                pc.add_error("contract_id", "This contract already exists on that project.")
            else:
                Contract.objects.create(project=project, contract_id=pc.cleaned_data["contract_id"],
                                        next_cutoff=pc.cleaned_data["next_cutoff"])
                messages.success(request, "Contract added.")
                return redirect("desk:client_edit", client.pk)
    projects = client.projects.prefetch_related("contracts")
    return render(request, "desk/client_edit.html", {"client": client, "form": form, "access": access, "pc": pc,
                                                     "projects": projects})


@perms.owner_required
@require_http_methods(["GET", "POST"])
def project_edit(request, pk):
    try:
        project = Project.objects.select_related("client").get(pk=pk, client__in=perms.clients_for(request.member))
    except (Project.DoesNotExist, ValueError):
        raise Http404()
    form = ProjectForm(request.POST or None, instance=project)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Project saved.")
        return redirect("desk:client_edit", project.client_id)
    return render(request, "desk/simple_form.html", {"form": form, "title": f"Edit project {project.name}",
                                                     "back": reverse("desk:client_edit", args=[project.client_id])})


@perms.member_required
@require_http_methods(["GET", "POST"])
def contract_settings(request, pk):
    contract = perms.get_contract(request.member, pk, edit=True)
    form = ContractForm(request.POST or None, instance=contract)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Next billing cutoff saved.")
        return redirect("desk:contract", contract.pk)
    return render(request, "desk/simple_form.html", {"form": form, "title": f"Contract {contract.contract_id} settings",
                                                     "back": reverse("desk:contract", args=[contract.pk])})


@perms.owner_required
@require_http_methods(["GET", "POST"])
def client_delete(request, pk):
    client = perms.get_client(request.member, pk)
    form = DeleteClientForm(request.POST or None, client=client)
    counts = {"snapshots": Snapshot.objects.filter(contract__project__client=client).count()}
    if request.method == "POST" and form.is_valid():
        name = client.name
        with transaction.atomic():
            from .models import Finding, ReviewThread
            Finding.objects.filter(snapshot__contract__project__client=client).delete()
            Snapshot.objects.filter(contract__project__client=client).update(supersedes=None, compared_to=None)
            Snapshot.objects.filter(contract__project__client=client).delete()
            client.delete()
        messages.success(request, f"{name} and all of its imported records, findings and notes were deleted.")
        return redirect("desk:clients")
    return render(request, "desk/client_delete.html", {"client": client, "form": form, "counts": counts})


# --- team ------------------------------------------------------------------------

@perms.owner_required
@require_http_methods(["GET", "POST"])
def team(request):
    firm = request.member.firm
    form = InviteForm(request.POST or None, firm=firm)
    invite_link = None
    if request.method == "POST" and form.is_valid():
        token, digest = Invitation.new_token()
        inv = Invitation.objects.create(
            firm=firm, email=form.cleaned_data["email"], role=form.cleaned_data["role"], token_hash=digest,
            created_by=request.user, expires_at=timezone.now() + dt.timedelta(days=settings.INVITATION_DAYS))
        inv.clients.set(form.cleaned_data["clients"])
        invite_link = request.build_absolute_uri(reverse("invite_accept", args=[token]))
        send_mail(f"You're invited to {firm.name} on BillingDesk",
                  f"{request.member.display_name} invited you to review billing for {firm.name}.\n\n"
                  f"Accept within {settings.INVITATION_DAYS} days (the link works once):\n{invite_link}\n",
                  None, [inv.email])
        messages.success(request, f"Invitation created for {inv.email}. The link was emailed and is shown once below.")
        form = InviteForm(firm=firm)
    members = Membership.objects.filter(firm=firm).select_related("user").prefetch_related("client_access__client")
    invites = Invitation.objects.filter(firm=firm).prefetch_related("clients")[:50]
    return render(request, "desk/team.html", {"form": form, "members": members, "invites": invites,
                                              "invite_link": invite_link, "roles": Membership.ROLE_CHOICES})


@perms.owner_required
@require_POST
def invite_revoke(request, pk):
    inv = get_object_or_404(Invitation, pk=pk, firm=request.member.firm)
    if inv.usable:
        inv.revoked_at = timezone.now()
        inv.save(update_fields=["revoked_at"])
        messages.success(request, f"Invitation for {inv.email} revoked.")
    return redirect("desk:team")


@perms.owner_required
@require_POST
def member_update(request, pk):
    target = get_object_or_404(Membership, pk=pk, firm=request.member.firm)
    action = request.POST.get("action")
    owners = Membership.objects.filter(firm=target.firm, role=Membership.OWNER, is_active=True)
    if target.role == Membership.OWNER and owners.count() == 1 and (action == "deactivate" or request.POST.get("role") != "owner"):
        messages.error(request, "A firm needs at least one active owner.")
        return redirect("desk:team")
    if action == "deactivate":
        target.is_active = False
        target.save(update_fields=["is_active"])
        target.user.is_active = False
        target.user.save(update_fields=["is_active"])
        messages.success(request, f"{target.display_name} can no longer sign in.")
    elif action == "activate":
        target.is_active = True
        target.save(update_fields=["is_active"])
        target.user.is_active = True
        target.user.save(update_fields=["is_active"])
        messages.success(request, f"{target.display_name} can sign in again.")
    else:
        form = MemberRoleForm(request.POST)
        if form.is_valid():
            target.role = form.cleaned_data["role"]
            target.save(update_fields=["role"])
            messages.success(request, f"{target.display_name} is now {target.get_role_display().lower()}.")
    return redirect("desk:team")


# --- invitations & auth -----------------------------------------------------------

@require_http_methods(["GET", "POST"])
def invite_accept(request, token):
    inv = Invitation.objects.filter(token_hash=Invitation.hash_token(token)).select_related("firm").first()
    if inv is None or not inv.usable:
        return render(request, "registration/invite_invalid.html",
                      {"status": inv.status_label if inv else None}, status=410 if inv else 404)
    if request.user.is_authenticated:
        return render(request, "registration/invite_invalid.html", {"signed_in": True}, status=409)
    form = AcceptInviteForm(request.POST or None, email=inv.email)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            locked = Invitation.objects.select_for_update().get(pk=inv.pk)
            if not locked.usable:
                return render(request, "registration/invite_invalid.html", {"status": locked.status_label}, status=410)
            if User.objects.filter(username__iexact=inv.email).exists():
                form.add_error(None, "An account with this email already exists. Sign in or reset your password.")
            else:
                user = User.objects.create_user(username=inv.email, email=inv.email,
                                                password=form.cleaned_data["password1"])
                member = Membership.objects.create(user=user, firm=inv.firm, role=inv.role,
                                                   display_name=form.cleaned_data["display_name"].strip())
                for client in inv.clients.filter(firm=inv.firm):
                    ClientAccess.objects.create(client=client, membership=member)
                locked.used_at = timezone.now()
                locked.save(update_fields=["used_at"])
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                messages.success(request, f"Welcome to {inv.firm.name}.")
                return redirect("desk:portfolio")
    return render(request, "registration/invite_accept.html", {"form": form, "invitation": inv})


def _client_ip(request) -> str:
    return request.META.get("REMOTE_ADDR", "")


def throttle_key(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]
    return f"throttle:{prefix}:{digest}"


class ThrottledLoginView(LoginView):
    """Locks a username+IP pair (and an IP overall) after repeated failures."""

    redirect_authenticated_user = True

    def _keys(self):
        username = (self.request.POST.get("username") or "").strip().lower()
        ip = _client_ip(self.request)
        return throttle_key("login", username, ip), throttle_key("login-ip", ip)

    def post(self, request, *args, **kwargs):
        pair, ip = self._keys()
        limit = settings.LOGIN_FAILURE_LIMIT
        if cache.get(pair, 0) >= limit or cache.get(ip, 0) >= limit * 4:
            form = self.get_form()
            form.errors.clear()
            form.add_error(None, "Too many failed sign-in attempts. Wait 15 minutes or reset your password.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        for key in self._keys():
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, settings.LOGIN_FAILURE_WINDOW)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._keys()[0])
        return super().form_valid(form)
