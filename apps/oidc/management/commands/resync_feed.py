from django.core.management.base import BaseCommand

from apps.oidc import services


class Command(BaseCommand):
    help = "Re-announce every user, tenant and node on the identity feed (client caches converge on the next pull)."

    def add_arguments(self, parser):
        parser.add_argument("--new-epoch", action="store_true", help="Also start a new feed history: every client cache resets itself and re-pulls from zero. Run after restoring Agora's database from a backup.")

    def handle(self, *args, **opts):
        if opts["new_epoch"]:
            self.stdout.write(f"new feed epoch: {services.new_feed_epoch()}")
        self.stdout.write(f"re-announced {services.resync_feed()} entities; feed head is now {services.feed_head()}")
