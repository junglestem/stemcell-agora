"""Notifications' seam: raise a business event, clear it, subscribe to sites, and read the events a viewer has asked for.

Domain: Agora raises and delivers BUSINESS events only (order updated, shipped, backlogged, complete, confirmed, shipping commitment
missed, low inventory). Device and telemetry notifications belong to Canopy (owner addendum 3 on #48), so an event type outside the
business list is refused here.

Delivery follows three things, all of which must hold: reach (the viewer can read the site: `data.view` there, inheritance and the
tenant-wide read of tenant accounts included), an opt-in subscription for that site and type that is switched on, and the profile bell
(the master switch, which silences without touching the subscriptions). Subscriptions are per SITE, at the user's own level, and are
never inherited from a company or the root. Every raised or cleared event also leaves a line in the admin logs (apps.logs).
"""
from typing import NamedTuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.access import services as access
from apps.logs import services as logs
from apps.tenancy import services as tenancy

from .models import NotificationEvent, NotificationProfile, NotificationOptIn

PANEL_LIMIT = 25
TYPES = frozenset(k for k, _ in NotificationEvent.TYPES)


def record_event(tenant, node, event_type, title, *, subtitle="", description="", detail_lines=(), raised_at=None) -> NotificationEvent:
    """Raise an event for a site of the tenant. The raising module owns the wording; this only stores it."""
    if event_type not in TYPES:
        raise ValueError(f"unknown event type: {event_type!r}")
    if node.tenant_id != tenant.pk:
        raise ValueError("the node is not in the tenant")
    event = NotificationEvent.objects.create(
        tenant=tenant, node=node, event_type=event_type, title=title, subtitle=subtitle, description=description,
        detail_lines=[str(line) for line in detail_lines], raised_at=raised_at or timezone.now(),
    )
    logs.record(tenant, logs.LogEntry.NOTIFICATION, f"{event.get_event_type_display()}: {title}", node=node, subject=subtitle, at=event.raised_at,
                detail={"event": event.pk, "type": event_type})
    return event


def clear_event(event: NotificationEvent, *, at=None) -> NotificationEvent:
    """End an issue-type event's condition. Clearing twice keeps the first time; a one-off event cannot be cleared."""
    if not event.is_issue_related:
        raise ValueError("only an issue-type event is cleared")
    if event.cleared_at is None:
        event.cleared_at = at or timezone.now()
        event.save(update_fields=["cleared_at"])
        logs.record(event.tenant, logs.LogEntry.NOTIFICATION, f"Cleared: {event.get_event_type_display()}: {event.title}", node=event.node,
                    subject=event.subtitle, at=event.cleared_at, detail={"event": event.pk, "type": event.event_type, "cleared": True})
    return event


class Panel(NamedTuple):
    permitted: bool  # False when the viewer can read no site at all (the panel says events are not available for their role)
    silenced: bool  # the profile bell is off: nothing is shown, and no subscription has been touched
    subscribed: bool  # the viewer has at least one switched-on subscription
    events: list


def events_for(actor, tenant, *, limit=PANEL_LIMIT) -> Panel:
    """The viewer's events panel: newest events of the sites and types they subscribed to, while the bell is on and they can still read
    the site."""
    readable = {n.pk for n in access.readable_nodes(actor, tenant)}
    if not readable:
        return Panel(False, False, False, [])
    pairs = {(node_id, kind) for node_id, kind in _enabled(actor) if node_id in readable}
    silenced = bell_paused(actor)
    if silenced or not pairs:
        return Panel(True, silenced, bool(pairs), [])
    wanted = Q()
    for node_id, kind in pairs:
        wanted |= Q(node_id=node_id, event_type=kind)
    return Panel(True, False, True, list(NotificationEvent.objects.filter(wanted, tenant=tenant)[:limit]))


def _enabled(user):
    return NotificationOptIn.objects.filter(user=user, enabled=True).values_list("node_id", "event_type")


# --- the profile bell ------------------------------------------------------------------------------------------------------------
def bell_paused(user) -> bool:
    return NotificationProfile.objects.filter(user=user, paused=True).exists()


def set_bell(user, *, on: bool) -> bool:
    """The master switch. Off silences every notification and leaves the subscription set exactly as it is; on restores it."""
    NotificationProfile.objects.update_or_create(user=user, defaults={"paused": not on})
    return on


# --- subscriptions (the user's own) --------------------------------------------------------------------------------------------------
class SubscriptionError(ValueError):
    pass


def subscribable_sites(user, tenant) -> list:
    """The sites a person may subscribe at: active SITES they can read (a company or the root is not a site, and a subscription is
    never inherited)."""
    return [n for n in access.readable_nodes(user, tenant) if n.kind == tenancy.OrgNode.SITE]


@transaction.atomic
def set_subscription(user, node, event_type: str, *, enabled: bool) -> NotificationOptIn:
    """Opt in (or switch an existing opt-in on or off) for one site and one business event type, for yourself. Needs read access to the site."""
    if event_type not in TYPES:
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
    """Who an event reaches now: active people with that site and type switched on, the bell on, and the site still readable. For the
    delivery channel (the mail relay is separate work) and for tests."""
    out = []
    subs = NotificationOptIn.objects.filter(node=event.node, event_type=event.event_type, enabled=True, user__is_active=True).select_related("user")
    for sub in subs:
        if not bell_paused(sub.user) and access.can(sub.user, event.tenant, "data.view", event.node):
            out.append(sub.user)
    return out
