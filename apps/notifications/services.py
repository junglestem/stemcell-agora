"""Notifications' seam: raise an event, clear it, subscribe to sites, and read the events a viewer may see.

Orders and inventory are the first event kinds. Integration health is recorded here too (owner ruling on #323): the panel shows it
to anyone who can read the event's org node, with no opt-in and no delivery channel. Canopy owns threshold evaluation and records the resulting episodes here.

Order and inventory delivery still needs reach (`data.view` on the site, inheritance and the tenant-wide read of tenant accounts
included) and a switched-on opt-in for that site and type. Subscriptions are per SITE, at the user's own level, and are never
inherited. Every raised or cleared event also leaves a line in the admin logs (apps.logs).
"""
from types import SimpleNamespace
from typing import NamedTuple

from django.conf import settings
from django.db import connections, transaction
from django.db.models import Q
from django.utils import timezone

from apps.access import services as access
from apps.logs import services as logs
from apps.tenancy import services as tenancy

from .models import NotificationEvent, NotificationOptIn

PANEL_LIMIT = 25
TYPES = frozenset(k for k, _ in NotificationEvent.TYPES)
# Shown for every readable node. Not an opt-in, and not a delivery channel.
AUTO_TYPES = frozenset({NotificationEvent.INTEGRATION_HEALTH, NotificationEvent.THRESHOLD_BREACH})
SUBSCRIPTION_TYPES = frozenset(k for k, _ in NotificationEvent.SUBSCRIPTION_TYPES)


def _writable_alias():
    """The Agora login. The collector worker has only the collector login, so a write from that process uses it."""
    alias = settings.AGORA_DB_ALIAS
    if alias in connections:
        engine = connections[alias].settings_dict.get("ENGINE", "")
        if engine and not engine.endswith("dummy"):
            return alias
    if "agora_collector" in connections:
        engine = connections["agora_collector"].settings_dict.get("ENGINE", "")
        if engine and not engine.endswith("dummy"):
            return "agora_collector"
    return alias


def record_event(tenant, node, event_type, title, *, subtitle="", description="", detail_lines=(), raised_at=None, using=None) -> NotificationEvent:
    """Raise an event for a site of the tenant. The raising module owns the wording; this only stores it."""
    if event_type not in TYPES:
        raise ValueError(f"unknown event type: {event_type!r}")
    if node.tenant_id != tenant.pk:
        raise ValueError("the node is not in the tenant")
    alias = using or _writable_alias()
    event = NotificationEvent.objects.using(alias).create(
        tenant_id=tenant.pk, node_id=node.pk, event_type=event_type, title=title, subtitle=subtitle, description=description,
        detail_lines=[str(line) for line in detail_lines], raised_at=raised_at or timezone.now(),
    )
    logs.record(tenant, logs.LogEntry.NOTIFICATION, f"{event.get_event_type_display()}: {title}", node=node, subject=subtitle, at=event.raised_at,
                detail={"event": event.pk, "type": event_type}, using=alias)
    return event


def clear_event(event: NotificationEvent, *, at=None) -> NotificationEvent:
    """End an issue-type event's condition. Clearing twice keeps the first time; a one-off event cannot be cleared."""
    if not event.is_issue_related:
        raise ValueError("only an issue-type event is cleared")
    if event.cleared_at is None:
        event.cleared_at = at or timezone.now()
        # The row's own connection. An implicit save asks the router, and the collector
        # process's routed alias is the inert default, which raises ImproperlyConfigured.
        alias = event._state.db or _writable_alias()
        event.save(using=alias, update_fields=["cleared_at"])
        # Ids only. Loading the tenant or the node would read tables the collector login cannot see.
        tenant = SimpleNamespace(pk=event.tenant_id)
        node = SimpleNamespace(pk=event.node_id, tenant_id=event.tenant_id)
        logs.record(tenant, logs.LogEntry.NOTIFICATION, f"Cleared: {event.get_event_type_display()}: {event.title}", node=node,
                    subject=event.subtitle, at=event.cleared_at, detail={"event": event.pk, "type": event.event_type, "cleared": True},
                    using=alias)
    return event


def sync_integration_status(tenant_id, node_id, integration_key, integration_name, status, detail_lines, *, at, using):
    """Keep one open integration-health row matched to the earned status.

    Partial and Broken stay open while that condition holds. A later poll can name a
    different error class or a different set of datasets without ending the episode:
    the open row and the time the state began stay, and the detail lines are brought
    up to date. Any other status clears the open row. The row is kept.
    ``using`` is the caller's database alias. The collector worker passes its own connection.
    """
    alias = using or _writable_alias()
    key = str(integration_key)
    lines = [str(line) for line in detail_lines]
    title = f"{integration_name} is {status}" if status in ("Partial", "Broken") else ""
    open_events = list(NotificationEvent.objects.using(alias).filter(
        tenant_id=tenant_id, event_type=NotificationEvent.INTEGRATION_HEALTH, subtitle=key, cleared_at__isnull=True,
    ))
    if status not in ("Partial", "Broken"):
        for event in open_events:
            clear_event(event, at=at)
        return None
    kept = None
    for event in open_events:
        same = str(event.node_id) == str(node_id) and event.title == title
        if same and kept is None:
            kept = event
        else:
            clear_event(event, at=at)
    if kept is None:
        tenant = SimpleNamespace(pk=tenant_id)
        node = SimpleNamespace(pk=node_id, tenant_id=tenant_id)
        return record_event(
            tenant, node, NotificationEvent.INTEGRATION_HEALTH, title, subtitle=key, detail_lines=lines, raised_at=at, using=alias,
        )
    if list(kept.detail_lines) != lines:
        kept.detail_lines = lines
        kept.save(using=alias, update_fields=["detail_lines"])
    return kept


