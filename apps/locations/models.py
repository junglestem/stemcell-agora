"""ONE location model; Agora is the system of record (ruling 2 and the filed direction on jstem-devops #53).

A production site is a location *type* and nothing more: there is no gateway, workflow, scale, printer or constraint column here
and none belongs here. Whatever attaches to a site (rules, workflows, gateway bindings) is a downstream association that arrives
with a later tier and does not change this entity. Locations are never deleted: they are archived.

Operating sites (production_site, facility) are linked 1:1 to an org node, which is the RBAC scope, and are created together with
it in one transaction. Customer sites are plain locations with no node (a corporate grant must not fan out over thousands of
ship-to addresses).
"""
import uuid

from django.db import models
from django.db.models import Q


class Location(models.Model):
    PRODUCTION_SITE, FACILITY, CUSTOMER_SITE = "production_site", "facility", "customer_site"
    KINDS = [(PRODUCTION_SITE, "Production site"), (FACILITY, "Facility"), (CUSTOMER_SITE, "Customer site")]
    OPERATING_KINDS = (PRODUCTION_SITE, FACILITY)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # stable: Canopy binds gateways to it
    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="locations")
    node = models.OneToOneField("tenancy.OrgNode", null=True, blank=True, on_delete=models.PROTECT, related_name="location")
    kind = models.CharField(max_length=20, choices=KINDS)
    name = models.CharField(max_length=200)
    address_line1 = models.CharField(max_length=200)
    address_line2 = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100)
    region = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=2)  # ISO 3166-1 alpha-2, uppercase
    timezone = models.CharField(max_length=64)  # IANA name; UTC is stored, this only decides display
    contacts = models.JSONField(default=list, blank=True)  # [{"name","email","phone","role"}]: shipping contacts
    external_refs = models.JSONField(default=dict, blank=True)  # {"invoicing": "C-1042"}: references, never accounting data
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(kind="customer_site", node__isnull=True) | (~Q(kind="customer_site") & Q(node__isnull=False))),
                name="locations_node_iff_operating_site",
            ),
            models.CheckConstraint(
                condition=~Q(name="") & ~Q(address_line1="") & ~Q(city="") & ~Q(timezone="") & Q(country__regex=r"^[A-Z]{2}$"),
                name="locations_complete_address",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "kind"], name="locations_tenant_kind")]

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Locations are archived, never deleted.", {self})
