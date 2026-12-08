from django.core.management.base import BaseCommand

from apps.oidc import push


class Command(BaseCommand):
    help = "Show each push subscription: where the consumer reports being against the feed head, and how its last deliveries went."

    def handle(self, *args, **opts):
        rows = push.status()
        if not rows:
            self.stdout.write("no push subscriptions (no sync client declares push_url)")
        for r in rows:
            behind = "no reply yet" if r["behind"] is None else f"{r['behind']} behind" if r["behind"] >= 0 else f"{-r['behind']} AHEAD of head"
            self.stdout.write(
                f"{r['client_id']} [{r['audience']}] {'on' if r['enabled'] else 'OFF'} {r['url']}: cursor {r['acked_seq']} / head {r['head']} ({behind}); "
                f"last ok {r['last_success_at'] or 'never'}; failures {r['failures']}" + (f"; last error: {r['last_error']}" if r["last_error"] else "")
            )
