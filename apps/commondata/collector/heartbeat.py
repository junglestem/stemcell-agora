"""The deployment's capture clock.

One beat, in seconds, is the grid every automatic cadence lands on. The ladder is
1×, 2×, 3×, and 10× that beat (300s, 600s, 900s, 3000s at the default). Auto only
moves along those rungs. A manual pin is the owner's seconds, including a value
shorter than the beat, and it is not rewritten when the beat changes.

Comparisons use UTC epoch boundaries. Local time is a display concern.
"""
from datetime import datetime, timedelta, timezone

DEFAULT_BEAT = 300
RUNGS = (1, 2, 3, 10)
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


def require_seconds(value):
    """A whole number of seconds from 1 through one day, or ``ValueError``."""
    text = str(value).strip()
    if not text.isdecimal() or len(text) > 5:
        raise ValueError
    number = int(text)
    if number < 1 or number > MAX_SECONDS:
        raise ValueError
    return number


def parse_beat(text):
    """The stored beat, or the default when the text is not a legal seconds value."""
    try:
        return require_seconds(text)
    except ValueError:
        return DEFAULT_BEAT


def migrated_cadence(seconds, beat=DEFAULT_BEAT):
    """Ceil an existing seconds value onto the ladder. Never below one beat, never above 10×."""
    beat = _positive(beat)
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        seconds = 0
    for rung in RUNGS:
        if seconds <= rung * beat:
            return rung * beat, beat
    return RUNGS[-1] * beat, beat


def rung_index(seconds, aligned_beat):
    """The ladder step ``seconds`` occupied when it was aligned to ``aligned_beat``."""
    beat = _positive(aligned_beat)
    try:
        ratio = int(seconds) / beat
    except (TypeError, ValueError):
        ratio = 1
    for index, rung in enumerate(RUNGS):
        if ratio <= rung:
            return index
    return len(RUNGS) - 1


def effective_cadence(mode, cadence_seconds, aligned_beat_seconds, beat):
    """Seconds until the next ordinary poll. Manual is the pin. Auto is the rung on the current beat."""
    beat = _positive(beat)
    if mode == "manual":
        try:
            seconds = int(cadence_seconds)
        except (TypeError, ValueError):
            seconds = beat
        return max(1, min(seconds, MAX_SECONDS))
    index = rung_index(cadence_seconds, aligned_beat_seconds)
    return RUNGS[index] * beat


def step_cadence(mode, cadence_seconds, aligned_beat_seconds, beat, direction):
    """One ladder step, expressed on the current beat.

    ``direction`` 1 backs off, -1 returns toward the beat, and 0 re-expresses the
    current rung. A manual pin is returned unchanged. The pair is
    ``(cadence_seconds, aligned_beat_seconds)`` to store when the rung changes.
    """
    beat = _positive(beat)
    if mode == "manual":
        return int(cadence_seconds), int(aligned_beat_seconds)
    index = rung_index(cadence_seconds, aligned_beat_seconds)
    index = max(0, min(len(RUNGS) - 1, index + int(direction)))
    return RUNGS[index] * beat, beat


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

    ``cadence`` is a later beat: an ordinary back-off, counted from ``anchor``.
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
# A yes is the open mark when the ask is at most this many seconds early or late.
FIRST_WAIT = 5
TOLERANCE = 5


def ask(moment, beat, *, due=None, mode="auto", cadence=None, partial=False, spent=False):
    """``(yes, seconds_until_fire, mark)`` for one integration at ``moment``.

    The worker asks. This function is the answer. It does not sleep and it does
    not store a deadline. ``yes`` is true when ``moment`` is within
    ±``TOLERANCE`` seconds of ``mark``. ``seconds_until_fire`` is how long the
    worker sleeps before it asks again: the next mark when this one is a yes or
    already spent, otherwise the upcoming mark. A manual pin and a partial
    retry use their own due time as the mark. An automatic row uses the beat.
    """
    moment = _aware(moment)
    beat = _positive(beat)
    if (mode or "auto") == "manual" or partial:
        step = cadence if cadence is not None else beat
        return _ask_own(moment, due, step, spent)
    return _ask_auto(moment, beat, due=due, cadence=cadence, spent=spent)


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
    mark = _aware(due).replace(microsecond=0)
    nxt = mark + timedelta(seconds=step)
    if _within(moment, mark) and not spent:
        return True, _gap(moment, nxt), mark
    if moment < mark - timedelta(seconds=TOLERANCE):
        return False, _gap(moment, mark), mark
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
    stored = _aware(due).replace(microsecond=0)
    if _within(moment, stored) and not spent:
        return True, _gap(moment, next_auto_due(stored, step, beat)), stored
    live = _open_mark(moment, beat)
    if (
        live is not None and live > stored and not spent
        and (live - stored).total_seconds() > TOLERANCE
    ):
        return True, _gap(moment, next_auto_due(live, step, beat)), live
    if moment < stored - timedelta(seconds=TOLERANCE):
        return False, _gap(moment, stored), stored
    following = next_auto_due(stored, step, beat)
    while moment > following + timedelta(seconds=TOLERANCE):
        following = next_auto_due(following, step, beat)
    if _within(moment, following) and not spent:
        return True, _gap(moment, next_auto_due(following, step, beat)), following
    return False, _gap(moment, following), following


def floor_due(anchor, cadence, hint, beat):
    """The first beat at or after a positive server deadline.

    Ordinary scheduling keeps the back-off rung and does not come through here.
    A positive hint is the server's own wait, counted from ``anchor``, even when
    that wait is shorter than the cadence. The hint is never shortened. Snapping
    only moves the due time later. A non-positive hint keeps the cadence.
    The instant is the keeper's boundary for that reset.
    """
    anchor = _aware(anchor)
    hint = int(hint)
    wait = hint if hint > 0 else int(cadence)
    return beat_at(anchor, beat, earliest=anchor + timedelta(seconds=wait))


def beat_badge(mode, seconds):
    """E8c two-segment badge. Auto uses info. A manual pin uses warning and shows its seconds."""
    return {
        "slug": "beat",
        "label": "Beat",
        "value": f"{int(seconds)}s",
        "tone": "warning" if mode == "manual" else "info",
    }


def read_beat(cursor):
    """The deployment beat, from ``v_system_heartbeat``. Missing or illegal text is the default."""
    cursor.execute("SELECT beat_seconds FROM public.v_system_heartbeat")
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return DEFAULT_BEAT
    beat = _positive(row[0])
    if beat > MAX_SECONDS:
        return DEFAULT_BEAT
    return beat
