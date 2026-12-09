"""Tenancy's seam. Writes here are policy-free primitives: only `apps.access.services` (the single policy path, which
also writes the audit row) and the bootstrap command may call them; a test enforces that. Reads are open to every app."""
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils.text import slugify

from .models import OrgNode, Tenant


# Model classes are part of the seam (other apps annotate with them); they are re-exported here so no app imports tenancy.models.

def active_graph() -> list[tuple]:
    """(node id, parent id, tenant id) for every active node of every active tenant: the whole tree, for the resolver."""
    return list(OrgNode.objects.filter(is_active=True, tenant__is_active=True).values_list("id", "parent_id", "tenant_id"))


class TenancyError(ValueError):
    """A structural rule was broken (shown to the operator as-is)."""


# --- reads ----------------------------------------------------------------------------------------------------------------
def get_tenant(*, id=None, slug=None) -> Tenant | None:
    return Tenant.objects.filter(**({"id": id} if id is not None else {"slug": slug})).first()


def deployment_tenant() -> Tenant | None:
    """The stack's tenant. One stack serves one client on its own subdomain (ruling 1), so the tenant is the deployment's, not
    something a URL names. It is the tenant the bootstrap command made: the oldest row. Any further rows (only `provision_tenant`
    makes them) are not reachable through the console."""
    return Tenant.objects.order_by("created_at", "id").first()


def list_tenants() -> list[Tenant]:
    return list(Tenant.objects.order_by("name"))


def lock_tenant(tenant_id) -> Tenant:
    """The tenant row, locked until the surrounding transaction ends, and read AFTER the lock is held: a caller that waited
    sees what the transaction ahead of it committed. For a decision on the tenant's state that must not race a concurrent writer.
    Needs a transaction (it raises outside one)."""
    return Tenant.objects.select_for_update().get(pk=tenant_id)


def get_node(node_id) -> OrgNode | None:
    return OrgNode.objects.select_related("tenant", "parent").filter(pk=node_id).first()


def root_of(tenant: Tenant) -> OrgNode:
    return OrgNode.objects.get(tenant=tenant, parent__isnull=True)


def nodes_of(tenant: Tenant) -> list[OrgNode]:
    """Every node of the tenant, root first, then sites by name (the tree is tiny)."""
    return list(OrgNode.objects.filter(tenant=tenant).order_by(F("parent_id").asc(nulls_first=True), "name").select_related("parent"))


def ancestors_and_self(node: OrgNode) -> list[OrgNode]:
    """The node followed by its ancestors up to the root: where a grant must sit to reach this node."""
    chain, seen = [], set()
    while node is not None and node.pk not in seen:
        chain.append(node)
        seen.add(node.pk)
        node = node.parent
    return chain


def descendants_and_self(node: OrgNode) -> list[OrgNode]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(OrgNode.objects.filter(parent=n))
    return out


# --- primitive writes (no policy, no audit: callers are the policy path and the bootstrap command) -------------------------
def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise TenancyError("A name is required (200 characters at most).")
    return name


@transaction.atomic
def create_tenant(name: str, slug: str = "") -> tuple[Tenant, OrgNode]:
    """A tenant and its corporate root node, together."""
    name = _clean_name(name)
    slug = slugify(slug or name)[:40]
    if not slug:
        raise TenancyError("The tenant needs a slug.")
    try:
        with transaction.atomic():
            tenant = Tenant.objects.create(name=name, slug=slug)
    except IntegrityError as exc:
        raise TenancyError("A tenant with that slug exists.") from exc
    root = OrgNode.objects.create(tenant=tenant, parent=None, kind=OrgNode.CORPORATE, name=name)
    return tenant, root


@transaction.atomic
def create_site_node(tenant: Tenant, name: str) -> OrgNode:
    """A site under the tenant's corporate root (the only legal parent in v1)."""
    if not tenant.is_active:
        raise TenancyError("The tenant is retired.")
    name = _clean_name(name)
    try:
        with transaction.atomic():
            return OrgNode.objects.create(tenant=tenant, parent=root_of(tenant), kind=OrgNode.SITE, name=name)
    except IntegrityError as exc:
        raise TenancyError("A site with that name already exists in this tenant.") from exc


@transaction.atomic
def rename_node(node: OrgNode, name: str) -> OrgNode:
    node.name = _clean_name(name)
    try:
        with transaction.atomic():
            node.save(update_fields=["name"])
    except IntegrityError as exc:
        raise TenancyError("A node with that name already exists in this tenant.") from exc
    return node


@transaction.atomic
def set_node_active(node: OrgNode, active: bool) -> OrgNode:
    if node.parent_id is None:
        raise TenancyError("The corporate root follows its tenant; retire the tenant instead.")
    node.is_active = active
    node.save(update_fields=["is_active"])
    return node


@transaction.atomic
def set_tenant_active(tenant: Tenant, active: bool) -> Tenant:
    tenant.is_active = active
    tenant.save(update_fields=["is_active"])
    OrgNode.objects.filter(tenant=tenant, parent__isnull=True).update(is_active=active)
    return tenant


@transaction.atomic
def set_tenant_slug(tenant: Tenant, slug: str) -> Tenant:
    slug = slugify(slug)[:40]
    if not slug:
        raise TenancyError("The tenant needs a slug.")
    try:
        with transaction.atomic():
            tenant.slug = slug
            tenant.save(update_fields=["slug"])
    except IntegrityError as exc:
        raise TenancyError("A tenant with that slug exists.") from exc
    return tenant


def tenants_by_ids(ids) -> dict:
    return {t.pk: t for t in Tenant.objects.filter(pk__in=list(ids))}


def nodes_by_ids(ids) -> dict:
    return {n.pk: n for n in OrgNode.objects.filter(pk__in=list(ids))}
