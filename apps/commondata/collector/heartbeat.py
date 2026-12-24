"""The deployment's capture clock.

Automatic cadence is a whole multiple of the deployment beat, up to one hour.
Manual pins use the owner's seconds and keep their own phase.

Comparisons use UTC epoch boundaries. Local time is a display concern.
"""
import math
from datetime import datetime, timedelta, timezone

DEFAULT_BEAT = 300
MAX_AUTO_SECONDS = 3600
MAX_WORKERS = 16
MAX_SECONDS = 24 * 3600


def _positive(beat):
    try:
        beat = int(beat)
    except (TypeError, ValueError):
        return DEFAULT_BEAT
    return beat if beat > 0 else DEFAULT_BEAT


def _aware(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def require_seconds(value, *, maximum=MAX_SECONDS):
    """A whole number of seconds from 1 through the specified maximum."""
    text = str(value).strip()
    if not text.isdecimal() or len(text) > 5:
        raise ValueError
    number = int(text)
    if number < 1 or number > maximum:
        raise ValueError
    return number


def parse_beat(text):
    """The stored beat, or the default when the text is not a legal seconds value."""
    try:
        return require_seconds(text, maximum=MAX_AUTO_SECONDS)
    except ValueError:
        return DEFAULT_BEAT


def migrated_cadence(seconds, beat=DEFAULT_BEAT):
    """Align existing cadence to a whole beat within the automatic rails."""
    beat = _positive(beat)
    return effective_cadence("auto", seconds, beat, beat), beat


def _multiple(seconds, aligned_beat):
    beat = _positive(aligned_beat)
    return max(1, (int(seconds or 0) + beat - 1) // beat)


def _top_multiple(beat):
    return MAX_AUTO_SECONDS // beat


def effective_cadence(mode, cadence_seconds, aligned_beat_seconds, beat):
    """Rescale the saved multiple to the current beat and apply its rails."""
    beat = _positive(beat)
    if mode == "manual":
        return max(1, min(int(cadence_seconds or beat), MAX_SECONDS))
    return min(_multiple(cadence_seconds, aligned_beat_seconds), _top_multiple(beat)) * beat


def step_cadence(mode, cadence_seconds, aligned_beat_seconds, beat, direction):
    """Move one step from the effective multiple on the current rails."""
    if mode == "manual":
        return int(cadence_seconds), int(aligned_beat_seconds)
    beat = _positive(beat)
    current = effective_cadence(mode, cadence_seconds, aligned_beat_seconds, beat) // beat
    multiple = max(1, min(_top_multiple(beat), current + direction))
    return multiple * beat, beat


def snap_down(moment, beat):
    """The UTC epoch boundary at or before ``moment``."""
    moment = _aware(moment)
    beat = _positive(beat)
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % beat), tz=timezone.utc)


def snap_up(moment, beat):
    """The first UTC epoch boundary at or after ``moment``. A moment already on one stays."""
    moment = _aware(moment)
    beat = _positive(beat)
    epoch = int(moment.timestamp())
    if moment.microsecond:
        epoch += 1
    if epoch % beat == 0:
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    return datetime.fromtimestamp(epoch + (beat - epoch % beat), tz=timezone.utc)


def nearest_beat(moment, beat):
    """The UTC beat boundary closest to ``moment``. A tie moves forward."""
    moment = _aware(moment)
    down = snap_down(moment, beat)
    up = snap_up(moment, beat)
    if up == down or (moment - down) >= (up - moment):
        return up
    return down


def next_auto_due(anchor, cadence, beat):
    """The next beat-aligned due time after ``anchor``.

    Count the cadence from the boundary at or before the anchor, then step forward
    by one beat while that time is not yet after the anchor. A tick two seconds
    past a boundary with a 300s cadence is due on the following boundary, not
    one beat later than that.
    """
    anchor = _aware(anchor)
    beat = _positive(beat)
    step = max(int(cadence), beat)
    due = snap_down(anchor, beat) + timedelta(seconds=step)
    while due <= anchor:
        due += timedelta(seconds=beat)
    return due


def beat_at(moment, beat, *, earliest=None, cadence=None, anchor=None):
    """The grid boundary the keeper is counting toward.

    ``cadence`` selects a later beat counted from ``anchor``.
    ``earliest`` is a server reset: the first boundary at or after that instant.
    With neither, a moment already inside a beat's second uses that beat, and
    any other second uses the next boundary.
    """
    moment = _aware(moment)
    beat = _positive(beat)
    if cadence is not None:
        return next_auto_due(anchor if anchor is not None else moment, cadence, beat)
    if earliest is not None:
        return snap_up(_aware(earliest), beat)
    whole = moment.replace(microsecond=0)
    if snap_down(whole, beat) == whole:
        return whole
    return snap_up(moment, beat)


# The worker's only fixed wait, and the width of a yes around a mark.
# A yes is within this many seconds of an open mark. A stored due is a lower bound.
FIRST_WAIT = 5
TOLERANCE = 5


