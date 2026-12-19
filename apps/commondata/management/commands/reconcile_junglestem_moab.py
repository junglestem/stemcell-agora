from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from apps.commondata.collector.dispatch import LOCK_KEY
from apps.commondata.management.commands.seed_collector_config import INTEGRATIONS
from apps.tenancy import services as tenancy


class Command(BaseCommand):
    help = "Reconcile jungleSTEM's integration domains (run with the migration login)."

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
                cursor.execute("""
                    SELECT org_node_id FROM public.collector_integration
                    WHERE integration_key = %s FOR UPDATE
                """, (key,))
                row = cursor.fetchone()
                if row is None or row[0] != node.pk:
                    raise CommandError(f"{key} is outside the jungleSTEM corporate node.")
                cursor.execute("""
                    UPDATE public.collector_integration
                    SET rbac_domain = %s,
                        public = public AND %s = 'operations'
                    WHERE integration_key = %s
                      AND rbac_domain IS DISTINCT FROM %s
                """, (domain, domain, key, domain))
                changed += cursor.rowcount
                # Keep endpoint IDs so existing facts and collector pointers survive.
                cursor.execute("""
                    UPDATE public.facts_endpoint
                    SET rbac_domain = %s, public = public AND %s = 'operations'
                    WHERE integration_key = %s AND org_node_id = %s
                      AND rbac_domain <> %s
                """, (domain, domain, key, node.pk, domain))
            # The GitHub poller only emits the junglestem account. Fill an empty scope so the next
            # poll can store rows. Do not overwrite an account an operator already set, and do not
            # count this fill in the domain total above.
            cursor.execute("""
                UPDATE public.collector_integration
                SET target_scope = '{"account": ["junglestem"]}'::jsonb
                WHERE integration_key = 'github'
                  AND (
                    target_scope = '{}'::jsonb
                    OR target_scope->'account' IS NULL
                    OR target_scope->'account' = 'null'::jsonb
                    OR target_scope->'account' = '[]'::jsonb
                  )
            """)
        self.stdout.write(f"Reconciled {changed} jungleSTEM integration rows")
