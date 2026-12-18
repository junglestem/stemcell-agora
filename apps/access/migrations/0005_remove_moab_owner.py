"""Issue #145: `moab.owner` is not a role. Delete stored grants of it.

The key carried no permissions. Moab reads come from domain grants (`moab_domain_claims`), and the tenant owner is the only top
in-app authority. There is nothing to convert the grant into. Each deletion is one actor-less audit entry (`detail.via = "migration"`).
A database with no such grant (a fresh install) is a no-op. The reverse is a no-op: the role is not put back.
"""
from django.db import migrations

ROLE = "moab.owner"
DETAIL = {"via": "migration", "issue": "stemcell-agora#145", "reason": "moab.owner was removed; the tenant owner is the only top authority and Moab reads come from domain grants"}


def remove_moab_owner(apps, schema_editor):
    Grant = apps.get_model("access", "Grant")
    AuditEntry = apps.get_model("access", "AuditEntry")
    for grant in Grant.objects.filter(role=ROLE).select_related("user", "node__tenant").order_by("created_at", "pk"):
        was = {"user": str(grant.user_id), "node": str(grant.node_id), "role": grant.role}
        AuditEntry.objects.create(
            action="grant.revoke", actor=None, actor_email="", target_user=grant.user, target_email=grant.user.email,
            tenant=grant.node.tenant, actor_tenant=grant.node.tenant, node=grant.node, role=ROLE, module="moab",
            before=was, after=None, detail=dict(DETAIL),
        )
        grant.delete()


class Migration(migrations.Migration):
    dependencies = [("access", "0004_permissions_model")]
    operations = [migrations.RunPython(remove_moab_owner, migrations.RunPython.noop)]
