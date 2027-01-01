"""Locations' seam. Every write is authorized through `apps.access.services` (permissions come from the central role catalog)
and leaves an audit entry in the same transaction. A site is created with its org node in one call, so the two cannot drift.

Locations are business data, so they follow the model's verbs (stemcell-agora#48): read = data.view, edit = data.update, create =
data.create, archive = data.delete, each at the location's own node (a tenant site manager edits only their site; the tenant
administrators' root grant covers every site, client sites included). Shaping the tenant's OWN org tree (creating and retiring tenant
sites) stays the owner's `identity.sites.manage`. Client companies and their sites are the administrators' business data.

The site-kind rules (tenant sites produce and hold inventory and never receive shipments; client sites only receive; production
sources and every product, order and shipment association are tenant sites only) are the `require_*` and listing functions below:
anything that associates a site goes through them, so the rule is held in one place."""
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.access import services as access
from apps.tenancy import services as tenancy

from .models import Location

OrgNode, Tenant = tenancy.OrgNode, tenancy.Tenant  # type names only
SITE_KIND_CHOICES = [(Location.PRODUCTION_SITE, "Production site"), (Location.FACILITY, "Facility")]  # a TENANT site's kind

def timezone_names() -> list[str]:
    """The IANA zone names a site's timezone is chosen from (a dropdown, not free text): the region zones plus UTC, sorted."""
    from zoneinfo import available_timezones

    return sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "posix/", "right/"))) + ["UTC"]


ADDRESS_FIELDS = ("name", "address_line1", "address_line2", "city", "region", "postal_code", "country", "timezone", "contacts", "external_refs")
CONTACT_KEYS = ("name", "email", "phone", "role")


class LocationError(ValueError):
    """Invalid location data. `errors` maps field name to message (shown beside the field)."""

    def __init__(self, errors: dict):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def _text(value, field, *, required, limit):
    value = (value or "").strip() if isinstance(value, str) or value is None else str(value).strip()
    if required and not value:
        raise LocationError({field: "Required."})
    if len(value) > limit:
        raise LocationError({field: f"At most {limit} characters."})
    return value


def clean(data: dict) -> dict:
    """Normalize and validate the location facts. Raises LocationError."""
    errors, out = {}, {}
    rules = {"name": (True, 200), "address_line1": (True, 200), "address_line2": (False, 200), "city": (True, 100),
             "region": (False, 100), "postal_code": (False, 20)}
    for field, (required, limit) in rules.items():
        if field in data:
            try:
                out[field] = _text(data[field], field, required=required, limit=limit)
            except LocationError as exc:
                errors.update(exc.errors)
    if "country" in data:
        country = (data["country"] or "").strip().upper()
        if len(country) != 2 or not country.isalpha():
            errors["country"] = "Use a two-letter country code (for example US)."
        out["country"] = country
    if "timezone" in data:
        name = (data["timezone"] or "").strip()
        try:
            if not name or len(name) > 64:
                raise ValueError
            ZoneInfo(name)
        except (ValueError, OSError, KeyError):
            errors["timezone"] = "Use an IANA time zone name (for example America/Denver)."
        out["timezone"] = name
    if "contacts" in data:
        contacts = data["contacts"] or []
        if not isinstance(contacts, list) or len(contacts) > 20 or not all(isinstance(c, dict) for c in contacts):
            errors["contacts"] = "A list of up to 20 contacts."
        else:
            out["contacts"] = [{k: str(c.get(k, "")).strip()[:200] for k in CONTACT_KEYS} for c in contacts]
    if "external_refs" in data:
        refs = data["external_refs"] or {}
        if not isinstance(refs, dict) or len(refs) > 20 or not all(isinstance(k, str) and 0 < len(k) <= 40 for k in refs):
            errors["external_refs"] = "Up to 20 references with short names."
        else:
            out["external_refs"] = {k: str(v).strip()[:200] for k, v in refs.items()}
    if errors:
        raise LocationError(errors)
    return out


def _snapshot(loc: Location) -> dict:
    return {f: getattr(loc, f) for f in ("kind", "name", "address_line1", "address_line2", "city", "region", "postal_code", "country", "timezone", "contacts", "external_refs")} | {
        "archived": loc.archived_at is not None
    }


