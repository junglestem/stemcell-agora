import logging
import signal
import time

import psycopg
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import OperationalError, connections

from apps.oidc import push

log = logging.getLogger("apps.oidc.push")
CHANNEL = "agora_feed"
IDLE_SECONDS = 5.0  # the longest the worker sleeps even if no notification arrives (a lost NOTIFY costs at most this)


class Command(BaseCommand):
    help = (
        "Push identity changes to registered consumers (the worker process: Render background worker `agora-push`). Wakes on the feed "
        "trigger's NOTIFY, which Postgres sends at commit, and on a timer. `--once` makes one pass and exits (smoke checks, cron)."
    )

    listener = None

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="One pass over the due subscriptions, then exit.")

    def handle(self, *args, **opts):
        if opts["once"]:
            self._report(push.deliver_due())
            return
        stop = []
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.append(1))  # a deploy stops the worker between deliveries, never inside one
        self.stdout.write("push worker started")
        while not stop:
            try:
                self._listen()
                while not stop:
                    self._report(push.deliver_due())
                    self._sleep(push.next_wake())
            except (OperationalError, psycopg.OperationalError) as exc:  # the database went away: reconnect and carry on (Render restarts a crashed worker anyway)
                log.warning("database connection lost (%s); reconnecting", exc)
                connections[settings.AGORA_DB_ALIAS].close()
                self._close_listener()
                time.sleep(2)
        self.stdout.write("push worker stopped")

    def _report(self, reports):
        for r in reports:
            line = f"{r['client']}: ({r['after']}, {r['next_cursor']}] of head {r['head']}: " + ("delivered" if r["ok"] else f"NOT delivered: {r['error']}")
            (self.stdout.write if r["ok"] else self.stderr.write)(line)

    def _listen(self):
        """A connection of its own, in autocommit, for LISTEN: delivery transactions on Django's connection never touch it."""
        self._close_listener()
        params = {k: v for k, v in connections[settings.AGORA_DB_ALIAS].get_connection_params().items() if k not in ("cursor_factory", "context", "prepare_threshold")}
        self.listener = psycopg.connect(**params, autocommit=True)
        self.listener.execute(f"LISTEN {CHANNEL}")

    def _close_listener(self):
        if self.listener is not None:
            try:
                self.listener.close()
            except psycopg.Error:
                pass
            self.listener = None

    def _sleep(self, wait):
        """Block until a NOTIFY arrives, the next subscription is due, or IDLE_SECONDS pass."""
        timeout = IDLE_SECONDS if wait is None else min(max(wait, 0.05), IDLE_SECONDS)
        for _ in self.listener.notifies(timeout=timeout, stop_after=1):
            break
