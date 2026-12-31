"""One Huey tick asks the keeper which integrations fire.

Huey enqueues the tick once a minute. The worker's first wait is five seconds,
then it asks the keeper whether to fire. After that it sleeps the seconds the
keeper just returned and asks again. That ask is the resync. There is no fixed
tick and no halfway ask. A yes means the ask landed within five seconds of the
mark, early or late, and the poller's clock is that mark. The worker does not
compute the mark. A deadline still inside this minute, including a beat on the
wake's last instant, is slept until. A 90 second pin and a 90 second beat are kept.

A deadline stored by the previous scheduler is normalized before that choice.
An ordinary automatic deadline moves to the nearest beat. An active server wait
snaps forward and is not shortened. A partial retry stays off the grid.

Credentials for a future boundary are resolved before the wait. An automatic
poll takes the keeper's beat mark. Integrations due on the same mark launch
in the saved run order, up to the configured slot cap. An integration waiting
for a slot keeps that mark. The run's start is the actual
invocation. The run's finish is when that poll returned. Those times are not
rewritten onto each other. The stored deadline stays the cut, so a late
upstream read keeps the clock it used.

A beat-aligned deadline more than five seconds behind this wake has missed its
slot. Missed slots are not started off the mark. When the next mark is still
inside this wake, the tick sleeps the keeper's gap and asks again. A wake that
lands within five seconds of a later boundary takes that one cut. Elapsed time
is measured from the tick itself, including the overlap lock and the deadline
queries, so a setup that leaves the mark's window is visible before an ordinary
Auto poll is accepted.
Enabling, waking, or reconfiguring an integration does not store a first
deadline. The row is only eligible. The keeper is asked at the invocation.
Only the keeper’s wait is cached between fresh asks. A row with no deadline is not called unless the
ask is already within five seconds of a beat.
A manual pin and a partial-coverage retry are not moved. A late pin keeps its
phase and runs at the wake. A partial retry runs at its own due time. A snapped
server wait is a beat boundary, so a missed one waits for the next one too. The
server flag stays set. The due is not brought forward.

An idle wake still refreshes capture stats and reconciles integration health.
That includes a wake whose next deadline is in a later minute, and a wake where
nothing is enabled. Disabling the last integration clears its open health event
on that wake.

The advisory lock serializes keeper decisions. Network reads run with the
integration's own session lock, so a different tick can plan while they run.
"""
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from apps.commondata.collector.compression import account_skipped_beats, remember_governing_schedule
from apps.commondata.collector.heartbeat import (
    FIRST_WAIT, ask, effective_cadence, read_beat, snap_down,
)
from apps.commondata.collector.memory import log_memory
from apps.commondata.collector.pollers import REGISTRY
from apps.commondata.collector.schedule import (
    DISPATCH_LOCK as LOCK_KEY,
    cycle, defer_missed_auto, housekeep, normalize_legacy_deadlines, running_integrations, warm_boundary,
)

# ``tasks.dispatch_due_polls`` is ``crontab(minute="*")``. Huey enqueues that
# periodic task once a minute. A deadline inside the minute is waited out here.
# A deadline in the following minute belongs to the next wake. The web role
# imports this module without loading Huey's tasks.
DISPATCH_INTERVAL = timedelta(minutes=1)


class ElapsedClock:
    """A wake's tick, plus monotonic time since this clock was created, plus ``advance``.

    ``start`` is the tick timestamp. The monotonic baseline is taken here, not
    on the first ``running`` call, so the overlap lock and the deadline queries
    count. A read after that setup is the tick plus the time that has actually
    passed. A beat's yes is five seconds either side of its mark. A test
    freezes ``source`` and advances the poll's duration itself.
    """

    def __init__(self, start, source=None):
        self.start = start if start.tzinfo is not None else start.replace(tzinfo=timezone.utc)
        self._source = time.monotonic if source is None else source
        self._extra = 0.0
        self._lock = threading.Lock()
        self._mark = self._source()

    def running(self):
        """The baseline is the tick. Calling this does not move it."""
        return

    def __call__(self):
        with self._lock:
            elapsed = self._extra if self._mark is None else (self._source() - self._mark) + self._extra
            return self.start + timedelta(seconds=elapsed)

    def advance(self, seconds):
        with self._lock:
            if seconds > 0:
                self._extra += float(seconds)


