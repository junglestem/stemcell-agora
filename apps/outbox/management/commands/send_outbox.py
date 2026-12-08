import time

from django.core.management.base import BaseCommand

from apps.outbox import services


class Command(BaseCommand):
    help = "Send due outbox email once, or keep draining with --loop (Render cron runs it once a minute)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--interval", type=int, default=30)

    def handle(self, *args, **opts):
        while True:
            result = services.drain()
            self.stdout.write(f"outbox: sent={result['sent']} failed={result['failed']} pending={services.pending_count()}")
            if not opts["loop"]:
                return
            time.sleep(opts["interval"])
