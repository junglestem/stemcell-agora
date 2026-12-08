"""Tenants and their org trees.

A stack holds one customer tenant plus jungleSTEM staff (ruling 1), but the tenant entity stays: membership, the
delegation boundary and the platform tenant (platform authority is ordinary grants inside a reserved tenant, never a
boolean on the user) all hang off it. Nothing here is ever deleted: tenants and sites are retired (`is_active`).
"""
import uuid

from django.db import models
from django.db.models import Q


class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=200)
    is_platform = models.BooleanField(default=False)  # the one reserved jungleSTEM tenant
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["is_platform"], condition=Q(is_platform=True), name="tenancy_one_platform_tenant"),
        ]

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Tenants are retired, never deleted.", {self})


class OrgNode(models.Model):
    """A node of the org tree: a corporate root with site children. Two levels are enforced in the service layer and by a
    database trigger (parent must be the tenant's corporate root); the schema itself allows any depth, so relaxing the
    rule later needs no migration."""

    CORPORATE, SITE = "corporate", "site"
    KINDS = [(CORPORATE, "Corporate"), (SITE, "Site")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="nodes")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    kind = models.CharField(max_length=10, choices=KINDS)
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="corporate", parent__isnull=True) | Q(kind="site", parent__isnull=False),
                name="tenancy_kind_matches_parent",
            ),
            models.UniqueConstraint(fields=["tenant"], condition=Q(parent__isnull=True), name="tenancy_one_root_per_tenant"),
            models.UniqueConstraint(fields=["tenant", "name"], name="tenancy_node_name_unique_in_tenant"),
        ]

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Org nodes are retired, never deleted.", {self})
