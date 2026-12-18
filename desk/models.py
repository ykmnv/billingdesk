"""Workspace data model.

Scoping: Firm → Client → Project → Contract → Snapshot → records/findings.
Every query in views goes through ``desk.permissions`` which scopes by the
signed-in member's firm and client grants.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from recon import engine, history, review

MONEY = dict(max_digits=14, decimal_places=2)


class Firm(models.Model):
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Membership(models.Model):
    OWNER, REVIEWER, VIEWER = "owner", "reviewer", "viewer"
    ROLE_CHOICES = [(OWNER, "Owner"), (REVIEWER, "Reviewer"), (VIEWER, "Read-only")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="membership")
    firm = models.ForeignKey(Firm, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    display_name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(role__in=["owner", "reviewer", "viewer"]), name="membership_role_valid")]
        ordering = ["display_name"]

    def __str__(self):
        return self.display_name

    @property
    def is_owner(self):
        return self.role == self.OWNER

    @property
    def can_edit(self):
        return self.role in (self.OWNER, self.REVIEWER)


class Client(models.Model):
    firm = models.ForeignKey(Firm, on_delete=models.CASCADE, related_name="clients")
    name = models.CharField(max_length=120)
    lead_reviewer = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.SET_NULL, related_name="led_clients")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["firm", "name"], name="client_unique_name_per_firm")]

    def __str__(self):
        return self.name


class ClientAccess(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="access")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="client_access")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "membership"], name="client_access_unique")]


class Project(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="projects")
    name = models.CharField(max_length=120)
    pm_name = models.CharField("Project manager", max_length=120)
    pm_email = models.EmailField("Project manager email", blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["client", "name"], name="project_unique_name_per_client")]

    def __str__(self):
        return self.name


class Contract(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="contracts")
    contract_id = models.CharField("Contract ID", max_length=64, help_text="Exactly as it appears in the exports.")
    next_cutoff = models.DateField("Next billing cutoff", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["contract_id"]
        constraints = [models.UniqueConstraint(fields=["project", "contract_id"], name="contract_unique_per_project")]

    def __str__(self):
        return self.contract_id

    @property
    def client(self):
        return self.project.client

    def scope_key(self) -> str:
        return f"{self.project.client.firm_id}/{self.project.client_id}/{self.project_id}/{self.contract_id}"

    def confirmed_snapshots(self):
        return self.snapshots.filter(status=Snapshot.CONFIRMED).order_by("-cutoff")

    def latest_snapshot(self):
        return self.confirmed_snapshots().first()


class ColumnMapping(models.Model):
    """Reusable mapping per client and file type."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="mappings")
    file_type = models.CharField(max_length=10, choices=[("changes", "Changes"), ("billing", "Billing")])
    headers = models.JSONField(default=list)
    mapping = models.JSONField(default=dict)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "file_type"], name="mapping_unique_per_client_type")]


class Snapshot(models.Model):
    """One confirmed (immutable) import of both exports for a contract and cutoff."""

    CONFIRMED, SUPERSEDED = "confirmed", "superseded"

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="snapshots")
    cutoff = models.DateField()
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=12, choices=[(CONFIRMED, "Confirmed"), (SUPERSEDED, "Superseded")])
    content_hash = models.CharField(max_length=64)
    changes_label = models.CharField(max_length=160)
    billing_label = models.CharField(max_length=160)
    changes_rows = models.PositiveIntegerField(default=0)
    billing_rows = models.PositiveIntegerField(default=0)
    zero_billing_confirmed = models.BooleanField(default=False)
    compared_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    supersedes = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="superseded_by")
    supersede_reason = models.TextField(blank=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(default=timezone.now)
    positive_balance = models.DecimalField(**MONEY, default=0)
    above_approval = models.DecimalField(**MONEY, default=0)
    unmatched_billing = models.DecimalField(**MONEY, default=0)
    manual_count = models.PositiveIntegerField(default=0)
    history_count = models.PositiveIntegerField(default=0)
    not_evaluated = models.JSONField(default=list)
    exclusions = models.JSONField(default=list)

    class Meta:
        ordering = ["-cutoff", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["contract", "cutoff", "version"], name="snapshot_unique_version"),
            models.UniqueConstraint(fields=["contract", "cutoff"], condition=Q(status="confirmed"),
                                    name="snapshot_one_confirmed_per_cutoff"),
            models.CheckConstraint(condition=Q(status__in=["confirmed", "superseded"]), name="snapshot_status_valid"),
            models.CheckConstraint(condition=Q(positive_balance__gte=0) & Q(above_approval__gte=0) & Q(unmatched_billing__gte=0),
                                   name="snapshot_totals_nonnegative"),
        ]

    def __str__(self):
        return f"{self.contract} {self.cutoff} v{self.version}"


