from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from apps.commondata.dbroles import (
    MIGRATION_CHECK_ROLES, PATHS, READ_ONLY, require, verify_catalog, verify_migration_history_access,
)
from config.db_router import WEB_ROLES, ModuleRouter


class Command(BaseCommand):
    help = "Verify the Phase A database catalog or web runtime aliases."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--catalog", action="store_true")
        mode.add_argument("--aliases", action="store_true")

    def handle(self, *, catalog, **options):
        if catalog:
            verify_catalog(connections["default"])
        else:
            for model in apps.get_models():
                require(ModuleRouter.alias(model) in settings.DATABASES, f"Missing route for {model._meta.label}")
            require(set(settings.DATABASES) == {*WEB_ROLES, "default"}, "Web database aliases are incomplete or unexpected")
            endpoints = set()
            for alias, role in WEB_ROLES.items():
                with connections[alias].cursor() as cursor:
                    cursor.execute("""
                        SELECT current_role, session_user, current_setting('default_transaction_read_only'),
                               current_database(), inet_server_addr(), inet_server_port(), current_setting('search_path')
                    """)
                    current, session, read_only, db, host, port, search_path = cursor.fetchone()
                    require(current == session == role, f"{alias} must authenticate as {role}")
                    if role in MIGRATION_CHECK_ROLES:
                        verify_migration_history_access(cursor, role)
                require(search_path == PATHS[role], f"Unexpected search_path on {alias}")
                require(read_only == ("on" if role in READ_ONLY else "off"), f"Unexpected read-only default on {alias}")
                endpoints.add((db, host, port))
            require(len(endpoints) == 1, "Web aliases must target the same Postgres database")
        self.stdout.write(self.style.SUCCESS("Database role verification passed"))
