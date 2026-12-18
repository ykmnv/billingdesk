from __future__ import annotations

import datetime as dt

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from recon import review
from recon.tables import BILLING, CHANGES, FIELDS, OPTIONAL, MAX_BYTES

from .models import Client, Contract, Membership, Project

User = get_user_model()


class ImportStartForm(forms.Form):
    cutoff = forms.DateField(label="Billing cutoff", widget=forms.DateInput(attrs={"type": "date"}),
                             help_text="Both exports must include complete history through this date.")
    changes_file = forms.FileField(label="Approved changes export (CSV)")
    billing_file = forms.FileField(label="Billing lines export (CSV)")

    def __init__(self, *args, today: dt.date, **kwargs):
        self.today = today
        super().__init__(*args, **kwargs)

    def clean_cutoff(self):
        cutoff = self.cleaned_data["cutoff"]
        if cutoff > self.today:
            raise ValidationError("The cutoff cannot be in the future.")
        return cutoff

    def _clean_file(self, name):
        f = self.cleaned_data[name]
        if f.size > MAX_BYTES:
            raise ValidationError(f"File is larger than {MAX_BYTES // (1024 * 1024)} MB.")
        if not f.name.lower().endswith((".csv", ".txt")):
            raise ValidationError("Upload a .csv file.")
        return f

    def clean_changes_file(self):
        return self._clean_file("changes_file")

    def clean_billing_file(self):
        return self._clean_file("billing_file")


class MappingForm(forms.Form):
    save_mapping = forms.BooleanField(required=False, initial=True,
                                      label="Save this mapping for the next import from this client")

    def __init__(self, *args, changes_headers, billing_headers, initial_changes, initial_billing, **kwargs):
        super().__init__(*args, **kwargs)
        self.groups = []
        for file_type, headers, initial in ((CHANGES, changes_headers, initial_changes),
                                            (BILLING, billing_headers, initial_billing)):
            names = []
            for target in FIELDS[file_type]:
                name = f"{file_type}__{target}"
                required = target not in OPTIONAL[file_type]
                choices = [("", "— not in this file —" if not required else "— choose a column —")] + [(h, h) for h in headers]
                self.fields[name] = forms.ChoiceField(label=target, choices=choices, required=False,
                                                      initial=initial.get(target, ""))
                self.fields[name].required_target = required
                names.append(name)
            self.groups.append((file_type, names))

    def mapping(self, file_type):
        return {name.split("__", 1)[1]: self.cleaned_data.get(name, "") for name in self.fields
                if name.startswith(file_type + "__") and self.cleaned_data.get(name)}


class CommitForm(forms.Form):
    same_contract = forms.BooleanField(required=True)
    complete_history = forms.BooleanField(required=True)
    zero_billing = forms.BooleanField(required=False)
    supersede_reason = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 2}))


class AssignForm(forms.Form):
    assignee = forms.ModelChoiceField(queryset=Membership.objects.none(), required=False, empty_label="Unassigned")

    def __init__(self, *args, members, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = members


class DueForm(forms.Form):
    due_on = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))


class CommentForm(forms.Form):
    text = forms.CharField(max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))


class DeferForm(forms.Form):
    until = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    text = forms.CharField(required=False, max_length=500)

    def __init__(self, *args, today, **kwargs):
        self.today = today
        super().__init__(*args, **kwargs)

    def clean_until(self):
        until = self.cleaned_data["until"]
        if until <= self.today:
            raise ValidationError("Choose a date after today.")
        return until


class ReviewForm(forms.Form):
    reason = forms.ChoiceField(choices=list(review.REVIEW_REASONS.items()))
    text = forms.CharField(required=False, max_length=500)

    def clean(self):
        data = super().clean()
        if data.get("reason") == "other" and not data.get("text"):
            raise ValidationError("Add a short explanation when the reason is “Other”.")
        return data


class ReopenForm(forms.Form):
    text = forms.CharField(required=False, max_length=500)


ACTION_FORMS = {"assign": AssignForm, "due": DueForm, "comment": CommentForm, "defer": DeferForm,
                "review": ReviewForm, "reopen": ReopenForm}


class ClientForm(forms.ModelForm):
    class Meta:
        model = Client
        fields = ["name", "lead_reviewer"]
        labels = {"name": "Client name", "lead_reviewer": "Assigned reviewer"}

    def __init__(self, *args, firm, **kwargs):
        self.firm = firm
        super().__init__(*args, **kwargs)
        self.fields["lead_reviewer"].queryset = Membership.objects.filter(firm=firm, is_active=True,
                                                                          role__in=["owner", "reviewer"])
        self.fields["lead_reviewer"].required = False

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        qs = Client.objects.filter(firm=self.firm, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("A client with this name already exists.")
        return name


class ProjectContractForm(forms.Form):
    project_name = forms.CharField(max_length=120, label="Project")
    pm_name = forms.CharField(max_length=120, label="Project manager")
    pm_email = forms.EmailField(required=False, label="Project manager email")
    contract_id = forms.CharField(max_length=64, label="Contract ID",
                                  help_text="Exactly as it appears in the exports, including leading zeros.")
    next_cutoff = forms.DateField(required=False, label="Next billing cutoff",
                                  widget=forms.DateInput(attrs={"type": "date"}))

    def clean_contract_id(self):
        value = self.cleaned_data["contract_id"].strip()
        if not value:
            raise ValidationError("Contract ID is required.")
        return value


class ContractForm(forms.ModelForm):
    class Meta:
        model = Contract
        fields = ["next_cutoff"]
        widgets = {"next_cutoff": forms.DateInput(attrs={"type": "date"})}


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["name", "pm_name", "pm_email"]


class AccessForm(forms.Form):
    members = forms.ModelMultipleChoiceField(queryset=Membership.objects.none(), required=False,
                                             widget=forms.CheckboxSelectMultiple, label="Reviewers and read-only members with access")

    def __init__(self, *args, firm, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["members"].queryset = Membership.objects.filter(firm=firm, is_active=True).exclude(role="owner")


class InviteForm(forms.Form):
    email = forms.EmailField()
    role = forms.ChoiceField(choices=Membership.ROLE_CHOICES)
    clients = forms.ModelMultipleChoiceField(queryset=Client.objects.none(), required=False,
                                             widget=forms.CheckboxSelectMultiple,
                                             help_text="Owners can see every client. Reviewers and read-only members see only these.")

    def __init__(self, *args, firm, **kwargs):
        super().__init__(*args, **kwargs)
        self.firm = firm
        self.fields["clients"].queryset = Client.objects.filter(firm=firm)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, membership__isnull=False).exists():
            raise ValidationError("This person already has a BillingDesk account.")
        return email


class MemberRoleForm(forms.Form):
    role = forms.ChoiceField(choices=Membership.ROLE_CHOICES)


class AcceptInviteForm(forms.Form):
    display_name = forms.CharField(max_length=120, label="Your name")
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, *args, email, **kwargs):
        self.email = email
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            raise ValidationError("The passwords do not match.")
        if p1:
            validate_password(p1, User(username=self.email, email=self.email, first_name=data.get("display_name", "")))
        return data


class DeleteClientForm(forms.Form):
    confirm_name = forms.CharField(label="Type the client name to confirm")

    def __init__(self, *args, client, **kwargs):
        self.client = client
        super().__init__(*args, **kwargs)

    def clean_confirm_name(self):
        if self.cleaned_data["confirm_name"].strip() != self.client.name:
            raise ValidationError("The name does not match.")
        return self.cleaned_data["confirm_name"]


class EmailDraftForm(forms.Form):
    findings = forms.MultipleChoiceField(required=False)
