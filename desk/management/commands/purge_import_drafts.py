from django.core.management.base import BaseCommand
from django.utils import timezone

from desk.models import ImportDraft


class Command(BaseCommand):
    help = "Delete expired, unconfirmed import previews (run hourly from cron)."

    def handle(self, *args, **opts):
        count, _ = ImportDraft.objects.filter(expires_at__lte=timezone.now()).delete()
        self.stdout.write(f"Deleted {count} expired import preview(s).")
