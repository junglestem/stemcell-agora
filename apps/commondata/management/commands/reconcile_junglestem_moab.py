import json

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from psycopg.types.json import Jsonb

from apps.commondata.collector.dispatch import LOCK_KEY
from apps.commondata.collector.scope import scope_values
from apps.commondata.management.commands.seed_collector_config import (
    INTEGRATIONS, SCOPE_SETTINGS, bind_scope, integration_settings, scope_environment, scrub_settings,
)
from apps.tenancy import services as tenancy


class Command(BaseCommand):
    help = "Reconcile jungleSTEM's integration domains (run with the migration login)."

    def add_arguments(self, parser):
        parser.add_argument("--integration-settings", default="{}", help="JSON object of non-secret integration settings")

    def handle(self, **options):
        supplied = integration_settings(options["integration_settings"])
        environment = scope_environment()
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
            call_command("seed_collector_config", org_node_id=node.pk, integration_settings=options["integration_settings"],
                         stdout=self.stdout)
            for key, _, names, domain in INTEGRATIONS:
                cursor.execute("""
                    SELECT org_node_id, settings, target_scope, enabled FROM public.collector_integration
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
                current_settings, current_scope = (
                    json.loads(value) if isinstance(value, str) else value for value in row[1:3]
                )
                document = dict(current_settings)
                for name in names:
                    if name in supplied:
                        document[name] = supplied[name]
                    elif not document.get(name) and name in environment:
                        document[name] = environment[name]
                document = scrub_settings(key, document)
                scope = bind_scope(key, document, current_scope)
                if row[3] and key in SCOPE_SETTINGS:
                    dimension, name = SCOPE_SETTINGS[key]
                    if not scope_values(scope, dimension):
                        self.stderr.write(f"{key} is enabled without a {dimension} binding. Set {name} and reconcile again.")
                if document != current_settings or scope != current_scope:
                    cursor.execute("""
                        UPDATE public.collector_integration SET settings = %s, target_scope = %s
                        WHERE integration_key = %s
                    """, (Jsonb(document), Jsonb(scope), key))
        self.stdout.write(f"Reconciled {changed} jungleSTEM integration rows")