def dispatch_due(connection, *, now=None, environ=None, registry=None, log=None, transport=None, sleep=None, prober=None, clock=None, completed=None, pause=None, wall=None, answers=None):
    """Poll due integrations using short advisory locks for planning and mark spending.

    ``now`` is the start of this tick. ``wall`` is the clock the waits are read
    from. It defaults to elapsed time since ``now``, and that elapsed time
    starts before the overlap lock. A deadline still ahead, including a beat
    boundary on this wake's last instant, is slept until. The sleep is the time
    the wall clock still has left. Credentials for that boundary are resolved
    before the sleep. The poller's clock is the boundary. The run records when
    the poll was actually entered.
    ``pause`` is that wait. ``sleep`` stays the per-request pacing inside a poll.
    A throttle's deadline is measured when the attempt finishes (``completed``, or
    the wall clock), so a 429 late in the poll keeps the full server wait.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    # Baseline at the tick, before the lock and the deadline queries. A later
    # ``running`` call must not drop the time those take.
    if wall is None:
        wall = ElapsedClock(now)
    started = time.monotonic()
    record_counts = {}
    try:
        return _cover_wake(
            connection, now,
            environ=os.environ if environ is None else environ,
            registry=REGISTRY if registry is None else registry,
            log=log, transport=transport, sleep=sleep, prober=prober, clock=clock,
            completed=completed, pause=pause or _pause, wall=wall,
            answers={} if answers is None else answers, record_counts=record_counts,
        )
    finally:
        log_memory(
            log, "dispatch_cycle", integration=",".join(record_counts) or "none",
            records=sum(record_counts.values()), correlation=f"wake={now.isoformat()}",
            elapsed=time.monotonic() - started,
        )


def _pause(seconds):
    if seconds > 0:
        time.sleep(seconds)


def _aware(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _wait_until(clock, target, pause):
    """Sleep only the time still left. A no-op pause is treated as that wait."""
    clock.running()
    wall = _aware(clock())
    if wall >= target:
        return
    pause((target - wall).total_seconds())
    wall = _aware(clock())
    if wall < target:
        clock.advance((target - wall).total_seconds())


def _cover_wake(connection, start, *, pause, wall, answers, **poll):
    """Ask the keeper from ``start`` through the beat on ``start`` plus one minute.

    The first wait is five seconds, unless the wake is already inside a mark's
    window: a one-second-late start still gets its yes and is not pushed a full
    period. After that the worker sleeps only the keeper's seconds-until-fire
    and asks again. That ask corrects the sleep. An off-grid due exactly one
    minute ahead belongs to the next wake. A beat-aligned slot more than five
    seconds behind is moved to the next boundary and is not started. Credentials
    for a future on-beat mark are resolved before that wait.
    """
    window_end = start + DISPATCH_INTERVAL
    attempted = False
    warmed = {}
    initial = not answers
    while True:
        moment = _aware(wall())
        # Sleep returns a little late. The boundary on this wake's last instant
        # is the whole of that second, so a few milliseconds past it still counts.
        if _past_window(moment, window_end):
            break
        if not _try_lock(connection):
            if poll["log"]:
                poll["log"]("collector planning overlapped")
            return attempted
        try:
            # Each step reads the clock again. A slow read between them is visible
            # to the missed-deadline move, the same as a slow cycle load.
            normalize_legacy_deadlines(connection, _aware(wall()))
            # Count a closed beat before a missed one-times deadline moves.
            # The revision in effect when the window closed is the one that governs it.
            # The observation reads the integration row. A slow read can leave the
            # window, so the missed deadline is moved again after it, the same as
            # a slow cycle load.
            account_skipped_beats(connection, _aware(wall()))
            defer_missed_auto(connection, _aware(wall()))
            remember_governing_schedule(connection, _aware(wall()))
            defer_missed_auto(connection, _aware(wall()))
            moment = _aware(wall())
            if _past_window(moment, window_end):
                break
            firing, target = _plan(connection, moment, answers)
        finally:
            _unlock(connection)
        if initial and target is None:
            # Give first discovery one opportunity to see an integration enabled
            # while the consumer starts.
            initial = False
            _wait_until(wall, _aware(start) + timedelta(seconds=FIRST_WAIT), pause)
            continue
        initial = False
        if firing:
            wall.running()
            ran = cycle(
                connection, now=moment, wall=wall, warmed=warmed, **poll,
            )
            attempted = ran or attempted
            # A preview yes that the load did not take must not spin the wake.
            if ran:
                continue
        if target is None or not _due_this_wake(connection, target, window_end) or target <= _aware(wall()):
            break
        with connection.cursor() as cursor:
            beat = read_beat(cursor)
        if _on_beat(target, beat):
            warm_boundary(connection, target, poll["environ"], warmed, wall)
        # Preparing credentials can cross the mark. Ask again at the new time.
        _wait_until(wall, target, pause)
    if not attempted:
        housekeep(connection, _aware(wall()), poll.get("log"))
    return attempted


def _past_window(moment, window_end):
    """True once the whole second is after this wake.

    Comparing instants drops a beat that falls on ``window_end`` when the wait
    wakes a few milliseconds late. The dispatcher still has that second.
    """
    return _aware(moment).replace(microsecond=0) > _aware(window_end).replace(microsecond=0)


def _due_this_wake(connection, target, window_end):
    """A deadline inside the wake, or a beat boundary on the wake's last instant.

    An off-grid due that falls exactly on that instant belongs to the next wake.
    A partial retry scheduled one minute ahead is that case.
    """
    if target is None or target > window_end:
        return False
    if target < window_end:
        return True
    with connection.cursor() as cursor:
        beat = read_beat(cursor)
    return _on_beat(target, beat)


def _on_beat(moment, beat):
    """True when ``moment``'s whole second is a UTC beat boundary."""
    whole = _aware(moment).replace(microsecond=0)
    return snap_down(whole, beat) == whole


