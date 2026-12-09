"""Issue #21: the in-app platform layer is removed. An instance bootstrapped under the old model holds a reserved "platform" tenant, a
first platform administrator (and perhaps platform-support staff) with grants inside it. This migration retires that construct as DATA,
without deleting anything that anchors the audit trail. What it does depends on the shape of the instance (issue #32):

A. The platform tenant sits ALONGSIDE a separate client tenant (the design the removal was written for):

  * every grant of the two removed roles is revoked (one audit entry each, actor-less, detail.via = "migration");
  * every active membership in the platform tenant ends (one audit entry each);
  * the platform tenant and its corporate node are retired (one audit entry): they stay as rows because audit entries reference them,
    and nothing is ever deleted;
  * the accounts themselves are untouched: active, same id (the OIDC `sub`), same audit history, but with no standing. A person who
    still needs in-app access becomes an ordinary named member of the client tenant, invited and granted `agora.tenant_admin` by that
    tenant's owner (visible in the client's audit log, revocable by them). Nothing here grants that automatically.

B. The platform tenant is the instance's ONLY tenant (a single-tenant stack bootstrapped with `bootstrap_platform`, where the client's
   own tenant was flagged as the platform tenant; jungleSTEM's own stack). Retiring it would leave the instance with no owner, no
   members and no path in the app back (bootstrap refuses once any tenant exists, and granting needs an actor who already holds
   authority). So it is CONVERTED instead, becoming the ordinary client tenant it always was:

  * the tenant, its corporate node, its memberships and every grant of a role that still exists are left exactly as they are;
  * each `agora.platform_admin` grant is REPLACED by an `agora.tenant_owner` grant at the corporate node, as `provision_tenant` makes
    at bootstrap (one revoke and one add audit entry each). That is the same person keeping the same standing, minus the reach above
    the tenant that no longer exists; nobody else gains anything;
  * each `agora.platform_support` grant is revoked and replaced by nothing (support staff keep their membership, no grant);
  * the reserved slug `platform` becomes one derived from the tenant's name, or the tenant id when the name slugifies to
    nothing or to `platform` (the tenant id, which everything references, is unchanged); the platform flag is cleared
    (one `tenant.convert` audit entry).

A database with no platform tenant (a fresh install, or an instance bootstrapped after this change) is a no-op. The next tenancy
migration drops the `is_platform` column, so this runs first.

An instance that already ran the ORIGINAL version of this migration (path A applied to a sole tenant) is repaired by
`manage.py restore_sole_tenant`; see docs/rbac.md.
"""
from django.db import migrations
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

PLATFORM_ADMIN, PLATFORM_SUPPORT, TENANT_OWNER = "agora.platform_admin", "agora.platform_support", "agora.tenant_owner"
REMOVED_ROLES = (PLATFORM_ADMIN, PLATFORM_SUPPORT)
DETAIL = {"via": "migration", "issue": "stemcell-agora#21", "reason": "the in-app platform layer was removed"}
CONVERT_DETAIL = {"via": "migration", "issue": "stemcell-agora#32", "reason": "the only tenant was the platform tenant: converted to an ordinary tenant, not retired"}


def _audit(apps, detail):
    AuditEntry = apps.get_model("access", "AuditEntry")

    def audit(action, *, tenant, user=None, node=None, role="", before=None, after=None):
        AuditEntry.objects.create(
            action=action, actor=None, actor_email="", target_user=user, target_email=user.email if user else "", tenant=tenant, actor_tenant=tenant,
            node=node, role=role, module="agora" if role else "", before=before, after=after, detail=dict(detail),
        )

    return audit


