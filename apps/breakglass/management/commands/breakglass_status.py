from django.core.management.base import BaseCommand

from apps.breakglass import services
from apps.breakglass.models import BreakGlassEvent


class Command(BaseCommand):
    help = "Show whether the break-glass account exists, whether it awaits rotation, and the last events."

    def handle(self, *args, **opts):
        self.stdout.write(str(services.status()))
        for e in BreakGlassEvent.objects.all()[:20]:
            self.stdout.write(f"{e.at:%Y-%m-%d %H:%M:%S}Z {e.kind} ip={e.ip} {e.detail or ''}")
