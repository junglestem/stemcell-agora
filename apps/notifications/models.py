from django.db import models
from django.utils import timezone


class NotificationEvent(models.Model):
    """One business event Agora raised (an order shipped, a shipping commitment missed, inventory running low), for one site. Agora's
    events are business concerns; device and telemetry events are Canopy's (owner ruling on #48, Dec 9, 2026).

    The events panel reads these rows. Rows are written through `services.record_event` by whichever module raises the event, and are
    never edited or deleted, except that an issue-type event (see ISSUE_TYPES) is cleared when its condition ends."""

    ORDER_UPDATED, ORDER_SHIPPED, ORDER_BACKLOGGED = "order_updated", "order_shipped", "order_backlogged"
    ORDER_COMPLETE, ORDER_CONFIRMED = "order_complete", "order_confirmed"
    SHIPPING_COMMITMENT_MISSED, LOW_INVENTORY = "shipping_commitment_missed", "low_inventory"
    TYPES = [
        (ORDER_UPDATED, "Order updated"),
        (ORDER_SHIPPED, "Order shipped"),
        (ORDER_BACKLOGGED, "Order backlogged"),
        (ORDER_COMPLETE, "Order complete"),
        (ORDER_CONFIRMED, "Order confirmed"),
        (SHIPPING_COMMITMENT_MISSED, "Shipping commitment missed"),
        (LOW_INVENTORY, "Low inventory"),
    ]
    # Types that describe a condition that can end (raised, then cleared); the panel gives them a status pill. The rest are one-off facts.
    ISSUE_TYPES = frozenset({ORDER_BACKLOGGED, SHIPPING_COMMITMENT_MISSED, LOW_INVENTORY})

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


class NotificationProfile(models.Model):
    """A user's notification master switch: the bell in their profile. Silencing it (`paused`) holds back every notification without
    touching the subscription set, so turning it back on restores exactly what the person had chosen (a user on PTO silences
    everything and turns it back on when they return). Absent row = the bell is on. Owner addendum 2 on #48."""

    user = models.OneToOneField("accounts.User", on_delete=models.PROTECT, related_name="+")
    paused = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)


class NotificationOptIn(models.Model):
    """One opt-in: this user wants this type of business event from this site. Scoped to a SITE at the user's own level and never
    inherited (access inherits down the tree, subscriptions do not), individually switchable on and off. Nobody is subscribed to
    anything until they say so (opt-in). The rows are the person's own preference; nobody else writes them. A subscription only
    delivers while the person can still read the site: revoking access silences it without touching it."""

    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    node = models.ForeignKey("tenancy.OrgNode", on_delete=models.PROTECT, related_name="+")
    event_type = models.CharField(max_length=40, choices=NotificationEvent.TYPES)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "node", "event_type"], name="notif_optin_unique")]
