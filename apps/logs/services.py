"""The admin logs' seam: write an entry, read the last 48 hours, trim past 12 months.

Reading is gated by `logs.view` (tenant administrators, site managers for their site, the owner) evaluated at the entry's own node
(a tenant-wide entry, with no node, at the tenant root), so a site manager sees their site's lines and an administrator sees all.
There is no write path from the view and no delete path except the retention trim."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from django.utils import timezone

from apps.access import services as access
from apps.tenancy import services as tenancy

from .models import LogEntry

VIEW_HOURS = 48  # the rolling window the in-app view shows
RETENTION_MONTHS = 12  # how long entries are kept
KINDS = frozenset(k for k, _ in LogEntry.KINDS)
CAPTURE_MODE_ACTION = "capture_mode.change"


def record(tenant, kind, summary, *, node=None, subject="", actor=None, detail=None, at=None, using=None) -> LogEntry:
    """Append one entry. Call it in the transaction that makes the change it describes.

    ``using`` writes on that database alias. The collector worker passes its own login, which has no
    Agora app connection. Callers that omit it keep the routed connection.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown log kind: {kind!r}")
    if node is not None and node.tenant_id != tenant.pk:
        raise ValueError("the node is not in the tenant")
    fields = dict(
        kind=kind, summary=str(summary)[:300], subject=str(subject)[:200], actor=actor,
        actor_email=getattr(actor, "email", "") or "", detail=detail or {}, at=at or timezone.now(),
    )
    if using:
        return LogEntry.objects.using(using).create(
            tenant_id=tenant.pk, node_id=None if node is None else node.pk, **fields,
        )
    return LogEntry.objects.create(tenant=tenant, node=node, **fields)


def can_view(actor, tenant) -> bool:
    """Does the actor hold logs.view anywhere in the tenant (decides whether the Logs view exists for them)?"""
    return "logs.view" in access.permissions_anywhere(actor, tenant)


def recent(actor, tenant, *, now=None, limit=500) -> list[LogEntry]:
    """The entries of the last 48 hours the actor may read, newest first. Raises PolicyDenied when they may read none."""
    if not can_view(actor, tenant):
        raise access.PolicyDenied("no_permission", "You may not read the logs.")
    auth = access.authority(actor)
    root = tenancy.root_of(tenant)
    nodes = {n.pk: n for n in tenancy.nodes_of(tenant)}
    since = (now or timezone.now()) - timedelta(hours=VIEW_HOURS)
    allowed: dict = {}  # node id (None = tenant-wide) -> may the actor read lines about it
    out = []
    for entry in LogEntry.objects.filter(tenant=tenant, at__gte=since).select_related("actor", "node"):
        if entry.node_id not in allowed:
            allowed[entry.node_id] = "logs.view" in auth.permissions_at(nodes.get(entry.node_id, root) if entry.node_id else root)
        if allowed[entry.node_id]:
            out.append(entry)
            if len(out) >= limit:
                break
    return out


def capture_audit_entries(actor, tenant, *, limit=100):
    """Capture switches for the existing tenant Audit table, visible at their own node."""
    if not can_view(actor, tenant):
        return []
    auth = access.authority(actor)
    nodes = {node.pk: node for node in tenancy.nodes_of(tenant)}
    readable = [node_id for node_id, node in nodes.items() if "logs.view" in auth.permissions_at(node)]
    switches = LogEntry.objects.filter(
        tenant=tenant, node_id__in=readable, detail__action=CAPTURE_MODE_ACTION,
    )[:limit]
    return [
        SimpleNamespace(
            at=entry.at, action=f"{entry.summary}. {entry.detail['reason']}",
            target_email=entry.subject, actor_email=entry.actor_email or entry.detail["set_by"],
            node=nodes[entry.node_id], tenant=tenant, role="", detail=entry.detail,
        )
        for entry in switches
    ]


def retention_cutoff(now=None) -> datetime:
    """Twelve calendar months before `now`."""
    now = now or timezone.now()
    year, month = divmod(now.year * 12 + (now.month - 1) - RETENTION_MONTHS, 12)
    month += 1
    day = min(now.day, [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    return now.replace(year=year, month=month, day=day)


def trim(now=None) -> int:
    """Delete entries older than 12 months: the only deletion the database allows. Returns how many went."""
    deleted, _ = LogEntry.objects.filter(at__lt=retention_cutoff(now)).delete()
    return deleted