class ChangeRow(models.Model):
    snapshot = models.ForeignKey(Snapshot, on_delete=models.CASCADE, related_name="changes")
    change_id = models.CharField(max_length=64)
    status = models.CharField(max_length=10)
    amount = models.DecimalField(**MONEY)
    approved_on = models.DateField(null=True, blank=True)
    description = models.CharField(max_length=500, blank=True)
    source_row = models.PositiveIntegerField()

    class Meta:
        ordering = ["source_row"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "change_id"], name="change_unique_per_snapshot"),
            models.CheckConstraint(condition=Q(status__in=["approved", "pending", "rejected", "void"]), name="change_status_valid"),
            models.CheckConstraint(condition=~Q(status="approved") | Q(approved_on__isnull=False), name="approved_change_has_date"),
        ]

    def to_record(self):
        from recon.records import ChangeRecord
        return ChangeRecord(self.change_id, self.status, self.amount, self.approved_on, self.description, self.source_row)


class BillingRow(models.Model):
    snapshot = models.ForeignKey(Snapshot, on_delete=models.CASCADE, related_name="lines")
    application_id = models.CharField(max_length=64)
    line_id = models.CharField(max_length=64)
    change_id = models.CharField(max_length=64)
    period_end = models.DateField()
    status = models.CharField(max_length=10)
    period_gross = models.DecimalField(**MONEY)
    source_row = models.PositiveIntegerField()

    class Meta:
        ordering = ["source_row"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "application_id", "line_id"], name="billing_line_unique"),
            models.CheckConstraint(condition=Q(status__in=["issued", "draft", "void"]), name="billing_status_valid"),
        ]

    def to_record(self):
        from recon.records import BillingRecord
        return BillingRecord(self.application_id, self.line_id, self.change_id, self.period_end, self.status,
                             self.period_gross, self.source_row)


class ReviewThread(models.Model):
    """Human follow-up for one stable reference on one contract, across cutoffs."""

    STATE_CHOICES = [(review.OPEN, "Open"), (review.REVIEWED, "Reviewed"), (review.DEFERRED, "Deferred")]

    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="threads")
    key = models.CharField(max_length=200)
    reference = models.CharField(max_length=64)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, default=review.OPEN)
    reopened = models.BooleanField(default=False)
    assignee = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_threads")
    due_on = models.DateField(null=True, blank=True)
    deferred_until = models.DateField(null=True, blank=True)
    reviewed_reason = models.CharField(max_length=20, blank=True)
    reviewed_kind = models.CharField(max_length=12, blank=True)
    reviewed_amount = models.DecimalField(**MONEY, null=True, blank=True)
    first_seen_cutoff = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["contract", "key"], name="thread_unique_key"),
            models.CheckConstraint(condition=Q(state__in=["open", "reviewed", "deferred"]), name="thread_state_valid"),
            models.CheckConstraint(condition=~Q(state="deferred") | Q(deferred_until__isnull=False), name="deferred_has_date"),
        ]

    def as_state(self) -> review.ThreadState:
        return review.ThreadState(self.state, self.reviewed_kind or None, self.reviewed_amount, self.deferred_until, self.reopened)

    def needs_action(self, today) -> bool:
        return review.needs_action(self.as_state(), today)

    def state_label(self, today) -> str:
        return review.effective_label(self.as_state(), today)


