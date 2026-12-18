"""Idempotent local demo workspace.

Creates a fictional firm with two clients, imports the October and November
fixture files through the real import service, and adds the reviewer's
October note on 007. Running it again changes nothing.

Local users get random passwords printed once (never shared credentials).
Refuses to run with DEBUG off unless --force is given.
"""
import datetime as dt
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from desk.models import Client, ClientAccess, Contract, Firm, Membership, Project, ReviewActivity, ReviewThread
from desk.services import commit_snapshot
from recon.pipeline import parse_bytes

FIX = Path(settings.BASE_DIR) / "fixtures" / "demo"
FIRM = "Ledgerline Bookkeeping (fictional)"
USERS = [
    ("owner@ledgerline.example", "Morgan Lee", "owner", []),
    ("avery@ledgerline.example", "Avery Cole", "reviewer", ["Linden Electric", "Cedar Grove Electric"]),
    ("sam@ledgerline.example", "Sam Patel", "viewer", ["Linden Electric"]),
]
CLIENTS = [
    ("Linden Electric", "West Annex", "Dana Whitfield", "dana.whitfield@linden-electric.example", "E-17",
     dt.date(2026, 12, 31), [dt.date(2026, 10, 31), dt.date(2026, 11, 30)], "linden-e17"),
    ("Cedar Grove Electric", "Riverside Clinic", "Marcus Ortega", "m.ortega@cedargrove-electric.example", "RC-2",
     dt.date(2026, 11, 30), [dt.date(2026, 10, 31)], "cedar-rc2"),
]
NOTE_007 = ("Called Dana: the remaining 007 work (Level 2 feeder) is planned for a later application. "
            "Check again at the November cutoff.")


class Command(BaseCommand):
    help = "Create or refresh the fictional local demo workspace (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Allow when DEBUG is off (never on production data).")
        parser.add_argument("--reset-passwords", action="store_true")

    def handle(self, *args, force=False, reset_passwords=False, **opts):
        if not settings.DEBUG and not force:
            raise CommandError("seed_demo is for local development. Use --force to run with DEBUG off.")
        User = get_user_model()
        with transaction.atomic():
            firm, _ = Firm.objects.get_or_create(name=FIRM)
            members = {}
            for email, name, role, _clients in USERS:
                user, created = User.objects.get_or_create(username=email, defaults={"email": email})
                if created or reset_passwords:
                    password = secrets.token_urlsafe(12)
                    user.set_password(password)
                    user.save()
                    self.stdout.write(f"  {role:8} {email}  password: {password}")
                m, _ = Membership.objects.get_or_create(user=user, defaults={"firm": firm, "role": role, "display_name": name})
                members[name] = m
            for name, project_name, pm, pm_email, contract_id, next_cutoff, months, prefix in CLIENTS:
                client, _ = Client.objects.get_or_create(firm=firm, name=name,
                                                         defaults={"lead_reviewer": members["Avery Cole"]})
                project, _ = Project.objects.get_or_create(client=client, name=project_name,
                                                           defaults={"pm_name": pm, "pm_email": pm_email})
                contract, _ = Contract.objects.get_or_create(project=project, contract_id=contract_id,
                                                             defaults={"next_cutoff": next_cutoff})
                for email, mname, role, granted in USERS:
                    if name in granted:
                        ClientAccess.objects.get_or_create(client=client, membership=members[mname])
                for cutoff in months:
                    tag = cutoff.isoformat()
                    cfile, bfile = f"{prefix}-changes-{tag}.csv", f"{prefix}-billing-{tag}.csv"
                    parsed = parse_bytes((FIX / cfile).read_bytes(), (FIX / bfile).read_bytes(),
                                         contract_id=contract_id, cutoff=cutoff, today=max(dt.date.today(), cutoff))
                    if not parsed.ok:
                        raise CommandError(f"Fixture {cfile} is invalid")
                    outcome = commit_snapshot(contract=contract, cutoff=cutoff, changes=parsed.changes,
                                              lines=parsed.lines, changes_label=cfile, billing_label=bfile,
                                              user=members["Avery Cole"].user)
                    self.stdout.write(f"  {name} {contract_id} {tag}: " + ("unchanged" if outcome.replay else "imported"))
                    if prefix == "linden-e17" and cutoff == dt.date(2026, 10, 31):
                        thread = ReviewThread.objects.get(contract=contract, key="ref:007")
                        if not thread.activity.filter(kind=ReviewActivity.COMMENT, text=NOTE_007).exists():
                            thread.assignee = members["Avery Cole"]
                            thread.save(update_fields=["assignee"])
                            ReviewActivity.objects.create(thread=thread, actor=members["Avery Cole"].user,
                                                          actor_name="Avery Cole", kind=ReviewActivity.COMMENT,
                                                          text=NOTE_007, cutoff=cutoff)
        self.stdout.write(self.style.SUCCESS("Demo workspace ready (fictional data)."))
        self.stdout.write("Passwords are printed only when a user is created or --reset-passwords is given.")