def retire_tenants(apps, platform_ids):
    """Path A: revoke the removed roles and everything inside, end memberships, retire the tenants. Kept callable on its own, for the
    tests (it is exactly what the original migration did to a single-tenant instance)."""
    Tenant, OrgNode = apps.get_model("tenancy", "Tenant"), apps.get_model("tenancy", "OrgNode")
    Membership, Grant = apps.get_model("accounts", "Membership"), apps.get_model("access", "Grant")
    audit = _audit(apps, DETAIL)

    grants = Grant.objects.filter(Q(role__in=REMOVED_ROLES) | Q(node__tenant_id__in=platform_ids))
    for grant in grants.select_related("user", "node__tenant").order_by("created_at", "pk"):
        audit("grant.revoke", tenant=grant.node.tenant, user=grant.user, node=grant.node, role=grant.role,
              before={"user": str(grant.user_id), "node": str(grant.node_id), "role": grant.role}, after=None)
        grant.delete()

    for tenant in Tenant.objects.filter(pk__in=platform_ids):
        for membership in Membership.objects.filter(tenant=tenant, is_active=True).select_related("user"):
            membership.is_active, membership.ended_at = False, timezone.now()
            membership.save(update_fields=["is_active", "ended_at"])
            audit("membership.end", tenant=tenant, user=membership.user, before={"active": True}, after={"active": False})
        tenant.is_active = False
        tenant.save(update_fields=["is_active"])
        OrgNode.objects.filter(tenant=tenant, parent__isnull=True).update(is_active=False)
        audit("tenant.retire", tenant=tenant, node=OrgNode.objects.filter(tenant=tenant, parent__isnull=True).first(),
              before={"is_active": True}, after={"is_active": False})


def _replacement_slugs(name, pk):
    """Slugs that may replace the reserved word `platform`. The name when it slugifies to something usable, then the
    tenant id, which is stable, unique to this row, and never empty or `platform`."""
    slug = slugify(name or "")[:40]
    if slug and slug != "platform":
        yield slug
    fallback = slugify(str(pk))[:40]
    if fallback and fallback != "platform" and fallback != slug:
        yield fallback


def convert_sole_tenant(apps, tenant):
    """Path B: the platform tenant is the instance's only tenant. Keep it whole; swap the removed roles for what survives of them."""
    Tenant, OrgNode, Grant = apps.get_model("tenancy", "Tenant"), apps.get_model("tenancy", "OrgNode"), apps.get_model("access", "Grant")
    audit = _audit(apps, CONVERT_DETAIL)
    root = OrgNode.objects.get(tenant=tenant, parent__isnull=True)

    for grant in Grant.objects.filter(role__in=REMOVED_ROLES, node__tenant=tenant).select_related("user", "node").order_by("created_at", "pk"):
        audit("grant.revoke", tenant=tenant, user=grant.user, node=grant.node, role=grant.role,
              before={"user": str(grant.user_id), "node": str(grant.node_id), "role": grant.role}, after=None)
        grant.delete()
        if grant.role == PLATFORM_ADMIN:
            _, created = Grant.objects.get_or_create(user=grant.user, node=root, role=TENANT_OWNER, defaults={"granted_by": None})
            if created:
                audit("grant.add", tenant=tenant, user=grant.user, node=root, role=TENANT_OWNER,
                      before=None, after={"user": str(grant.user_id), "node": str(root.pk), "role": TENANT_OWNER})

    before = {"slug": tenant.slug, "is_platform": True}
    if tenant.slug == "platform":
        taken = set(Tenant.objects.exclude(pk=tenant.pk).values_list("slug", flat=True))
        for slug in _replacement_slugs(tenant.name, tenant.pk):
            if slug not in taken:
                tenant.slug = slug
                break
    tenant.is_platform = False
    tenant.save(update_fields=["slug", "is_platform"])
    audit("tenant.convert", tenant=tenant, node=root, before=before, after={"slug": tenant.slug, "is_platform": False})


def retire_platform_layer(apps, schema_editor):
    Tenant = apps.get_model("tenancy", "Tenant")
    platform_ids = list(Tenant.objects.filter(is_platform=True).values_list("pk", flat=True))
    if not platform_ids:
        return
    if not Tenant.objects.exclude(pk__in=platform_ids).exists():  # nothing but the platform tenant: it IS the client's tenant
        for tenant in Tenant.objects.filter(pk__in=platform_ids):
            convert_sole_tenant(apps, tenant)
    else:
        retire_tenants(apps, platform_ids)


class Migration(migrations.Migration):
    dependencies = [("access", "0002_audit_append_only"), ("tenancy", "0002_guards"), ("accounts", "0002_guards")]
    operations = [migrations.RunPython(retire_platform_layer, migrations.RunPython.noop)]
