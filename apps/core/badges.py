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

# The beat tag (#349) prints ``{seconds}s``. A manual pin is 1..86400. Auto is
# 1×, 2×, 3×, or 10× the deployment beat, and that beat is at most one day,
# so the widest value is 10 × 86400 seconds.
BEAT_MAX_SECONDS = 10 * 24 * 3600


def beat_value(seconds):
    """The beat tag's value text."""
    return f"{int(seconds)}s"


def value_sizers(badge):
    """Every value string a status or beat segment can show, or nothing."""
    if not isinstance(badge, dict):
        return ()
    slug = badge.get("slug") or ""
    label = badge.get("label") or ""
    if slug == "api" or label == "API":
        return API_STATUS_VALUES
    if slug == "beat" or label == "Beat":
        return (beat_value(BEAT_MAX_SECONDS),)
    return ()
