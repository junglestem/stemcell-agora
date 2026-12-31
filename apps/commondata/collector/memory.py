"""Process-wide RSS samples for collector logs."""
import os
import resource
import sys
from contextlib import contextmanager
from time import monotonic


def _current_rss_kib():
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return "unavailable"


def log_memory(log, event, *, integration, records, correlation, elapsed=None):
    if not log:
        return
    try:
        max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except OSError:
        max_rss = "unavailable"
    else:
        if sys.platform == "darwin":
            max_rss //= 1024
    duration = f" elapsed_seconds={elapsed:.3f}" if elapsed is not None else ""
    log(
        f"collector_memory event={event} pid={os.getpid()} {correlation} "
        f"integration={integration} records={records} "
        f"rss_kib={_current_rss_kib()} max_rss_kib={max_rss}{duration}"
    )


@contextmanager
def settlement_memory(log, row, run_id, records):
    row["settlement_records"] = records
    sample = {"integration": row["key"], "records": records, "correlation": f"run={run_id}"}
    started = monotonic()
    log_memory(log, "settlement_start", **sample)
    try:
        yield
    finally:
        log_memory(log, "settlement_end", **sample, elapsed=monotonic() - started)
