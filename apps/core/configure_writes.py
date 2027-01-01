"""Bound database waits for interactive Configure mutations."""
from contextlib import contextmanager

from django.db import OperationalError, connections, transaction
from psycopg.errors import LockNotAvailable, QueryCanceled


class ConfigureWriteBusy(Exception):
    def __init__(self):
        super().__init__("The settings are busy. Try saving again in a moment.")


@contextmanager
def configure_write(alias):
    connection = connections[alias]
    nested = connection.in_atomic_block
    try:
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
    except OperationalError as exc:
        if isinstance(exc.__cause__, (LockNotAvailable, QueryCanceled)):
            raise ConfigureWriteBusy() from exc
        raise