class Finding(models.Model):
    """A calculated result. Immutable once its snapshot is confirmed."""

    KIND_CHOICES = [(k, v) for k, v in engine.KIND_LABELS.items()]
    COMPARISON_CHOICES = list(history.COMPARISON_LABELS.items())

    snapshot = models.ForeignKey(Snapshot, on_delete=models.CASCADE, related_name="findings")
    thread = models.ForeignKey(ReviewThread, on_delete=models.PROTECT, related_name="findings")
    key = models.CharField(max_length=200)
    reference = models.CharField(max_length=64)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    comparison = models.CharField(max_length=10, choices=COMPARISON_CHOICES)
    approved_amount = models.DecimalField(**MONEY, null=True, blank=True)
    issued_total = models.DecimalField(**MONEY)
    draft_total = models.DecimalField(**MONEY)
    remainder = models.DecimalField(**MONEY, null=True, blank=True)
    amount_under_review = models.DecimalField(**MONEY, null=True, blank=True)
    excluded = models.BooleanField(default=False)
    reason_detail = models.TextField()
    change_summary = models.TextField(blank=True)
    question = models.TextField(blank=True)
    description = models.CharField(max_length=500, blank=True)
    arithmetic = models.JSONField(default=list)
    evidence = models.JSONField(default=list)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "key"], name="finding_unique_per_snapshot"),
            models.CheckConstraint(condition=Q(excluded=True) | Q(amount_under_review__isnull=False), name="included_finding_has_amount"),
        ]

    @property
    def label(self):
        return engine.KIND_LABELS[self.kind]

    @property
    def comparison_label(self):
        return history.COMPARISON_LABELS[self.comparison]

    @property
    def is_open_kind(self):
        return self.kind != engine.BALANCED

    def to_engine(self) -> engine.Finding:
        import datetime as dt
        from decimal import Decimal
        ev = [engine.Evidence(e["file_type"], e["row"], e["reference"], e["status"], Decimal(e["amount"]),
                              dt.date.fromisoformat(e["date"]) if e["date"] else None, e["application_id"],
                              e["line_id"], e["counted"], e["note"]) for e in self.evidence]
        return engine.Finding(self.key, self.reference, self.kind, self.approved_amount, self.issued_total,
                              self.draft_total, self.remainder, self.amount_under_review, self.excluded,
                              self.reason_detail, list(self.arithmetic), self.question, ev, self.description,
                              self.comparison, self.change_summary)


class ReviewActivity(models.Model):
    COMMENT, ASSIGN, DUE, DEFER, REVIEW, REOPEN, SYSTEM = "comment", "assign", "due", "defer", "review", "reopen", "system"
    KIND_CHOICES = [(k, k.title()) for k in (COMMENT, ASSIGN, DUE, DEFER, REVIEW, REOPEN, SYSTEM)]

    thread = models.ForeignKey(ReviewThread, on_delete=models.CASCADE, related_name="activity")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=120, blank=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    text = models.TextField()
    cutoff = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]


class ImportDraft(models.Model):
    """Temporary parsed preview. Deleted on commit, cancel or expiry."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="drafts")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    cutoff = models.DateField()
    changes_label = models.CharField(max_length=160)
    billing_label = models.CharField(max_length=160)
    changes_table = models.JSONField()
    billing_table = models.JSONField()
    changes_map = models.JSONField(default=dict)
    billing_map = models.JSONField(default=dict)
    mapping_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    @property
    def expired(self):
        return timezone.now() >= self.expires_at


class Invitation(models.Model):
    firm = models.ForeignKey(Firm, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    role = models.CharField(max_length=10, choices=Membership.ROLE_CHOICES)
    clients = models.ManyToManyField(Client, blank=True, related_name="+")
    token_hash = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def new_token(cls) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        return token, cls.hash_token(token)

    @property
    def usable(self):
        return self.used_at is None and self.revoked_at is None and timezone.now() < self.expires_at

    @property
    def status_label(self):
        if self.used_at:
            return "Accepted"
        if self.revoked_at:
            return "Revoked"
        if timezone.now() >= self.expires_at:
            return "Expired"
        return "Pending"
