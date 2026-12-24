"""Per-user board rotation (#424): which shelf items play, and how long each one stays up.

Membership and the dwell are preferences on the viewer's own row. The shelf paints the order;
this module only keeps the set and the seconds.
"""
from .boards.models import Pin, UserPreference
from . import dashboard_templates

DEFAULT_SECONDS = 20
MAX_SECONDS = 3600
MAX_MEMBERS = 100


def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 1 or value > MAX_SECONDS:
        return None
    return value


def _id_list(value, *, integer):
    if not isinstance(value, list) or len(value) > MAX_MEMBERS:
        return None
    seen = []
    for item in value:
        if integer:
            if isinstance(item, bool) or not isinstance(item, int) or item < 1:
                return None
        elif not isinstance(item, str) or not item or len(item) > 64:
            return None
        if item not in seen:
            seen.append(item)
    return seen


def _owned_pins(user, ids):
    if not ids:
        return []
    found = set(
        Pin.objects.filter(owner_sub=str(user.pk), kind=Pin.INTEGRATION, pk__in=ids).values_list("pk", flat=True)
    )
    return [pk for pk in ids if pk in found]


def _visible_templates(user, keys):
    if not keys:
        return []
    visible = {item["id"] for item in dashboard_templates.library(user)}
    return [key for key in keys if key in visible]


def public(user, raw):
    """The rotation keys worth showing back. Unknown ids are dropped; other preferences are left alone."""
    shown = {}
    if not isinstance(raw, dict):
        return shown
    if "rotation_seconds" in raw:
        seconds = _seconds(raw.get("rotation_seconds"))
        if seconds is not None:
            shown["rotation_seconds"] = seconds
    if "rotation_pins" in raw and isinstance(raw.get("rotation_pins"), list):
        pins = [pk for pk in raw["rotation_pins"] if isinstance(pk, int) and not isinstance(pk, bool) and pk > 0]
        shown["rotation_pins"] = _owned_pins(user, pins)
    if "rotation_templates" in raw and isinstance(raw.get("rotation_templates"), list):
        keys = [key for key in raw["rotation_templates"] if isinstance(key, str) and key]
        shown["rotation_templates"] = _visible_templates(user, keys)
    return shown


def state(user):
    raw = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first() or {}
    shown = public(user, raw)
    return {
        "seconds": shown.get("rotation_seconds", DEFAULT_SECONDS),
        "pins": shown.get("rotation_pins", []),
        "templates": shown.get("rotation_templates", []),
    }


def annotate(user, pins, templates):
    """Mark each shelf row the viewer has checked into the rotation. Returns the state the page embeds."""
    current = state(user)
    pin_ids = set(current["pins"])
    template_ids = set(current["templates"])
    for row in pins:
        system = bool(row.get("system"))
        row["rotation_kind"] = "template" if system else "pin"
        row["rotating"] = row["id"] in (template_ids if system else pin_ids)
    for row in templates:
        row["rotation_kind"] = "template"
        row["rotating"] = row["id"] in template_ids
    return current


def collect(user, values, allowed):
    """Copy valid rotation keys onto `allowed`. A bad shape is an error string; a stale id is dropped."""
    if "rotation_seconds" in values:
        seconds = _seconds(values.get("rotation_seconds"))
        if seconds is None:
            return "send rotation_seconds as a whole number of seconds from 1 to 3600"
        allowed["rotation_seconds"] = seconds
    if "rotation_pins" in values:
        pins = _id_list(values.get("rotation_pins"), integer=True)
        if pins is None:
            return "send rotation_pins as a list of saved view ids"
        allowed["rotation_pins"] = _owned_pins(user, pins)
    if "rotation_templates" in values:
        keys = _id_list(values.get("rotation_templates"), integer=False)
        if keys is None:
            return "send rotation_templates as a list of template ids"
        allowed["rotation_templates"] = _visible_templates(user, keys)
    return None
