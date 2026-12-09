"""Notifications' seam: raise a business event, clear it, and read the events a viewer may see.

Reach follows access: a viewer sees the events of the sites where they hold a use role (a role that is not identity-class), and of
the sites below. Administration does not imply use (docs/rbac.md), so a tenant owner or administrator with no use role sees none.
Per-site opt-in subscriptions and the profile bell (owner addenda to #48) are not built yet; until they are, reach is the only filter.
"""
from django.utils import timezone

from apps.access import services as access

from .models import NotificationEvent

PANEL_LIMIT = 25
TYPES = frozenset(k for k, _ in NotificationEvent.TYPES)


def record_event(tenant, node, event_type, title, *, subtitle="", description="", detail_lines=(), raised_at=None) -> NotificationEvent:
    """Raise an event for a site of the tenant. The raising module owns the wording; this only stores it."""
    if event_type not in TYPES:
        raise ValueError(f"unknown event type: {event_type!r}")
    if node.tenant_id != tenant.pk:
        raise ValueError("the node is not in the tenant")
    return NotificationEvent.objects.create(
        tenant=tenant, node=node, event_type=event_type, title=title, subtitle=subtitle, description=description,
        detail_lines=[str(line) for line in detail_lines], raised_at=raised_at or timezone.now(),
    )


def clear_event(event: NotificationEvent, *, at=None) -> NotificationEvent:
    """End an issue-type event's condition. Clearing twice keeps the first time; a one-off event cannot be cleared."""
    if not event.is_issue_related:
        raise ValueError("only an issue-type event is cleared")
    if event.cleared_at is None:
        event.cleared_at = at or timezone.now()
        event.save(update_fields=["cleared_at"])
    return event


def events_for(actor, tenant, *, limit=PANEL_LIMIT) -> tuple[bool, list[NotificationEvent]]:
    """(permitted, newest events) for the viewer in the tenant. `permitted` is False when they hold no use role anywhere in it."""
    node_ids = [n.pk for n in access.use_nodes(actor, tenant)]
    if not node_ids:
        return False, []
    return True, list(NotificationEvent.objects.filter(tenant=tenant, node_id__in=node_ids)[:limit])
