from datetime import datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.decorators.vary import vary_on_headers

from apps.commondata.services import integration_labels
from apps.console import services as console
from apps.core.stat_table import count_label, sort_state
from apps.outbox import services as outbox
from apps.tenancy import services as tenancy

from . import services

# The ghost date selector. "All" is the resting value: the panel stays the recent
# subscribed events (Canopy's window). The other choices narrow that window.
RANGES = (("all", "All"), ("today", "Today"), ("7d", "Last 7 days"), ("30d", "Last 30 days"))
EVENT_COLUMNS = (
    ("type", "Type", "asc"),
    ("title", "Event", "asc"),
    ("status", "Status", "asc"),
    ("raised", "Raised", "desc"),
    ("cleared", "Cleared", "desc"),
)


def _range_start(choice):
    """Start of the selected window. The deployment clock is UTC, so Today is that calendar day."""
    now = timezone.now()
    if choice == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if choice == "7d":
        return now - timedelta(days=7)
    if choice == "30d":
        return now - timedelta(days=30)
    return None


def _ordered(events, key, direction):
    reverse = direction == "desc"

    def value(event):
        if key == "title":
            return event.title.lower()
        if key == "type":
            return event.get_event_type_display().lower()
        if key == "status":
            return event.status_label.lower()
        if key == "cleared":
            return event.cleared_at or timezone.make_aware(datetime.min)
        return event.raised_at

    return sorted(events, key=value, reverse=reverse)


def _event_table(request, panel, events):
    columns, key, direction = sort_state(request, EVENT_COLUMNS, default="raised", default_dir="desc")
    if not panel.permitted:
        empty = {
            "icon": "flag",
            "heading": "Events unavailable",
            "body": "Business events are not available for this role.",
        }
        shown = []
    elif not events and not panel.subscribed:
        empty = {
            "icon": "bell",
            "heading": "No site subscriptions.",
            "body": "Order and inventory events follow your site opt-ins.",
        }
        shown = []
    elif not events:
        empty = {
            "icon": "flag",
            "heading": "No recent events",
            "body": "Subscribed events from this date range show up here.",
        }
        shown = []
    else:
        empty = None
        shown = _ordered(events, key, direction)
    choice = request.GET.get("range") or "all"
    if choice not in {value for value, _label in RANGES}:
        choice = "all"
    return {
        "section_title": "Events",
        "section_info": (
            "Order and inventory events follow your site opt-ins. "
            "Integration health events are shown for every site you can read. Threshold breaches follow the same site access."
        ),
        "stats": [
            {"icon": "flag", "label": "Events", "value": len(shown)},
            {"icon": "warning", "label": "Open", "value": sum(1 for event in shown if event.is_issue_related and not event.is_cleared)},
            {"icon": "positive", "label": "Cleared", "value": sum(1 for event in shown if event.is_cleared)},
        ],
        "count_label": count_label(len(shown), "Event"),
        "columns": columns,
        "rows_template": "notifications/_event_rows.html",
        "empty": empty,
        "ranges": [{"value": value, "label": label} for value, label in RANGES],
        "range_value": choice,
        "range_id": "event-range",
        "preserve": [{"name": name, "value": value} for name, value in request.GET.items() if name != "range"],
    }, shown


def _events_context(request):
    tenant = tenancy.deployment_tenant()
    choice = request.GET.get("range") or "all"
    if choice not in {value for value, _label in RANGES}:
        choice = "all"
    panel = services.events_for(request.user, tenant, since=_range_start(choice)) if tenant else services.Panel(False, False, [])
    health_titles = []
    for event in panel.events:
        if event.event_type == services.NotificationEvent.INTEGRATION_HEALTH:
            name, separator, status = event.title.rpartition(" is ")
            if separator and status in {"Partial", "Broken"}:
                health_titles.append((event, name, status))
    labels = integration_labels({event.subtitle: name for event, name, _ in health_titles})
    for event, _, status in health_titles:
        event.title = f"{labels[event.subtitle]} is {status}"
    threshold_events = {
        services.threshold_mail_kind(event.pk): event for event in panel.events
        if event.event_type == services.NotificationEvent.THRESHOLD_BREACH
    }
    deliveries = outbox.delivery_counts(threshold_events)
    for kind, event in threshold_events.items():
        event.subtitle = ""
        counts = deliveries.get(kind)
        if counts:
            status = ", ".join(f"{count} {label}" for label, count in counts.items() if count)
            event.detail_lines = [*event.detail_lines, f"Email delivery: {status}"]
        else:
            event.detail_lines = [*event.detail_lines, "No email deliveries queued"]
    event_table, shown = _event_table(request, panel, panel.events)
    query = request.GET.urlencode()
    refresh = reverse("notifications:events_refresh")
    event_table["refresh_url"] = f"{refresh}?{query}" if query else refresh
    return {
        "permitted": panel.permitted, "subscribed": panel.subscribed, "events": shown, "event_table": event_table,
    }


@never_cache
@login_required
@require_safe
@vary_on_headers("HX-Request", "X-ABOS-Section")
def events(request):
    return console.render_section(request, "notifications/events.html", "notifications/_events_section.html", {
        "poll": False, **_events_context(request),
    })


@never_cache
@login_required
@require_safe
def events_refresh(request):
    """The event table and its counts. The page polls this; a navigation load stays on events."""
    response = render(request, "notifications/_events_refresh.html", {"poll": True, **_events_context(request)})
    response.headers["X-ABOS-Section-Scope"] = console.section_scope(request)
    return response


@never_cache
@login_required
@require_POST
def save_subscriptions(request):
    """POST-only opt-in for the signed-in person. The hard-coded settings grid no longer calls this.
    Existing rows still decide which business events the panel shows."""
    tenant = tenancy.deployment_tenant()
    if tenant:
        sites = services.subscribable_sites(request.user, tenant)
        current = services.subscriptions_of(request.user, tenant)
        wanted_values = set(request.POST.getlist("sub"))
        try:
            for node in sites:
                for key, _label in services.NotificationEvent.SUBSCRIPTION_TYPES:
                    wanted = f"{node.pk}:{key}" in wanted_values
                    if wanted != current.get((node.pk, key), False):
                        services.set_subscription(request.user, node, key, enabled=wanted)
        except services.SubscriptionError as exc:
            return HttpResponse(str(exc), status=400)
    return redirect("accounts:account_profile_view")
