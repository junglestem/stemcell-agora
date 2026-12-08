import time

from django.core.management.base import BaseCommand

from spikes.kernel_s0.rp import sync


class Command(BaseCommand):
    help = "Pull the Agora identity feed into the local read-only cache. Run with the sync role's DATABASE_URL."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=float, default=0, help="seconds between pulls (0 = once)")

    def handle(self, *a, loop=0, **kw):
        while True:
            try:
                self.stdout.write(f"synced {sync.run_once()} changes")
            except Exception as e:
                self.stderr.write(f"sync failed: {e}")
                if not loop:
                    raise SystemExit(2)
            if not loop:
                return
            time.sleep(loop)
