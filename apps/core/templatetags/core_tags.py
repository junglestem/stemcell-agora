from datetime import timezone as dt_timezone

from django import template
from django.utils import timezone
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def utc_time(value):
    """Render an instant as `<time datetime=...Z data-local>` for viewer-local display.

    The server stores and emits UTC only. The text inside is the UTC fallback (no script, or a crawler); local-time.js
    rewrites it into the viewer's own zone in the browser, and again after every HTMX swap.
    """
    if value is None:
        return ""
    if timezone.is_naive(value):
        raise ValueError("utc_time needs a timezone-aware datetime")
    utc = value.astimezone(dt_timezone.utc)
    return format_html(
        '<time datetime="{}" data-local>{}</time>',
        utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        utc.strftime("%Y-%m-%d %H:%M UTC"),
    )