def _node_for(loc: Location) -> OrgNode:
    return loc.node if loc.node_id else tenancy.root_of(loc.tenant)


# --- reads ----------------------------------------------------------------------------------------------------------------
def location_row(location_id) -> Location | None:
    """The location row with no permission check. The caller authorizes before using it."""
    return Location.objects.select_related("tenant", "node").filter(pk=location_id).first()


def location_rows() -> list[Location]:
    """Every location, with no permission check. The caller authorizes before using the rows."""
    return list(Location.objects.select_related("tenant", "node").order_by("name"))


def get_location(actor, location_id) -> Location | None:
    loc = Location.objects.select_related("tenant", "node__parent").filter(pk=location_id).first()
    if loc is None:
        return None
    return loc if "data.view" in access.authority(actor).permissions_at(_node_for(loc)) else None


def list_locations(actor, tenant: Tenant, *, include_archived: bool = False) -> list[Location]:
    """The tenant's locations the actor may view: operating sites by their node, customer sites by the tenant root."""
    auth = access.authority(actor)
    qs = Location.objects.filter(tenant=tenant).select_related("node__parent", "tenant").order_by("kind", "name")
    if not include_archived:
        qs = qs.filter(archived_at__isnull=True)
    return [loc for loc in qs if "data.view" in auth.permissions_at(_node_for(loc))]


def get_site(actor, location_id) -> Location | None:
    """A site's location, for whoever may retire it: a tenant site by whoever shapes the org tree (identity.sites.manage at the tenant
    root), a client site by whoever may delete there (data.delete at its node)."""
    loc = Location.objects.select_related("tenant", "node__parent").filter(pk=location_id, node__isnull=False).first()
    if loc is None:
        return None
    return loc if access.authority(actor).has_permission(_node_for(loc) if loc.is_client_site else tenancy.root_of(loc.tenant), _retire_permission(loc)) else None


def _retire_permission(loc: Location) -> str:
    return "identity.sites.manage" if loc.kind in Location.OPERATING_KINDS else "data.delete"


def can_manage(actor, loc: Location) -> bool:
    return "data.update" in access.authority(actor).permissions_at(_node_for(loc))


# --- site-kind rules ------------------------------------------------------------------------------------------------------------
def production_sources(actor, tenant: Tenant) -> list[Location]:
    """The sites a dropdown may offer as a production source or as the site a product, order or shipment is associated with: tenant
    sites only, active, and only those the actor may read. Client sites never appear."""
    return [loc for loc in list_locations(actor, tenant) if loc.is_tenant_site]


def receiving_locations(actor, tenant: Tenant) -> list[Location]:
    """The places a shipment may be addressed to: client sites (and legacy customer ship-to addresses). Never a tenant site."""
    return [loc for loc in list_locations(actor, tenant) if loc.receives_shipments]


def require_association_site(loc: Location) -> Location:
    """A production source, and every product, order or shipment association, is a tenant site. Raises LocationError."""
    if not loc.is_tenant_site or loc.archived_at is not None:
        raise LocationError({"location": "Production sources and product, order and shipment associations are active tenant sites only."})
    return loc


def require_receiving_site(loc: Location) -> Location:
    """A shipment is received by a client site, never by a tenant site (tenant sites produce and hold inventory). Raises LocationError."""
    if not loc.receives_shipments or loc.archived_at is not None:
        raise LocationError({"location": "Shipments are received by active client sites only; tenant sites do not receive shipments."})
    return loc


def location_of_node(node_id):
    return Location.objects.filter(node_id=node_id).first()


