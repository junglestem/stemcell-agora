from datetime import datetime, timezone as dt_timezone

from django import template
from django.utils import dateformat, timezone
from django.utils.html import format_html

from apps.core.badges import value_sizers

from apps.core.wiki_provenance import wiki_stamp

register = template.Library()
register.simple_tag(wiki_stamp)


@register.filter
def badge_value_sizers(badge):
    """The value strings the shared badge reserves width for."""
    return value_sizers(badge)


@register.simple_tag
def utc_time(value, option=False):
    """Emit an ISO value and a human fallback for the shared browser formatter."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            raise ValueError("utc_time needs a timezone-aware datetime")
        value = value.astimezone(dt_timezone.utc)
        iso = value.isoformat(timespec="seconds").replace("+00:00", "Z")
    else:
        iso = value.isoformat()
    fallback = calendar_fallback(value)
    if option:
        return format_html('data-local="{}" data-local-fallback="{}"', iso, fallback)
    return format_html('<time datetime="{}" data-local>{}</time>', iso, fallback)


@register.filter
def calendar_fallback(value):
    if isinstance(value, datetime):
        value = value.astimezone(dt_timezone.utc)
        return dateformat.format(value, "M j, Y, g:i A") + " UTC"
    return dateformat.format(value, "M j, Y")



@register.simple_tag(takes_context=True)
def take_removal_undo(context):
    session = getattr(context.get("request"), "session", None)
    return session.pop("removal_undo", None) if session is not None else None
