"""Issue #21: the in-app platform layer is removed. An instance bootstrapped under the old model holds a reserved "platform" tenant, a
first platform administrator (and perhaps platform-support staff) with grants inside it. This migration retires that construct as DATA,
without minting any new authority and without deleting anything that anchors the audit trail:

  * every grant of the two removed roles is revoked (one audit entry each, actor-less, detail.via = "migration");
  * every active membership in the platform tenant ends (one audit entry each);
  * the platform tenant and its corporate node are retired (one audit entry): they stay as rows because audit entries reference them,
    and nothing is ever deleted;
  * the accounts themselves are untouched: active, same id (the OIDC `sub`), same audit history, but with no standing. A person who
    still needs in-app access becomes an ordinary named member of the client tenant, invited and granted `agora.tenant_admin` by that
    tenant's owner (visible in the client's audit log, revocable by them). Nothing here grants that automatically.

A database with no platform tenant (a fresh install, or an instance bootstrapped after this change) is a no-op. The next tenancy
migration drops the `is_platform` column, so this runs first.
"""
from django.db import migrations
from django.db.models import Q
from django.utils import timezone

REMOVED_ROLES = ("agora.platform_admin", "agora.platform_support")
DETAIL = {"via": "migration", "issue": "stemcell-agora#21", "reason": "the in-app platform layer was removed"}


def retire_platform_layer(apps, schema_editor):
    Tenant, OrgNode = apps.get_model("tenancy", "Tenant"), apps.get_model("tenancy", "OrgNode")
    Membership, Grant, AuditEntry = apps.get_model("accounts", "Membership"), apps.get_model("access", "Grant"), apps.get_model("access", "AuditEntry")

    def audit(action, *, tenant, user=None, node=None, role="", before=None, after=None):
        AuditEntry.objects.create(
            action=action, actor=None, actor_email="", target_user=user, target_email=user.email if user else "", tenant=tenant, actor_tenant=tenant,
            node=node, role=role, module="agora" if role else "", before=before, after=after, detail=dict(DETAIL),
        )

    platform_ids = list(Tenant.objects.filter(is_platform=True).values_list("pk", flat=True))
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


class Migration(migrations.Migration):
    dependencies = [("access", "0002_audit_append_only"), ("tenancy", "0002_guards"), ("accounts", "0002_guards")]
    operations = [migrations.RunPython(retire_platform_layer, migrations.RunPython.noop)]
