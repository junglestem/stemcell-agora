"""Bound database waits for interactive Configure mutations."""
from contextlib import contextmanager
from functools import wraps
from time import sleep

from django.db import OperationalError, connections, transaction
from psycopg.errors import LockNotAvailable, QueryCanceled


class ConfigureWriteBusy(Exception):
    def __init__(self, subject, *, read=False):
        outcome = "could not be shown" if read else "was not saved"
        next_step = "try again" if read else "submit the change again"
        super().__init__(
            f"{subject} {outcome}. The collector may still be writing integration state, "
            f"or another Configure save may be in progress. Wait 5 seconds, then {next_step}."
        )


def configure_action(view):
    """Signal successful POSTs even when the response only swaps a fragment."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        if request.method == "POST" and 200 <= response.status_code < 300 and not getattr(
            request, "configure_failed", False
        ):
            response["X-Configure-Succeeded"] = "true"
        return response

    return wrapped


def configure_error(request, error):
    request.configure_failed = True
    return str(error)


def configure_write(alias, operation, *, subject, read=False):
    """Retry only the transaction, after the first attempt has rolled back."""
    for attempt in range(2):
        try:
            with _configure_transaction(alias) as cursor:
                return operation(cursor)
        except OperationalError as exc:
            if not isinstance(exc.__cause__, (LockNotAvailable, QueryCanceled)):
                raise
            if attempt:
                raise ConfigureWriteBusy(subject, read=read) from exc
        sleep(0.25)


@contextmanager
def _configure_transaction(alias):
    connection = connections[alias]
    nested = connection.in_atomic_block
    with transaction.atomic(using=alias), connection.cursor() as cursor:
        # pg_settings reports both values in milliseconds. Preserve any
        # tighter limit the deployment or the caller already applied.
        cursor.execute("""
            SELECT name, setting FROM pg_settings
            WHERE name IN ('lock_timeout', 'statement_timeout')
        """)
        previous = dict(cursor.fetchall())
        lock_ms = min(2000, int(previous["lock_timeout"]) or 2000)
        statement_ms = min(8000, int(previous["statement_timeout"]) or 8000)
        cursor.execute("""
            SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)
        """, (str(lock_ms), str(statement_ms)))
        yield cursor
        # Keep the limits through a real commit, including deferred SQL.
        # A successful savepoint instead restores its caller's limits.
        if nested:
            cursor.execute("""
                SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)
            """, (previous["lock_timeout"], previous["statement_timeout"]))
