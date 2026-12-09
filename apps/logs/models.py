from django.db import models
from django.utils import timezone


class LogEntry(models.Model):
    """One line of the in-system log: a status change, a notification, a sign-off or a similar system event (owner ruling on #48, Dec 9, 2026).

    The log serves two purposes: real-time troubleshooting, and human auditing of the business process, so an entry says in plain
    words what happened, to what, and who did it. Entries are written through `services.record` by whichever module changes the thing;
    they are never edited. They are kept 12 months and then trimmed (`manage.py trim_logs`); a database trigger refuses any other
    deletion and any update. The in-app view is read-only and shows a rolling 48-hour window (`services.recent`); retention runs longer
    than the view."""

    STATUS_CHANGE, NOTIFICATION, SIGNOFF, SYSTEM = "status_change", "notification", "signoff", "system"
    KINDS = [(STATUS_CHANGE, "Status change"), (NOTIFICATION, "Notification"), (SIGNOFF, "Sign-off"), (SYSTEM, "System event")]

    at = models.DateTimeField(default=timezone.now, db_index=True)  # UTC
    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="+")
    node = models.ForeignKey("tenancy.OrgNode", null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # the site/company it concerns; none = tenant-wide
    kind = models.CharField(max_length=20, choices=KINDS)
    summary = models.CharField(max_length=300)  # the human-readable line
    subject = models.CharField(max_length=200, blank=True)  # what it is about: "Order SO-1042"
    actor = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # who; none = the system
    actor_email = models.CharField(max_length=254, blank=True)  # snapshot: attribution survives a pseudonymized name
    detail = models.JSONField(default=dict, blank=True)  # e.g. {"from": "confirmed", "to": "shipped"}

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["tenant", "-at"], name="logs_tenant_at")]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.summary}"
