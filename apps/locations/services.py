"""Locations' seam. Every write is authorized through `apps.access.services` (permissions come from the central role catalog)
and leaves an audit entry in the same transaction. A site is created with its org node in one call, so the two cannot drift."""
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.access import services as access
from apps.tenancy import services as tenancy

from .models import Location

OrgNode, Tenant = tenancy.OrgNode, tenancy.Tenant  # type names only
SITE_KIND_CHOICES = [(Location.PRODUCTION_SITE, "Production site"), (Location.FACILITY, "Facility")]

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
def get_location(actor, location_id) -> Location | None:
    loc = Location.objects.select_related("tenant", "node__parent").filter(pk=location_id).first()
    if loc is None:
        return None
    return loc if "locations.view" in access.authority(actor).permissions_at(_node_for(loc)) else None


def list_locations(actor, tenant: Tenant, *, include_archived: bool = False) -> list[Location]:
    """The tenant's locations the actor may view: operating sites by their node, customer sites by the tenant root."""
    auth = access.authority(actor)
    qs = Location.objects.filter(tenant=tenant).select_related("node__parent", "tenant").order_by("kind", "name")
    if not include_archived:
        qs = qs.filter(archived_at__isnull=True)
    return [loc for loc in qs if "locations.view" in auth.permissions_at(_node_for(loc))]


def can_manage(actor, loc: Location) -> bool:
    return "locations.manage" in access.authority(actor).permissions_at(_node_for(loc))


def location_of_node(node_id):
    return Location.objects.filter(node_id=node_id).first()


# --- writes ---------------------------------------------------------------------------------------------------------------
@transaction.atomic
def create_site(actor, tenant: Tenant, kind: str, **fields) -> Location:
    """Platform authority: a new operating site, its org node and its location, in one transaction."""
    if kind not in Location.OPERATING_KINDS:
        raise LocationError({"kind": "A site is a production site or a facility."})
    root = tenancy.root_of(tenant)
    via = access.require_permission(actor, "platform.sites.manage", root)
    facts = clean({f: fields.get(f, "") for f in ADDRESS_FIELDS if f not in ("contacts", "external_refs")} | {"contacts": fields.get("contacts"), "external_refs": fields.get("external_refs")})
    try:
        node = tenancy.create_site_node(tenant, facts["name"])
    except tenancy.TenancyError as exc:
        raise LocationError({"name": str(exc)}) from exc
    loc = Location.objects.create(tenant=tenant, node=node, kind=kind, **facts)
    access.record_audit("site.create", actor=actor, tenant=tenant, actor_tenant=tenancy.platform_tenant() if via == "platform" else tenant, node=node,
                        after=_snapshot(loc) | {"location": str(loc.pk)}, detail={"cross_tenant": True} if via == "platform" else {})
    return loc


@transaction.atomic
def create_customer_location(actor, tenant: Tenant, **fields) -> Location:
    """A customer ship-to location: no org node, managed at the tenant level."""
    root = tenancy.root_of(tenant)
    via = access.require_permission(actor, "locations.manage", root)
    if not tenant.is_active:
        raise LocationError({"name": "The tenant is retired."})
    facts = clean({f: fields.get(f, "") for f in ADDRESS_FIELDS if f not in ("contacts", "external_refs")} | {"contacts": fields.get("contacts"), "external_refs": fields.get("external_refs")})
    loc = Location.objects.create(tenant=tenant, node=None, kind=Location.CUSTOMER_SITE, **facts)
    access.record_audit("location.create", actor=actor, tenant=tenant, actor_tenant=tenancy.platform_tenant() if via == "platform" else tenant, node=root,
                        after=_snapshot(loc) | {"location": str(loc.pk)}, detail={"cross_tenant": True} if via == "platform" else {})
    return loc


@transaction.atomic
def update_location(actor, location: Location, **fields) -> Location:
    """Change location facts (never the kind). Authority: locations.manage at the site's node (or the tenant root for a customer site)."""
    loc = Location.objects.select_related("tenant", "node__parent").select_for_update(of=("self",)).get(pk=location.pk)
    via = access.require_permission(actor, "locations.manage", _node_for(loc))
    if loc.archived_at is not None:
        raise LocationError({"name": "This location is archived."})
    facts = clean({k: v for k, v in fields.items() if k in ADDRESS_FIELDS})
    before = _snapshot(loc)
    for k, v in facts.items():
        setattr(loc, k, v)
    try:
        with transaction.atomic():
            loc.save()
            if loc.node_id and "name" in facts and loc.node.name != facts["name"]:
                tenancy.rename_node(loc.node, facts["name"])
    except (IntegrityError, tenancy.TenancyError) as exc:
        raise LocationError({"name": "A site with that name already exists."}) from exc
    after = _snapshot(loc)
    if after != before:
        access.record_audit("location.update", actor=actor, tenant=loc.tenant, actor_tenant=tenancy.platform_tenant() if via == "platform" else loc.tenant,
                            node=_node_for(loc), before={k: v for k, v in before.items() if before[k] != after[k]},
                            after={k: v for k, v in after.items() if before[k] != after[k]} | {"location": str(loc.pk)}, detail={"cross_tenant": True} if via == "platform" else {})
    return loc


@transaction.atomic
def archive_location(actor, location: Location) -> Location:
    """Archive a location. An operating site is retired with its node (platform authority); a customer site needs locations.manage."""
    loc = Location.objects.select_related("tenant", "node__parent").select_for_update(of=("self",)).get(pk=location.pk)
    permission = "platform.sites.manage" if loc.node_id else "locations.manage"
    via = access.require_permission(actor, permission, tenancy.root_of(loc.tenant))  # both permissions are held at the tenant root
    if loc.archived_at is not None:
        return loc
    loc.archived_at = timezone.now()
    loc.save(update_fields=["archived_at", "updated_at"])
    if loc.node_id:
        tenancy.set_node_active(loc.node, False)  # retired: grants stay stored but no longer reach it
    access.record_audit("site.retire" if loc.node_id else "location.archive", actor=actor, tenant=loc.tenant,
                        actor_tenant=tenancy.platform_tenant() if via == "platform" else loc.tenant, node=_node_for(loc),
                        before={"archived": False}, after={"archived": True, "location": str(loc.pk)}, detail={"cross_tenant": True} if via == "platform" else {})
    return loc
