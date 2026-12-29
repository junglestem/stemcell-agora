from django.core.management.base import BaseCommand

from apps.canopy import services


class Command(BaseCommand):
    help = "Evaluate Canopy thresholds against staged telemetry and queue newly raised alerts."

    def handle(self, **options):
        raised = services.evaluate_thresholds()
        self.stdout.write(f"thresholds: raised={raised}")