def open_threshold_events(tenant):
    return {event.subtitle: event for event in NotificationEvent.objects.filter(
        tenant=tenant, event_type=NotificationEvent.THRESHOLD_BREACH, cleared_at__isnull=True,
    )}


def record_threshold_breach(tenant, node_id, threshold_id, title, detail):
    node = SimpleNamespace(pk=node_id, tenant_id=tenant.pk)
    return record_event(
        tenant, node, NotificationEvent.THRESHOLD_BREACH, title,
        subtitle=str(threshold_id), detail_lines=[detail],
    )


def threshold_mail_kind(event_id):
    return f"threshold_breach:{event_id}"


class Panel(NamedTuple):
    permitted: bool  # False when the viewer can read no site at all (the panel says events are not available for their role)
    subscribed: bool  # the viewer has at least one switched-on subscription
    events: list


def events_for(actor, tenant, *, limit=PANEL_LIMIT, since=None) -> Panel:
    """The viewer's events panel: newest events of the sites and types they subscribed to, while they can still read the site.

    ``since`` narrows that window (the stat strip's date selector). Absent, the panel is the recent events, as before."""
    readable = {n.pk for n in access.readable_nodes(actor, tenant)}
    if not readable:
        return Panel(False, False, [])
    pairs = {(node_id, kind) for node_id, kind in _enabled(actor) if node_id in readable and kind in SUBSCRIPTION_TYPES}
    wanted = Q()
    for node_id, kind in pairs:
        wanted |= Q(node_id=node_id, event_type=kind)
    # Integration health is shown for every node the viewer can already read. Order and inventory stay on the opt-in.
    auto = Q(node_id__in=readable, event_type__in=AUTO_TYPES)
    found = NotificationEvent.objects.filter(wanted | auto, tenant=tenant) if pairs else NotificationEvent.objects.filter(auto, tenant=tenant)
    if since is not None:
        found = found.filter(raised_at__gte=since)
    return Panel(True, bool(pairs), list(found[:limit]))


def _enabled(user):
    return NotificationOptIn.objects.filter(user=user, enabled=True).values_list("node_id", "event_type")


# --- subscriptions (the user's own) --------------------------------------------------------------------------------------------------
class SubscriptionError(ValueError):
    pass


def subscribable_sites(user, tenant) -> list:
    """The sites a person may subscribe at: active SITES they can read (a company or the root is not a site, and a subscription is
    never inherited)."""
    return [n for n in access.readable_nodes(user, tenant) if n.kind == tenancy.OrgNode.SITE]


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_subscription(user, node, event_type: str, *, enabled: bool) -> NotificationOptIn:
    """Opt in (or switch an existing opt-in on or off) for one site and one business event type, for yourself. Needs read access to the site."""
    if event_type in AUTO_TYPES:
        raise SubscriptionError("Integration health is shown for every site you can read.")
    if event_type not in SUBSCRIPTION_TYPES:
        raise SubscriptionError("That is not a business notification Agora raises.")
    node = tenancy.get_node(node.pk)
    if node is None or node.kind != tenancy.OrgNode.SITE or not node.is_active:
        raise SubscriptionError("Subscriptions are per site.")
    if not user.is_active or not access.can(user, node.tenant, "data.view", node):
        raise SubscriptionError("You can only subscribe at sites you have access to.")
    sub, _ = NotificationOptIn.objects.update_or_create(user=user, node=node, event_type=event_type, defaults={"enabled": enabled})
    return sub


def subscriptions_of(user, tenant) -> dict:
    """{(node id, event type): enabled} for the person, for the profile page."""
    return {(s.node_id, s.event_type): s.enabled for s in NotificationOptIn.objects.filter(user=user, node__tenant=tenant)}


def recipients(event: NotificationEvent) -> list:
    """Who an event reaches now: active people with that site and type switched on and the site still readable. For the
    delivery channel (the mail relay is separate work) and for tests."""
    if event.event_type in AUTO_TYPES:
        return []
    out = []
    subs = NotificationOptIn.objects.filter(node=event.node, event_type=event.event_type, enabled=True, user__is_active=True).select_related("user")
    for sub in subs:
        if access.can(sub.user, event.tenant, "data.view", event.node):
            out.append(sub.user)
    return out
