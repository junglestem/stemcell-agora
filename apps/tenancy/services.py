"""Tenancy's seam. Writes here are policy-free primitives: only `apps.access.services` (the single policy path, which
also writes the audit row) and the bootstrap command may call them; a test enforces that. Reads are open to every app."""
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils.text import slugify

from .models import OrgNode, Tenant, TenantSettingVersion
from .setting_seeds import COLLECTOR_MAX_THREADS, SMART_BOARD_POLICY_V1, SYSTEM_HEARTBEAT, SYSTEM_HEARTBEAT_V1


SMART_BOARD_POLICY = "smart-board-policy"


# Model classes are part of the seam (other apps annotate with them); they are re-exported here so no app imports tenancy.models.

def active_graph() -> list[tuple]:
    """(node id, parent id, tenant id) for every active node of every active tenant: the whole tree, for the resolver."""
    return list(OrgNode.objects.filter(is_active=True, tenant__is_active=True).values_list("id", "parent_id", "tenant_id"))


class TenancyError(ValueError):
    """A structural rule was broken (shown to the operator as-is)."""


# --- reads ----------------------------------------------------------------------------------------------------------------
def get_tenant(*, id=None, slug=None) -> Tenant | None:
    return Tenant.objects.filter(**({"id": id} if id is not None else {"slug": slug})).first()


def tenant_logo(tenant) -> str | None:
    """Root-relative URL of the PNG saved for this tenant, or None when that tenant has no logo.

    The company record (#209) writes one file per tenant when the owner saves the generated theme. This read is what
    the shell renders (#211). The query string changes when the file is replaced. None means the sidebar has no logo.
    """
    if tenant is None:
        return None
    from apps.core import services as core

    stamp = core.tenant_logo_stamp(tenant)
    if stamp is None:
        return None
    return f"{reverse('console:tenant_logo_file')}?v={stamp.strftime('%Y%m%d%H%M%S%f')}"


def tenant_logo_variants(tenant):
    from apps.core import services as core

    url = reverse("console:tenant_logo_file")
    return {
        mode: f"{url}?mode={mode}&v={stamp:%Y%m%d%H%M%S%f}"
        for mode, stamp in core.tenant_logo_slots(tenant).items()
    }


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


def node_class(node: OrgNode) -> str:
    """Where a node sits in the model: ROOT (the tenant company), CLIENT_COMPANY, TENANT_SITE (a site directly under the root) or
    CLIENT_SITE (a site under a client company). The tree's shape is the only source: there is no flag to drift."""
    if node.kind == OrgNode.CORPORATE:
        return OrgNode.ROOT
    if node.kind == OrgNode.COMPANY:
        return OrgNode.CLIENT_COMPANY
    parent = node.parent
    return OrgNode.CLIENT_SITE if parent is not None and parent.kind == OrgNode.COMPANY else OrgNode.TENANT_SITE


def company_of(node: OrgNode) -> OrgNode | None:
    """The client company a node belongs to (itself, or the parent of a client site); None for the tenant's own nodes."""
    if node.kind == OrgNode.COMPANY:
        return node
    if node.kind == OrgNode.SITE and node.parent is not None and node.parent.kind == OrgNode.COMPANY:
        return node.parent
    return None


