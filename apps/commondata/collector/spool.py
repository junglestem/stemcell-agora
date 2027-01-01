"""Internal, run-local storage for observations awaiting settlement."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from psycopg.types.json import Json

ORPHAN_AGE = timedelta(hours=1)


# JSON-native values stay intact. The envelope also preserves types whose
# conversion before the date and secret guards would change their behavior.
TYPE_TAG = "$collector_spool_type"


def _pack(value):
    if isinstance(value, dict):
        if TYPE_TAG in value or any(not isinstance(key, str) for key in value):
            return {TYPE_TAG: "mapping", "value": [[_pack(key), _pack(item)] for key, item in value.items()]}
        return {key: _pack(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_pack(item) for item in value]
    if isinstance(value, tuple):
        return {TYPE_TAG: "tuple", "value": [_pack(item) for item in value]}
    if isinstance(value, (Decimal, date)):
        return {TYPE_TAG: type(value).__name__, "value": str(value)}
    return value


def _unpack(value):
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    if not isinstance(value, dict):
        return value
    if TYPE_TAG not in value:
        return {key: _unpack(item) for key, item in value.items()}
    kind, packed = value[TYPE_TAG], value["value"]
    if kind == "mapping":
        return {_unpack(key): _unpack(item) for key, item in packed}
    if kind == "tuple":
        return tuple(_unpack(item) for item in packed)
    return {"Decimal": Decimal, "date": date.fromisoformat, "datetime": datetime.fromisoformat}[kind](packed)


class Spool:
    def __init__(self, connection, run_id):
        self.connection = connection
        self.run_id = run_id
        self.constructed = 0
        self.selected = 0

    def append(self, record):
        sequence = self.constructed + 1
        with self.connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.collector_settlement_spool
                    (run_id, construction_seq, record)
                VALUES (%s, %s, %s)
            """, (self.run_id, sequence, Json(_pack(vars(record)))))
        self.constructed = sequence
        return sequence

    def payload(self, sequence):
        with self.connection.cursor() as cursor:
            cursor.execute("""
                SELECT record -> 'payload' FROM public.collector_settlement_spool
                WHERE run_id = %s AND construction_seq = %s
            """, (self.run_id, sequence))
            return _unpack(cursor.fetchone()[0])

    def update_scope(self, sequence, scope):
        with self.connection.cursor() as cursor:
            # Keep the input JSON's key order and numeric representation.
            cursor.execute("""
                SELECT record FROM public.collector_settlement_spool
                WHERE run_id = %s AND construction_seq = %s
            """, (self.run_id, sequence))
            record = cursor.fetchone()[0]
            record["scope"] = _pack(scope)
            cursor.execute("""
                UPDATE public.collector_settlement_spool SET record = %s
                WHERE run_id = %s AND construction_seq = %s
            """, (Json(record), self.run_id, sequence))

    def select(self, construction_seq):
        sequence = self.selected + 1
        with self.connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.collector_settlement_spool
                SET settlement_seq = %s
                WHERE run_id = %s AND construction_seq = %s AND settlement_seq IS NULL
            """, (sequence, self.run_id, construction_seq))
            if cursor.rowcount != 1:
                raise ValueError("A constructed observation must be selected exactly once")
        self.selected = sequence

    def select_fallback(self):
        with self.connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.collector_settlement_spool
                SET settlement_seq = NULL
                WHERE run_id = %s AND settlement_seq IS NOT NULL
            """, (self.run_id,))
            cursor.execute("""
                UPDATE public.collector_settlement_spool SET settlement_seq = construction_seq
                WHERE run_id = %s
            """, (self.run_id,))
        self.selected = self.constructed

    def records(self, cursor, batch_size):
        """Use keyset pages so the database driver buffers at most one page."""
        last = 0
        while True:
            cursor.execute("""
                SELECT settlement_seq, record
                FROM public.collector_settlement_spool
                WHERE run_id = %s AND settlement_seq > %s
                ORDER BY settlement_seq LIMIT %s
            """, (self.run_id, last, batch_size))
            rows = cursor.fetchall()
            if not rows:
                return
            for last, record in rows:
                yield last, SimpleNamespace(**_unpack(record))

    def selected_records(self, cursor, sequences):
        cursor.execute("""
            SELECT record FROM public.collector_settlement_spool
            WHERE run_id = %s AND settlement_seq = ANY(%s)
            ORDER BY settlement_seq
        """, (self.run_id, sequences))
        return [SimpleNamespace(**_unpack(record)) for (record,) in cursor.fetchall()]

    def clear_rows(self, cursor):
        cursor.execute("DELETE FROM public.collector_settlement_spool WHERE run_id = %s", (self.run_id,))


def reap(cursor, now, poll_lock_namespace):
    cursor.execute("""
        DELETE FROM public.collector_settlement_spool AS spool
        WHERE spool.created_at < %s AND NOT EXISTS (
            SELECT 1
            FROM public.collector_run AS run
            JOIN pg_locks AS lock
              ON lock.locktype = 'advisory' AND lock.granted
             AND lock.objsubid = 2 AND lock.classid = %s
             AND lock.database = (SELECT oid FROM pg_database WHERE datname = current_database())
             AND lock.objid::bigint = (hashtext(run.integration_key)::bigint & 4294967295)
            WHERE run.id = spool.run_id
        )
    """, (now - ORPHAN_AGE, poll_lock_namespace))
