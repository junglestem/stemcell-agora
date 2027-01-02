"""Widths for the integration E8c badges.

Each segment is as wide as every value it can show, so the columns line up
on every row. The strings live here, beside the shared markup that reserves
them. Callers do not set a width.
"""

# API verdicts the health snapshot and the uncovered-row placeholder can show.
API_CONNECTED = "Connected"
API_PARTIAL = "Partial"
API_BROKEN = "Broken"
API_BACKING_OFF = "Backing off"
API_UNKNOWN = "—"
API_STATUS_VALUES = (API_CONNECTED, API_PARTIAL, API_BROKEN, API_BACKING_OFF, API_UNKNOWN)

UPSTREAM_EMPTY_BADGE = {
    "slug": "upstream-empty", "label": "Payload", "value": "No data yet upstream", "tone": "warning",
}

# The beat tag prints ``{seconds}s (auto|manual)``. Manual is 1..86400.
# Auto is the live system heartbeat, whose editor caps at one hour, so the
# widest value is a one-day manual cadence.
CADENCE_VALUE_SIZER = "86400s (manual)"


def beat_value(seconds):
    """Seconds, as the beat tag prints them before the source."""
    return f"{int(seconds)}s"


def cadence_value(seconds, mode="auto"):
    """The cadence reading. ``auto`` rides the system heartbeat. ``manual`` is human-set."""
    source = "manual" if mode == "manual" else "auto"
    return f"{beat_value(seconds)} ({source})"


# The list prints a cadence in this segment and the detail prints a status word.
# Both reserve the same strings, so the segment has one width on every surface.
VALUE_SEGMENT_SIZERS = (*API_STATUS_VALUES, CADENCE_VALUE_SIZER)


def cadence_status_badge(status, seconds, mode="auto"):
    """The list status segment: the health tone, with the cadence and its source.

    ``seconds`` is the integration's effective cadence. ``None`` means the
    integration has no cadence, and the segment keeps the em dash. A manual
    cadence changes the cadence ink only.
    """
    tone = status.get("tone") if isinstance(status, dict) else "neutral"
    label = (status.get("label") if isinstance(status, dict) else "") or "API"
    badge = {"slug": "cadence", "label": label, "value": API_UNKNOWN, "tone": tone or "neutral"}
    if seconds is None:
        return badge
    badge["value"] = cadence_value(seconds, mode)
    badge["cadence_mode"] = "manual" if mode == "manual" else "auto"
    return badge


def value_sizers(badge):
    """Every value string a status, cadence, or beat segment can show, or nothing.

    Cadence and API status share ``VALUE_SEGMENT_SIZERS``. The beat tag
    reserves room for seconds.
    """
    if not isinstance(badge, dict):
        return ()
    slug = badge.get("slug") or ""
    label = badge.get("label") or ""
    if slug == "beat" or label == "Beat":
        return (CADENCE_VALUE_SIZER,)
    if slug in {"api", "cadence"} or label == "API":
        return VALUE_SEGMENT_SIZERS
    return ()
