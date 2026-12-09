"""Issue #48: the tenant and site permissions model. The catalog's tiers changed shape, so grants of the roles it retired are
converted as DATA (one actor-less audit entry per change, `detail.via = "migration"`), never silently dropped:

  * `agora.locations_viewer`  -> `agora.right_view` at the same node;
  * `agora.locations_manager` -> `agora.right_update`, `agora.right_create` and `agora.right_delete` at the same node
    (the three verbs it carried, now that locations follow the model's read / write / create / delete rights);
  * `agora.tenant_admin` held at a SITE (the role used to be placeable anywhere) -> `agora.site_manager` at that site: a site-scoped
    administrator is the model's tenant site manager. A tenant administrator at the corporate node is unchanged.

Nothing else moves: the tenant owner's grants, memberships, and every client-app role stay exactly as they are. An instance that holds
none of these grants (a fresh install) is a no-op. The reverse is a no-op (the converted grants are valid under the new catalog).
"""
from django.db import migrations

DETAIL = {"via": "migration", "issue": "stemcell-agora#48", "reason": "the permissions model replaced these roles"}
RIGHTS = {
    "agora.locations_viewer": ["agora.right_view"],
    "agora.locations_manager": ["agora.right_update", "agora.right_create", "agora.right_delete"],
}
SITE_ADMIN = ("agora.tenant_admin", "agora.site_manager")


def convert(apps, schema_editor):
    Grant = apps.get_model("access", "Grant")
    AuditEntry = apps.get_model("access", "AuditEntry")

    def audit(action, grant, role, before=None, after=None):
        AuditEntry.objects.create(
            action=action, actor=None, actor_email="", target_user=grant.user, target_email=grant.user.email, tenant=grant.node.tenant,
            actor_tenant=grant.node.tenant, node=grant.node, role=role, module="agora", before=before, after=after, detail=dict(DETAIL),
        )

    def move(grant, new_roles):
        was = {"user": str(grant.user_id), "node": str(grant.node_id), "role": grant.role}
        old = grant.role
        for role in new_roles:
            if not Grant.objects.filter(user=grant.user, node=grant.node, role=role).exists():
                Grant.objects.create(user=grant.user, node=grant.node, role=role, granted_by=grant.granted_by, created_at=grant.created_at)
                audit("grant.add", grant, role, after={"user": was["user"], "node": was["node"], "role": role})
        grant.delete()
        audit("grant.revoke", grant, old, before=was)

    for old, new in RIGHTS.items():
        for grant in Grant.objects.filter(role=old).select_related("user", "node__tenant"):
            move(grant, new)
    for grant in Grant.objects.filter(role=SITE_ADMIN[0], node__parent__isnull=False).select_related("user", "node__tenant"):
        move(grant, [SITE_ADMIN[1]])


class Migration(migrations.Migration):
    dependencies = [("access", "0003_retire_platform_layer"), ("tenancy", "0004_company_level")]
    operations = [migrations.RunPython(convert, migrations.RunPython.noop)]
