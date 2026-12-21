from django.core.management.base import BaseCommand, CommandError

from apps.moab.recertify import CertificationError, certify, render


class Command(BaseCommand):
    help = (
        "Certify every enabled collector integration. "
        "Prints staging, literal read, assisted read, and exposure, then restores Smart Board preference."
    )

    def handle(self, **options):
        try:
            report = certify()
        except CertificationError as exc:
            raise CommandError(exc.message) from exc
        self.stdout.write(render(report))
        if report.failed:
            raise CommandError(f"{report.failed} enabled integration(s) failed certification.")