def _plan(connection, moment, answers):
    """``(firing, target)``. ``target`` is the soonest instant the keeper would fire.

    The ask is pure. Spending a yes happens when the invocation commits to the
    call, so a preview here cannot consume the mark.
    """
    moment = _aware(moment)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT i.integration_key, coalesce(i.cadence_mode, 'auto'),
                   i.cadence_seconds, i.aligned_beat_seconds, s.due_at,
                   coalesce(s.partial_retries, 0), i.xmin::text, s.last_fire_mark
            FROM public.collector_integration i
            LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
            WHERE i.enabled
        """)
        rows = cursor.fetchall()
        beat = read_beat(cursor)
        running = running_integrations(cursor)
    enabled = {row[0] for row in rows}
    for key in answers.keys() - enabled:
        del answers[key]
    firing = False
    soonest = None
    for key, mode, cadence, aligned, due_at, partials, revision, last_mark in rows:
        if key in running:
            continue
        cached = answers.get(key)
        due = None if due_at is None else _aware(due_at)
        partial = bool(partials)
        seconds = effective_cadence(mode, cadence, aligned, beat)
        yes, gap, _ = ask(
            moment, beat, due=due, mode=mode, cadence=seconds, partial=partial,
            last_mark=last_mark,
        )
        signature = (revision, beat, due, partials, last_mark)
        if cached is None and not yes:
            gap = min(gap, FIRST_WAIT)
        elif cached is not None and cached[0] != signature:
            del answers[key]
        # Store the keeper's x for this wait. On resync, the fresh row always
        # determines the answer, including when this signature has changed.
        answers[key] = (signature, gap)
        when = moment + timedelta(seconds=answers[key][1])
        firing |= yes
        if soonest is None or when < soonest:
            soonest = when
    return firing, soonest


def _try_lock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
        return bool(cursor.fetchone()[0])


def _unlock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
