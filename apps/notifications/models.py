from django.db import models
from django.utils import timezone


class NotificationEvent(models.Model):
    """One event Agora raised for a site. Orders and inventory are the first examples, not a closed list (owner ruling on #323).
    Canopy owns threshold evaluation and records breach episodes here.

    The events panel reads these rows. Rows are written through `services.record_event` and are never deleted. An issue-type
    event (see ISSUE_TYPES) is cleared when its condition ends. While integration health stays Partial or Broken, its detail
    lines may be replaced; the time the state began does not move. Integration health is an issue type. It is shown to anyone
    who can read the site, and it is not an opt-in."""

    ORDER_UPDATED, ORDER_SHIPPED, ORDER_BACKLOGGED = "order_updated", "order_shipped", "order_backlogged"
    ORDER_COMPLETE, ORDER_CONFIRMED = "order_complete", "order_confirmed"
    SHIPPING_COMMITMENT_MISSED, LOW_INVENTORY = "shipping_commitment_missed", "low_inventory"
    INTEGRATION_HEALTH = "integration_health"
    THRESHOLD_BREACH = "threshold_breach"
    SUBSCRIPTION_TYPES = [
        (ORDER_UPDATED, "Order updated"),
        (ORDER_SHIPPED, "Order shipped"),
        (ORDER_BACKLOGGED, "Order backlogged"),
        (ORDER_COMPLETE, "Order complete"),
        (ORDER_CONFIRMED, "Order confirmed"),
        (SHIPPING_COMMITMENT_MISSED, "Shipping commitment missed"),
        (LOW_INVENTORY, "Low inventory"),
    ]
    TYPES = [*SUBSCRIPTION_TYPES, (INTEGRATION_HEALTH, "Integration health"), (THRESHOLD_BREACH, "Threshold breach")]
    # Types that describe a condition that can end (raised, then cleared); the panel gives them a status pill. The rest are one-off facts.
    ISSUE_TYPES = frozenset({ORDER_BACKLOGGED, SHIPPING_COMMITMENT_MISSED, LOW_INVENTORY, INTEGRATION_HEALTH, THRESHOLD_BREACH})

    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="+")
    node = models.ForeignKey("tenancy.OrgNode", on_delete=models.PROTECT, related_name="+")  # the site it concerns; reach follows the org tree
    event_type = models.CharField(max_length=40, choices=TYPES)
    title = models.CharField(max_length=200)
    subtitle = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    detail_lines = models.JSONField(default=list, blank=True)  # short plain-text lines, shown under the description
    raised_at = models.DateTimeField(default=timezone.now)
    cleared_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-raised_at", "-pk"]
        indexes = [models.Index(fields=["tenant", "-raised_at"], name="notif_tenant_raised")]

    def __str__(self):
        return f"{self.get_event_type_display()}: {self.title}"

    @property
    def is_issue_related(self) -> bool:
        return self.event_type in self.ISSUE_TYPES

    @property
    def is_cleared(self) -> bool:
        return self.cleared_at is not None

    @property
    def status_label(self) -> str:
        return ("Cleared" if self.is_cleared else "Open") if self.is_issue_related else ""

    @property
    def status_class(self) -> str:
        return "badge-ok" if self.is_cleared else "badge-danger"


class NotificationOptIn(models.Model):
    """One opt-in: this user wants this type of business event from this site. Scoped to a SITE at the user's own level and never
    inherited (access inherits down the tree, subscriptions do not), individually switchable on and off. Nobody is subscribed to
    anything until they say so (opt-in). The rows are the person's own preference; nobody else writes them. A subscription only
    delivers while the person can still read the site: revoking access silences it without touching it."""

    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    node = models.ForeignKey("tenancy.OrgNode", on_delete=models.PROTECT, related_name="+")
    event_type = models.CharField(max_length=40, choices=NotificationEvent.SUBSCRIPTION_TYPES)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "node", "event_type"], name="notif_optin_unique")]
