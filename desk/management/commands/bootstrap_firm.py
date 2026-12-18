"""Create a firm and a one-time owner invitation (no shared passwords).

    python manage.py bootstrap_firm --firm "Acme Bookkeeping" --email owner@acme.example
"""
import datetime as dt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from desk.models import Firm, Invitation


class Command(BaseCommand):
    help = "Create a firm (if needed) and print a single-use owner invitation link."

    def add_arguments(self, parser):
        parser.add_argument("--firm", required=True)
        parser.add_argument("--email", required=True)
        parser.add_argument("--base-url", default="http://localhost:8000")
        parser.add_argument("--skip-if-exists", action="store_true",
                            help="Do nothing if the firm already exists (for automatic first-run use).")

    def handle(self, *args, firm, email, base_url, skip_if_exists=False, **opts):
        email = email.strip().lower()
        if "@" not in email:
            raise CommandError("Enter a valid email address.")
        if skip_if_exists and Firm.objects.filter(name=firm.strip()).exists():
            self.stdout.write(f"Firm already exists, no new invitation: {firm.strip()}")
            return
        firm_obj, created = Firm.objects.get_or_create(name=firm.strip())
        token, digest = Invitation.new_token()
        Invitation.objects.create(firm=firm_obj, email=email, role="owner", token_hash=digest,
                                  expires_at=timezone.now() + dt.timedelta(days=settings.INVITATION_DAYS))
        self.stdout.write(("Created" if created else "Using existing") + f" firm: {firm_obj.name}")
        self.stdout.write(f"Owner invitation for {email} (single use, expires in {settings.INVITATION_DAYS} days):")
        self.stdout.write(f"{base_url.rstrip('/')}/invite/{token}/")
