from django.db import models
from django.utils import timezone


class Grant(models.Model):
    """(user, org node, role). Direct grants only: inheritance is expanded at read time (apps.access.resolver), never stored.
    Written only by `apps.access.services` (the single policy path); a database trigger bumps the sync feed regardless, so
    even a bypass cannot make the feed lie."""

    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="grants")
    node = models.ForeignKey("tenancy.OrgNode", on_delete=models.PROTECT, related_name="grants")
    role = models.CharField(max_length=60)  # a catalog key; keys the catalog no longer defines are ignored (fail closed)
    granted_by = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "node", "role"], name="access_grant_unique")]


class AuditEntry(models.Model):
    """Append-only. One row per change made through the policy path, written in the same transaction as the change (a rolled
    back change leaves no row and a committed one always does). A database trigger refuses UPDATE, DELETE and TRUNCATE."""

    at = models.DateTimeField(default=timezone.now, db_index=True)  # UTC
    action = models.CharField(max_length=40, db_index=True)
    actor = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    actor_email = models.CharField(max_length=254, blank=True)  # snapshot: attribution survives a pseudonymized name
    target_user = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    target_email = models.CharField(max_length=254, blank=True)
    tenant = models.ForeignKey("tenancy.Tenant", null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # the tenant acted upon
    actor_tenant = models.ForeignKey("tenancy.Tenant", null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # the tenant whose authority was used: always the same as `tenant` now; rows written before stemcell-agora#21 may name a retired platform tenant (history, never rewritten)
    node = models.ForeignKey("tenancy.OrgNode", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=60, blank=True)
    module = models.CharField(max_length=40, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["tenant", "-id"], name="access_audit_tenant")]