# --- writes ---------------------------------------------------------------------------------------------------------------
@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_site(actor, tenant: Tenant, kind: str, **fields) -> Location:
    """A new operating site, its org node and its location, in one transaction. Authority: identity.sites.manage at the tenant's corporate node."""
    if kind not in Location.OPERATING_KINDS:
        raise LocationError({"kind": "A site is a production site or a facility."})
    root = tenancy.root_of(tenant)
    access.require_permission(actor, "identity.sites.manage", root)
    facts = clean({f: fields.get(f, "") for f in ADDRESS_FIELDS if f not in ("contacts", "external_refs")} | {"contacts": fields.get("contacts"), "external_refs": fields.get("external_refs")})
    try:
        node = tenancy.create_site_node(tenant, facts["name"])
    except tenancy.TenancyError as exc:
        raise LocationError({"name": str(exc)}) from exc
    loc = Location.objects.create(tenant=tenant, node=node, kind=kind, **facts)
    access.record_audit("site.create", actor=actor, tenant=tenant, node=node, after=_snapshot(loc) | {"location": str(loc.pk)})
    return loc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_customer_location(actor, tenant: Tenant, **fields) -> Location:
    """A customer ship-to location: no org node, managed at the tenant level."""
    root = tenancy.root_of(tenant)
    access.require_permission(actor, "data.create", root)
    if not tenant.is_active:
        raise LocationError({"name": "The tenant is retired."})
    facts = clean({f: fields.get(f, "") for f in ADDRESS_FIELDS if f not in ("contacts", "external_refs")} | {"contacts": fields.get("contacts"), "external_refs": fields.get("external_refs")})
    loc = Location.objects.create(tenant=tenant, node=None, kind=Location.CUSTOMER_SITE, **facts)
    access.record_audit("location.create", actor=actor, tenant=tenant, node=root, after=_snapshot(loc) | {"location": str(loc.pk)})
    return loc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def update_location(actor, location: Location, **fields) -> Location:
    """Change location facts (never the kind). Authority: data.update at the site's node (or the tenant root for a customer site)."""
    loc = Location.objects.select_related("tenant", "node__parent").select_for_update(of=("self",)).get(pk=location.pk)
    access.require_permission(actor, "data.update", _node_for(loc))
    if loc.archived_at is not None:
        raise LocationError({"name": "This location is archived."})
    facts = clean({k: v for k, v in fields.items() if k in ADDRESS_FIELDS})
    before = _snapshot(loc)
    for k, v in facts.items():
        setattr(loc, k, v)
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            loc.save()
            if loc.node_id and "name" in facts and loc.node.name != facts["name"]:
                tenancy.rename_node(loc.node, facts["name"])
    except (IntegrityError, tenancy.TenancyError) as exc:
        raise LocationError({"name": "A site with that name already exists."}) from exc
    after = _snapshot(loc)
    if after != before:
        access.record_audit("location.update", actor=actor, tenant=loc.tenant, node=_node_for(loc), before={k: v for k, v in before.items() if before[k] != after[k]},
                            after={k: v for k, v in after.items() if before[k] != after[k]} | {"location": str(loc.pk)})
    return loc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def archive_location(actor, location: Location) -> Location:
    """Archive a location. A tenant site is retired with its node (identity.sites.manage at the root); a client site or customer
    location needs data.delete (at the site's node, or the root for a customer location)."""
    loc = Location.objects.select_related("tenant", "node__parent").select_for_update(of=("self",)).get(pk=location.pk)
    access.require_permission(actor, _retire_permission(loc), _node_for(loc) if loc.is_client_site else tenancy.root_of(loc.tenant))
    if loc.archived_at is not None:
        return loc
    loc.archived_at = timezone.now()
    loc.save(update_fields=["archived_at", "updated_at"])
    if loc.node_id:
        tenancy.set_node_active(loc.node, False)  # retired: grants stay stored but no longer reach it
    access.record_audit("site.retire" if loc.node_id else "location.archive", actor=actor, tenant=loc.tenant, node=_node_for(loc),
                        before={"archived": False}, after={"archived": True, "location": str(loc.pk)})
    return loc


