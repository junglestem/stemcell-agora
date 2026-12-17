from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from apps.commondata.collector.dispatch import LOCK_KEY
from apps.commondata.management.commands.seed_collector_config import INTEGRATIONS
from apps.tenancy import services as tenancy

# The old board offered these tiles publicly. This designation exposes the tile
# to moab-demo; it never publishes collector facts.
DEMO_KEYS = frozenset({
    "analytics", "github", "godaddy", "nodered", "plaid", "porkbun", "prism",
    "render", "unifi_home", "websites",
})


class Command(BaseCommand):
    help = "Reconcile jungleSTEM's integration domains and kiosk catalog (run with the migration login)."

    def handle(self, **options):
        tenant = tenancy.deployment_tenant()
        if not tenant or tenant.slug != "junglestem" or not tenant.is_active:
            raise CommandError("An active jungleSTEM deployment is required.")
        node = tenancy.root_of(tenant)
        if not node.is_active:
            raise CommandError("The jungleSTEM corporate node must be active.")

        alias = settings.AGORA_DB_ALIAS
        changed = 0
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            # Serialize with dispatch so a poll cannot stage using a pre-reconcile domain.
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
            call_command("seed_collector_config", org_node_id=node.pk, stdout=self.stdout)
            for key, _, _, domain in INTEGRATIONS:
                demo = "moab-demo" if key in DEMO_KEYS else None
                cursor.execute("""
                    SELECT org_node_id, settings->>'QBO_ENVIRONMENT' FROM public.collector_integration
                    WHERE integration_key = %s FOR UPDATE
                """, (key,))
                row = cursor.fetchone()
                if row is None or row[0] != node.pk:
                    raise CommandError(f"{key} is outside the jungleSTEM corporate node.")
                if key == "quickbooks" and row[1] == "sandbox":
                    demo = "moab-demo"
                cursor.execute("""
                    UPDATE public.collector_integration
                    SET rbac_domain = %s, demo_owner_sub = %s,
                        public = public AND %s = 'operations'
                    WHERE integration_key = %s
                      AND (rbac_domain, demo_owner_sub) IS DISTINCT FROM (%s, %s)
                """, (domain, demo, domain, key, domain, demo))
                changed += cursor.rowcount
                # Keep endpoint IDs so existing facts and collector pointers survive.
                cursor.execute("""
                    UPDATE public.facts_endpoint
                    SET rbac_domain = %s, public = public AND %s = 'operations'
                    WHERE integration_key = %s AND org_node_id = %s
                      AND rbac_domain <> %s
                """, (domain, domain, key, node.pk, domain))
        self.stdout.write(f"Reconciled {changed} jungleSTEM integration rows")