def client_companies(tenant: Tenant) -> list[OrgNode]:
    return list(OrgNode.objects.filter(tenant=tenant, kind=OrgNode.COMPANY).order_by("name"))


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


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_tenant(name: str, slug: str = "") -> tuple[Tenant, OrgNode]:
    """A tenant and its corporate root node, together."""
    name = _clean_name(name)
    slug = slugify(slug or name)[:40]
    if not slug:
        raise TenancyError("The tenant needs a slug.")
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            tenant = Tenant.objects.create(name=name, slug=slug)
    except IntegrityError as exc:
        raise TenancyError("A tenant with that slug exists.") from exc
    root = OrgNode.objects.create(tenant=tenant, parent=None, kind=OrgNode.CORPORATE, name=name)
    TenantSettingVersion.objects.create(tenant=tenant, key=SMART_BOARD_POLICY, version=1, text=SMART_BOARD_POLICY_V1)
    TenantSettingVersion.objects.create(tenant=tenant, key=SYSTEM_HEARTBEAT, version=1, text=SYSTEM_HEARTBEAT_V1)
    return tenant, root


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_site_node(tenant: Tenant, name: str, company: OrgNode | None = None) -> OrgNode:
    """A site: under the tenant's corporate root (a tenant site) or, when `company` is given, under that client company (a client site)."""
    if not tenant.is_active:
        raise TenancyError("The tenant is retired.")
    name = _clean_name(name)
    if company is not None and (company.tenant_id != tenant.pk or company.kind != OrgNode.COMPANY or not company.is_active):
        raise TenancyError("A client site goes under an active client company of this tenant.")
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            return OrgNode.objects.create(tenant=tenant, parent=company or root_of(tenant), kind=OrgNode.SITE, name=name)
    except IntegrityError as exc:
        raise TenancyError("A site with that name already exists in this tenant.") from exc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def create_company_node(tenant: Tenant, name: str) -> OrgNode:
    """A client company, directly under the tenant company (the corporate root)."""
    if not tenant.is_active:
        raise TenancyError("The tenant is retired.")
    name = _clean_name(name)
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            return OrgNode.objects.create(tenant=tenant, parent=root_of(tenant), kind=OrgNode.COMPANY, name=name)
    except IntegrityError as exc:
        raise TenancyError("A node with that name already exists in this tenant.") from exc


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def rename_node(node: OrgNode, name: str) -> OrgNode:
    node.name = _clean_name(name)
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            node.save(update_fields=["name"])
    except IntegrityError as exc:
        raise TenancyError("A node with that name already exists in this tenant.") from exc
    return node


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_node_active(node: OrgNode, active: bool) -> OrgNode:
    if node.parent_id is None:
        raise TenancyError("The corporate root follows its tenant; retire the tenant instead.")
    node.is_active = active
    node.save(update_fields=["is_active"])
    return node


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def retire_company_node(company: OrgNode) -> OrgNode:
    """Retire a client company with every site under it (a site under a retired company must not stay reachable)."""
    OrgNode.objects.filter(parent=company).update(is_active=False)
    company.is_active = False
    company.save(update_fields=["is_active"])
    return company


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_tenant_active(tenant: Tenant, active: bool) -> Tenant:
    tenant.is_active = active
    tenant.save(update_fields=["is_active"])
    OrgNode.objects.filter(tenant=tenant, parent__isnull=True).update(is_active=active)
    return tenant


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def set_tenant_slug(tenant: Tenant, slug: str) -> Tenant:
    slug = slugify(slug)[:40]
    if not slug:
        raise TenancyError("The tenant needs a slug.")
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            tenant.slug = slug
            tenant.save(update_fields=["slug"])
    except IntegrityError as exc:
        raise TenancyError("A tenant with that slug exists.") from exc
    return tenant


def tenants_by_ids(ids) -> dict:
    return {t.pk: t for t in Tenant.objects.filter(pk__in=list(ids))}


def nodes_by_ids(ids) -> dict:
    return {n.pk: n for n in OrgNode.objects.filter(pk__in=list(ids))}


def setting_versions(tenant, key):
    return TenantSettingVersion.objects.filter(tenant=tenant, key=key)


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def save_setting(tenant, key, text, *, actor_id):
    tenant = lock_tenant(tenant.pk)
    current = setting_versions(tenant, key).first()
    last_version = current.version if current else 0
    if key == SMART_BOARD_POLICY:
        last_version = max(last_version, tenant.smart_board_deleted_version)
    return TenantSettingVersion.objects.create(
        tenant=tenant, key=key, version=last_version + 1, text=text, edited_by=actor_id,
    )


@transaction.atomic(using=settings.AGORA_DB_ALIAS)
def delete_smart_board_revision(tenant, version):
    if version < 2:
        raise TenancyError("The original Smart Board policy is permanent.")
    tenant = lock_tenant(tenant.pk)
    deleted, _ = setting_versions(tenant, SMART_BOARD_POLICY).filter(version=version).delete()
    if deleted and version > tenant.smart_board_deleted_version:
        tenant.smart_board_deleted_version = version
        tenant.save(update_fields=["smart_board_deleted_version"])
    return bool(deleted)
