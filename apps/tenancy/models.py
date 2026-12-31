"""Tenants and their org trees.

A stack serves one client (ruling 1), but the tenant entity stays: membership and the delegation boundary hang off it. The
tenant owner is the top in-app authority; there is no tenant above it. Nothing here is ever deleted: tenants and sites are
retired (`is_active`).
"""
import uuid

from django.db import models
from django.db.models import Q


class Tenant(models.Model):
    plain_label = "Organization"
    plain_description = "The organization that uses this deployment."
    field_documentation = {
        "name": {"plain_description": "The organization’s display name."},
        "theme": {"plain_description": "The default appearance for the organization."},
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    smart_board_deleted_version = models.PositiveIntegerField(db_default=0)
    # The tenant owner's theme. Offer list and fallback: apps.core.themes. Not a per-user preference.
    theme = models.CharField(max_length=32, default="junglestem", db_default="junglestem")

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Tenants are retired, never deleted.", {self})


class OrgNode(models.Model):
    """A node of the org tree (owner permissions model, stemcell-agora#48). Three kinds, three levels:

        corporate   the tenant company: the root, a special case of a company. Its direct site children are TENANT sites.
        company     a client company, directly under the root. Its site children are CLIENT sites.
        site        a place. A site under the root is a tenant site (produces and holds inventory, receives no shipments); a
                    site under a company is a client site (only receives). The side is the shape of the tree, never a flag.

    The shape is enforced in the service layer and by a database trigger; the schema itself allows any depth, so relaxing
    the rule later needs no migration. Nodes never move and never change kind."""

    plain_label = "Organization unit"
    plain_description = "A company or site in the organization."
    field_documentation = {
        "tenant": {"plain_description": "Every company or site belongs to an organization."},
        "parent": {"plain_description": "A company or site can sit under another organization unit."},
    }

    CORPORATE, COMPANY, SITE = "corporate", "company", "site"
    KINDS = [(CORPORATE, "Tenant company"), (COMPANY, "Client company"), (SITE, "Site")]
    # The four classes a node falls into (`tenancy.node_class`): the scoping vocabulary of the catalog's placements.
    ROOT, CLIENT_COMPANY, TENANT_SITE, CLIENT_SITE = "root", "company", "tenant_site", "client_site"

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
                condition=Q(kind="corporate", parent__isnull=True) | (Q(kind__in=["company", "site"]) & Q(parent__isnull=False)),
                name="tenancy_kind_matches_parent",
            ),
            models.UniqueConstraint(fields=["tenant"], condition=Q(parent__isnull=True), name="tenancy_one_root_per_tenant"),
            models.UniqueConstraint(fields=["tenant", "name"], name="tenancy_node_name_unique_in_tenant"),
        ]

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Org nodes are retired, never deleted.", {self})


class TenantSettingVersion(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    key = models.SlugField(max_length=64)
    version = models.PositiveIntegerField()
    text = models.TextField()
    edited_by = models.UUIDField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "key", "version"], name="tenancy_setting_version_unique"),
        ]