# --- client companies and their sites (the administrators' business data) -----------------------------------------------------------
@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_company(actor, tenant: Tenant, name: str) -> OrgNode:
    """A client company, directly under the tenant company. Authority: data.create at the tenant root (resource-less)."""
    access.require_permission(actor, "data.create", tenancy.root_of(tenant))
    try:
        company = tenancy.create_company_node(tenant, name)
    except tenancy.TenancyError as exc:
        raise LocationError({"name": str(exc)}) from exc
    access.record_audit("company.create", actor=actor, tenant=tenant, node=company, after={"company": str(company.pk), "name": company.name})
    return company


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_client_site(actor, company: OrgNode, **fields) -> Location:
    """A client site: its org node under the client company and its location, in one transaction. Authority: data.create at the company."""
    tenancy.lock_tenant(company.tenant_id)
    company = tenancy.get_node(company.pk)
    if company is None or company.kind != OrgNode.COMPANY:
        raise LocationError({"company": "A client site goes under a client company."})
    access.require_permission(actor, "data.create", company)
    facts = clean({f: fields.get(f, "") for f in ADDRESS_FIELDS if f not in ("contacts", "external_refs")} | {"contacts": fields.get("contacts"), "external_refs": fields.get("external_refs")})
    try:
        node = tenancy.create_site_node(company.tenant, facts["name"], company=company)
    except tenancy.TenancyError as exc:
        raise LocationError({"name": str(exc)}) from exc
    loc = Location.objects.create(tenant=company.tenant, node=node, kind=Location.CLIENT_SITE, **facts)
    access.record_audit("site.create", actor=actor, tenant=company.tenant, node=node, after=_snapshot(loc) | {"location": str(loc.pk), "company": str(company.pk)})
    return loc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def archive_company(actor, company: OrgNode) -> OrgNode:
    """Retire a client company and every client site under it (grants stay stored but no longer reach them). Authority: data.delete at the company."""
    tenancy.lock_tenant(company.tenant_id)
    company = tenancy.get_node(company.pk)
    if company is None or company.kind != OrgNode.COMPANY:
        raise LocationError({"company": "That is not a client company."})
    access.require_permission(actor, "data.delete", company)
    if company.is_active:
        for site_loc in Location.objects.filter(node__parent=company, archived_at__isnull=True):
            site_loc.archived_at = timezone.now()
            site_loc.save(update_fields=["archived_at", "updated_at"])
        tenancy.retire_company_node(company)
        access.record_audit("company.retire", actor=actor, tenant=company.tenant, node=company, before={"is_active": True}, after={"is_active": False})
    return company


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def add_site(actor, company: OrgNode, kind: str = "", **fields) -> Location:
    """A new site under the chosen company (the link chain is user -> site -> company). Chosen the tenant company (the root), it is a TENANT
    site of `kind` production_site or facility (the owner's `identity.sites.manage`); chosen a client company, it is a CLIENT site (the
    administrators' `data.create`, and `kind` is ignored). One entry point for the console's company dropdown."""
    company = tenancy.get_node(company.pk)
    if company is None or company.kind == OrgNode.SITE:
        raise LocationError({"company": "Choose a company."})
    if company.kind == OrgNode.CORPORATE:
        return create_site(actor, company.tenant, kind, **fields)
    return create_client_site(actor, company, **fields)


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def reactivate_location(actor, location):
    tenancy.lock_tenant(location.tenant_id)
    loc = Location.objects.select_related("tenant", "node__parent").select_for_update(of=("self",)).get(pk=location.pk)
    access.require_permission(actor, _retire_permission(loc), _node_for(loc) if loc.is_client_site else tenancy.root_of(loc.tenant))
    if loc.node_id and not loc.node.parent.is_active:
        raise LocationError({"name": "Reactivate the company before reactivating this site."})
    if loc.archived_at is None and (not loc.node_id or loc.node.is_active):
        return loc
    loc.archived_at = None
    loc.save(update_fields=["archived_at", "updated_at"])
    if loc.node_id:
        tenancy.set_node_active(loc.node, True)
    access.record_audit("site.reactivate" if loc.node_id else "location.reactivate", actor=actor, tenant=loc.tenant,
                        node=_node_for(loc), before={"archived": True}, after={"archived": False, "location": str(loc.pk)})
    return loc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def update_company(actor, company, *, name=None, reactivate=False):
    tenancy.lock_tenant(company.tenant_id)
    company = tenancy.get_node(company.pk)
    if company is None or company.kind != OrgNode.COMPANY:
        raise LocationError({"name": "Choose a client company."})
    if reactivate:
        access.require_permission(actor, "data.delete", company)
        if not company.is_active:
            tenancy.set_node_active(company, True)
            access.record_audit("company.reactivate", actor=actor, tenant=company.tenant, node=company,
                                before={"is_active": False}, after={"is_active": True})
    else:
        access.require_permission(actor, "data.update", company)
        before = company.name
        try:
            tenancy.rename_node(company, name)
        except tenancy.TenancyError as exc:
            raise LocationError({"name": str(exc)}) from exc
        if before != company.name:
            access.record_audit("company.rename", actor=actor, tenant=company.tenant, node=company,
                                before={"name": before}, after={"name": company.name})
    return company