def ask(moment, beat, *, due=None, mode="auto", cadence=None, partial=False, last_mark=None):
    """``(yes, seconds_until_fire, mark)`` for one integration at ``moment``.

    The worker asks. This function is the answer. It does not sleep and it does
    not store a deadline. Automatic marks use a window of ±``TOLERANCE``
    seconds. ``seconds_until_fire`` is how long the
    worker sleeps before it asks again: the next mark when this one is a yes or
    already spent, otherwise the upcoming mark. A manual pin and a partial
    retry use their own due time as the mark. An automatic row uses the beat.
    A stored due is the earliest the row can fire.
    """
    moment = _aware(moment)
    beat = _positive(beat)
    if (mode or "auto") == "manual" or partial:
        step = cadence if cadence is not None else beat
        answer = _ask_own(moment, due, step, spent=False)
        if answer[0] and answer[2] == last_mark:
            return _ask_own(moment, due, step, spent=True)
        return answer
    answer = _ask_auto(moment, beat, due=due, cadence=cadence, spent=False)
    if answer[0] and answer[2] == last_mark:
        return _ask_auto(moment, beat, due=due, cadence=cadence, spent=True)
    return answer


def _gap(moment, target):
    seconds = (_aware(target) - moment).total_seconds()
    return seconds if seconds > 0 else 0.0


def _within(moment, mark):
    return abs((moment - _aware(mark)).total_seconds()) <= TOLERANCE


def _open_mark(moment, beat):
    """The beat boundary within ±``TOLERANCE`` of ``moment``, or ``None``."""
    down = snap_down(moment, beat)
    up = snap_up(moment, beat)
    near = []
    if _within(moment, down):
        near.append(down)
    if up != down and _within(moment, up):
        near.append(up)
    if not near:
        return None
    if len(near) == 1:
        return near[0]
    return nearest_beat(moment, beat)


def _ask_own(moment, due, cadence, spent):
    """A manual pin or a partial retry. The mark is its own due, not a beat."""
    try:
        step = max(int(cadence), 1)
    except (TypeError, ValueError):
        step = 1
    if due is None:
        mark = moment.replace(microsecond=0)
        nxt = mark + timedelta(seconds=step)
        if spent:
            return False, _gap(moment, nxt), nxt
        return True, _gap(moment, nxt), mark
    exact = _aware(due)
    mark = exact.replace(microsecond=0)
    nxt = mark + timedelta(seconds=step)
    if moment < exact:
        return False, _gap(moment, exact), mark
    if _within(moment, mark) and not spent:
        return True, _gap(moment, nxt), mark
    # Already past the window. A partial retry and a manual pin are not moved
    # onto the next beat, so this ask runs them. Waiting for a later step would
    # strand the retry between minute wakes.
    late = moment.replace(microsecond=0)
    following = late + timedelta(seconds=step)
    if spent:
        return False, _gap(moment, following), following
    return True, _gap(moment, following), late


def _ask_auto(moment, beat, *, due, cadence, spent):
    """An automatic row. A missing due is the open beat, never an immediate off-grid call."""
    try:
        step = max(int(cadence if cadence is not None else beat), beat)
    except (TypeError, ValueError):
        step = beat
    if due is None:
        mark = _open_mark(moment, beat)
        if mark is None or spent:
            target = snap_up(moment, beat)
            if mark is not None and spent:
                target = next_auto_due(mark, step, beat)
            return False, _gap(moment, target), target
        return True, _gap(moment, next_auto_due(mark, step, beat)), mark
    exact = _aware(due)
    stored = exact.replace(microsecond=0)
    if moment < exact:
        return False, _gap(moment, exact), stored
    if _within(moment, stored) and not spent:
        return True, _gap(moment, next_auto_due(stored, step, beat)), stored
    live = _open_mark(moment, beat)
    if (
        live is not None and live > stored and not spent
        and (live - stored).total_seconds() > TOLERANCE
    ):
        return True, _gap(moment, next_auto_due(live, step, beat)), live
    following = next_auto_due(stored, step, beat)
    while moment > following + timedelta(seconds=TOLERANCE):
        following = next_auto_due(following, step, beat)
    if _within(moment, following) and not spent:
        return True, _gap(moment, next_auto_due(following, step, beat)), following
    return False, _gap(moment, following), following


def floor_due(anchor, cadence, hint, beat):
    """The first beat at or after a positive server deadline.

    A positive hint is the server's own wait, counted from ``anchor``, even when
    that wait is shorter than the cadence. The hint is never shortened. Snapping
    only moves the due time later. A non-positive hint keeps the cadence.
    The instant is the keeper's boundary for that reset.
    """
    anchor = _aware(anchor)
    hint = int(hint)
    wait = hint if hint > 0 else int(cadence)
    return beat_at(anchor, beat, earliest=anchor + timedelta(seconds=wait))


def wait_seconds(due, now):
    """Display the remaining seconds until the ordinary next mark."""
    return math.ceil(_gap(_aware(now), due)) if due is not None else 0


def beat_badge(mode, seconds, *, remaining=0):
    """E8c two-segment badge. Auto uses info. Manual pins and server waits use warning."""
    from apps.core.badges import beat_value

    return {
        "slug": "beat",
        "label": "Beat",
        "value": beat_value(remaining or seconds),
        "tone": "warning" if remaining or mode == "manual" else "info",
    }


def read_beat(cursor):
    """The deployment beat, from ``v_system_heartbeat``. Missing or illegal text is the default."""
    cursor.execute("SELECT beat_seconds FROM public.v_system_heartbeat")
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return DEFAULT_BEAT
    beat = _positive(row[0])
    if beat > MAX_AUTO_SECONDS:
        return DEFAULT_BEAT
    return beat
