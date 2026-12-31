"""Cross-worker admission and a cumulative PostgreSQL budget for Analytics reads."""
import hashlib
from contextlib import ExitStack, contextmanager
from time import monotonic

from django.conf import settings
from django.db import connections, transaction

# Render's synchronous Gunicorn workers use a 30-second backstop.
QUERY_SECONDS = 15


class QueryBudgetExceeded(Exception):
    pass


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


@contextmanager
def read_budget():
    deadline = monotonic() + QUERY_SECONDS
    expired = False

    # Open a read scope only for aliases the render actually uses. Rolling
    # it back restores SET LOCAL even when Django opened a savepoint.
    with ExitStack() as wrappers, ExitStack() as reads:
        opened = set()

        def limit(execute, sql, params, many, context):
            nonlocal expired
            if isinstance(sql, str) and sql.startswith(("SAVEPOINT ", "RELEASE SAVEPOINT ", "ROLLBACK TO SAVEPOINT ")):
                return execute(sql, params, many, context)
            alias = context["connection"].alias
            if alias not in opened:
                reads.enter_context(transaction.atomic(using=alias))
                reads.callback(transaction.set_rollback, True, using=alias)
                opened.add(alias)
            remaining = int((deadline - monotonic()) * 1000)
            if expired or remaining <= 0:
                expired = True
                raise QueryBudgetExceeded
            execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining)], False, context)
            try:
                return execute(sql, params, many, context)
            except Exception as exc:
                if getattr(exc.__cause__ or exc, "sqlstate", None) == "57014" and "statement timeout" in str(exc):
                    expired = True
                    raise QueryBudgetExceeded from exc
                raise

        for alias in dict.fromkeys((settings.AGORA_DB_ALIAS, "moab_app", "moab_ro", "canopy_app")):
            if alias in connections:
                wrappers.enter_context(connections[alias].execute_wrapper(limit))
        yield
        # Some source adapters translate read failures into unavailable datasets.
        if expired or monotonic() >= deadline:
            raise QueryBudgetExceeded
