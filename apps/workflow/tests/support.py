"""Shared test support: handlers, definitions, a site, a controllable clock."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase

from apps.outbox.models import OutboxMessage
from apps.workflow import handlers
from apps.workflow.models import ProcessDefinition
from config.testkit import World

from . import bpmn


def record(ctx, order_id):
    """The fixture handler: leaves one row behind (an OutboxMessage, written in the advance's own transaction), so a test can see
    whether the advance that ran it committed or rolled back."""
    OutboxMessage.objects.create(kind="test.record", to_email="ops@example.com", subject=f"{ctx.task_name}:{order_id}", body="")
    return {"task": ctx.task_name, "order": order_id}


def boom(ctx, order_id):
    raise RuntimeError("handler exploded")


def register_test_handlers(testcase) -> None:
    for name, fn in {"test.record": record, "test.boom": boom}.items():
        handlers.register(name, fn)
        testcase.addCleanup(handlers.unregister, name)


def publish(key, xml, process_id, version=1, **extra) -> ProcessDefinition:
    return ProcessDefinition.objects.create(key=key, version=version, process_id=process_id, bpmn_xml=xml, status="published", **extra)


def standard_definitions() -> dict[str, ProcessDefinition]:
    return {
        "simple": publish("simple", bpmn.SIMPLE, "simple"),
        "chain": publish("chain", bpmn.CHAIN, "chain"),
        "order": publish("order", bpmn.ORDER, "order"),
        "boom": publish("boom", bpmn.BOOM, "boom"),
        "unregistered": publish("unregistered", bpmn.UNREGISTERED, "unregistered"),
        "prescript": publish("prescript", bpmn.PRESCRIPT, "prescript"),
    }


def sites():
    """Two site org nodes, built through the kernel fixtures (a stack bootstraps one tenant, once per test)."""
    world = World()
    return world.north, world.south


def records() -> list[str]:
    return sorted(OutboxMessage.objects.filter(kind="test.record").values_list("subject", flat=True))


@contextmanager
def clock_ahead(**delta):
    """SpiffWorkflow's timers read `datetime.now(timezone.utc)` and nothing else: shift that clock by `delta`."""
    offset = timedelta(**delta)

    class Shifted(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz or timezone.utc) + offset

    with mock.patch("SpiffWorkflow.bpmn.specs.event_definitions.timer.datetime", Shifted):
        yield


class RealCommitTestCase(TransactionTestCase):
    """Real commits and one connection per thread. The append-only tables refuse TRUNCATE, which is how a TransactionTestCase resets
    the database, so those guards are lifted around that reset only (the same shape as apps/units/tests/test_snapshot_concurrency.py)."""

    GUARDS = """SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                WHERE t.tgfoid = 'agora_forbid_change'::regproc AND (t.tgtype & 32) = 32"""  # tgtype bit 32: fires on TRUNCATE

    def _set_guards(self, action):
        with connection.cursor() as cur:
            cur.execute(self.GUARDS)
            for table, trigger in cur.fetchall():
                cur.execute(f'ALTER TABLE "{table}" {action} TRIGGER "{trigger}"')

    def _fixture_teardown(self):
        self._set_guards("DISABLE")
        try:
            super()._fixture_teardown()
        finally:
            self._set_guards("ENABLE")
