"""Cross-worker admission and a cumulative PostgreSQL budget for Analytics reads."""
import hashlib
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic

from django.conf import settings
from django.db import connections, transaction

# Render's synchronous Gunicorn workers use a 30-second backstop.
QUERY_SECONDS = 15
_read_deadline = ContextVar("analytics_read_deadline", default=None)


def source_deadline(deadline):
    read_deadline = _read_deadline.get()
    if read_deadline is None:
        return deadline
    # Reserve time for projecting the result and unwinding the read transaction.
    return min(deadline, read_deadline - 0.25)


class QueryBudgetExceeded(Exception):
    degraded = False


@contextmanager
def admission(owner, context):
    material = f"moab.analytics:{owner}:{context}".encode()
    key = int.from_bytes(hashlib.sha256(material).digest()[:8], "big", signed=True)
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        acquired, = cursor.fetchone()
        try:
            yield acquired
        finally:
            if acquired:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [key])


@dataclass
class ReadBudgetResult:
    degraded: bool = False


@contextmanager
def read_budget():
    result = ReadBudgetResult()
    deadline = monotonic() + QUERY_SECONDS
    failures = []

    def exhausted():
        failure = QueryBudgetExceeded()
        failures.append(failure)
        return failure

    # Open a read scope only for aliases the render actually uses. Rolling
    # it back restores SET LOCAL even when Django opened a savepoint.
    with ExitStack() as wrappers, ExitStack() as reads:
        opened = set()

        def limit(execute, sql, params, many, context):
            if isinstance(sql, str) and sql.startswith(("SAVEPOINT ", "RELEASE SAVEPOINT ", "ROLLBACK TO SAVEPOINT ")):
                return execute(sql, params, many, context)
            if failures or monotonic() >= deadline:
                raise exhausted()
            alias = context["connection"].alias
            if alias not in opened:
                reads.enter_context(transaction.atomic(using=alias))
                reads.callback(transaction.set_rollback, True, using=alias)
                opened.add(alias)
            remaining = int((deadline - monotonic()) * 1000)
            if remaining <= 0:
                raise exhausted()
            try:
                execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining)], False, context)
                if monotonic() >= deadline:
                    raise exhausted()
                return execute(sql, params, many, context)
            except Exception as exc:
                if getattr(exc.__cause__ or exc, "sqlstate", None) == "57014" and "statement timeout" in str(exc):
                    raise exhausted() from exc
                raise

        for alias in dict.fromkeys((settings.AGORA_DB_ALIAS, "moab_app", "moab_ro", "canopy_app")):
            if alias in connections:
                wrappers.enter_context(connections[alias].execute_wrapper(limit))
        token = _read_deadline.set(deadline)
        try:
            yield result
        except QueryBudgetExceeded:
            raise
        except Exception as exc:
            if failures or monotonic() >= deadline:
                raise QueryBudgetExceeded from exc
            raise
        finally:
            _read_deadline.reset(token)
        # Only explicit dataset degradation can account for budget exhaustion.
        if failures:
            if any(not failure.degraded for failure in failures):
                raise QueryBudgetExceeded
            result.degraded = True
        elif monotonic() >= deadline:
            raise QueryBudgetExceeded
