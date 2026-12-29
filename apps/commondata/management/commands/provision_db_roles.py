"""Initial database provisioning, run by automation with database-owner access."""
import os

import psycopg
from django.core.management.base import BaseCommand, CommandError
from psycopg import sql

from apps.commondata.dbroles import MIGRATE, RUNTIME, require, role_defaults


class Command(BaseCommand):
    help = "Enable TimescaleDB, provision the six logins and transfer existing kernel ownership."

    def handle(self, **options):
        dsn = os.environ.get("AGORA_PROVISION_DATABASE_URL")
        if not dsn:
            raise CommandError("AGORA_PROVISION_DATABASE_URL is required")
        with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(118, 1)")
            cursor.execute("SELECT current_user, current_database()")
            admin, database = cursor.fetchone()
            require(admin not in (*RUNTIME, MIGRATE), "Provisioning requires the database-owner login")
            cursor.execute("SELECT oid FROM pg_roles WHERE rolname = 'grafana_ro'")
            retired = cursor.fetchone()
            if retired:
                # The retired login should hold grants only. Never drop objects it owns.
                cursor.execute("""
                    SELECT EXISTS (
                        SELECT FROM pg_shdepend
                        WHERE refclassid = 'pg_authid'::regclass AND refobjid = %s AND deptype = 'o'
                    )
                """, retired)
                require(not cursor.fetchone()[0], "Retired Grafana login unexpectedly owns database objects")
                cursor.execute(sql.SQL("GRANT grafana_ro TO {} WITH SET TRUE").format(sql.Identifier(admin)))
                cursor.execute("DROP OWNED BY grafana_ro RESTRICT")
                cursor.execute("DROP ROLE grafana_ro")
            for role in (*RUNTIME, MIGRATE):
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if cursor.fetchone() is None:
                    password = os.environ.get(f"{role.upper()}_PASSWORD")
                    require(password, f"{role.upper()}_PASSWORD is required when creating {role}")
                    verifier = connection.pgconn.encrypt_password(
                        password.encode(), role.encode(), b"scram-sha-256",
                    ).decode()
                    cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(verifier),
                    ))
            role_defaults(cursor)
            cursor.execute("CREATE EXTENSION IF NOT EXISTS timescaledb WITH SCHEMA public")
            cursor.execute("""
                SELECT extversion, current_setting('timescaledb.license', true)
                FROM pg_extension WHERE extname = 'timescaledb'
            """)
            version, license_name = cursor.fetchone()
            self.stdout.write(f"TimescaleDB {version}, license={license_name}, compression="
                              f"{'unavailable' if license_name == 'apache' else 'edition-dependent'}")

            # On PG16 the role creator gets ADMIN, but needs SET to transfer ownership.
            cursor.execute(sql.SQL("GRANT agora_migrate TO {} WITH SET TRUE").format(sql.Identifier(admin)))
            cursor.execute(sql.SQL("REVOKE CREATE, TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
            cursor.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO agora_migrate").format(sql.Identifier(database)))
            cursor.execute("ALTER SCHEMA public OWNER TO agora_migrate")
            cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cursor.execute("""
                SELECT c.relname, CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relowner = current_user::regrole
                  AND c.relkind IN ('r', 'p', 'S')
                  AND NOT EXISTS (
                    SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                      AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i')))
                  )
            """)
            for name, kind in cursor.fetchall():
                cursor.execute(sql.SQL("ALTER {} public.{} OWNER TO agora_migrate").format(
                    sql.SQL(kind), sql.Identifier(name),
                ))
            cursor.execute("""
                SELECT p.oid::regprocedure::text FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public' AND p.proowner = current_user::regrole AND p.prokind = 'f'
                  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                    AND d.objid = p.oid AND d.deptype = 'e')
            """)
            for (signature,) in cursor.fetchall():
                cursor.execute(sql.SQL("ALTER FUNCTION {} OWNER TO agora_migrate").format(sql.SQL(signature)))
            cursor.execute("""
                SELECT p.oid::regprocedure::text FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public' AND p.proname = 'drop_chunks'
            """)
            for (signature,) in cursor.fetchall():
                cursor.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION {} FROM PUBLIC").format(sql.SQL(signature)))
                cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION {} TO agora_migrate").format(sql.SQL(signature)))
