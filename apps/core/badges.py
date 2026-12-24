"""Widths for the integration E8c badges.

Each segment is as wide as every value it can show, so the columns line up
on every row. The strings live here, beside the shared markup that reserves
them. Callers do not set a width.
"""

# API verdicts the health snapshot and the uncovered-row placeholder can show.
API_CONNECTED = "Connected"
API_PARTIAL = "Partial"
API_BROKEN = "Broken"
API_UNKNOWN = "—"
API_STATUS_VALUES = (API_CONNECTED, API_PARTIAL, API_BROKEN, API_UNKNOWN)

BEAT_WAITING = "Waiting"

# The beat tag (#349) prints ``{seconds}s``. A manual pin is 1..86400. Auto is
# 1×, 2×, 3×, or 10× the deployment beat, and that beat is at most one day,
# so the widest value is 10 × 86400 seconds.
BEAT_MAX_SECONDS = 10 * 24 * 3600


def beat_value(seconds):
    """The beat tag's value text."""
    return f"{int(seconds)}s"


# The list prints a cadence in this segment and the detail prints a status word.
# Both reserve the same strings, so the segment has one width on every surface.
VALUE_SEGMENT_SIZERS = (*API_STATUS_VALUES, beat_value(BEAT_MAX_SECONDS), BEAT_WAITING)


def cadence_status_badge(status, seconds, mode="auto", *, server_wait=False):
    """The list status segment: the health tone, with the cadence as its text.

    ``seconds`` is the integration's effective cadence. ``None`` means the
    integration has no cadence, and the segment keeps the em dash. A manual
    pin changes the cadence ink only. A server wait shows the warning pair.
    """
    tone = status.get("tone") if isinstance(status, dict) else "neutral"
    label = (status.get("label") if isinstance(status, dict) else "") or "API"
    badge = {"slug": "cadence", "label": label, "value": API_UNKNOWN, "tone": tone or "neutral"}
    if server_wait:
        return {**badge, "value": BEAT_WAITING, "tone": "warning"}
    if seconds is None:
        return badge
    badge["value"] = beat_value(seconds)
    badge["cadence_mode"] = "manual" if mode == "manual" else "auto"
    return badge


def value_sizers(badge):
    """Every value string a status, cadence, or beat segment can show, or nothing.

    Cadence and API status share ``VALUE_SEGMENT_SIZERS``. The beat tag
    reserves room for seconds and the wait label.
    """
    if not isinstance(badge, dict):
        return ()
    slug = badge.get("slug") or ""
    label = badge.get("label") or ""
    if slug == "beat" or label == "Beat":
        return (beat_value(BEAT_MAX_SECONDS), BEAT_WAITING)
    if slug in {"api", "cadence"} or label == "API":
        return VALUE_SEGMENT_SIZERS
    return ()
