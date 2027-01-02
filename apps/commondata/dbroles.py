"""Phase A role contract, using Canopy's effective-privilege verifier pattern."""
from django.core.management.base import CommandError

MIGRATE = "agora_migrate"
RUNTIME = ("agora_app", "agora_collector", "moab_ro", "moab_app", "canopy_app")
MIGRATION_CHECK_ROLES = ("agora_app", "agora_collector")
READ_ONLY = {"moab_ro"}
SCHEMA_ROLES = {
    "public": {"agora_app", "agora_collector", "moab_ro", "canopy_app"},
    "operational": {"agora_app", "agora_collector", "moab_ro", "canopy_app"},
    "financial": {"agora_app", "moab_ro"},
    "people": {"agora_app", "moab_ro"},
    "moab_local": {"moab_app"},
    "canopy_local": {"canopy_app"},
    "collector_secret": {"agora_app", "agora_collector"},
}
PATHS = {
    "agora_app": "public, operational, financial, people",
    "agora_collector": "public, operational, collector_secret",
    "moab_ro": "public, operational, financial, people",
    "moab_app": "moab_local",
    "canopy_app": "canopy_local, public, operational",
    MIGRATE: "public",
}

KERNEL = """
    access_grant moab_pinnedviewshare accounts_user accounts_membership accounts_resetcode
    auth_group auth_group_permissions auth_permission django_content_type django_session
    oauth2_provider_accesstoken oauth2_provider_application oauth2_provider_grant
    oauth2_provider_idtoken oauth2_provider_refreshtoken oauth2_provider_devicegrant breakglass_breakglassaccount
    core_loginattempt core_logotheme core_tenantlogo locations_location logs_logentry
    notifications_notificationevent notifications_notificationoptin
    oidc_clientprofile outbox_outboxmessage
    rules_decisiondefinition tenant_department tenancy_orgnode tenancy_tenant units_container units_pattern units_unit
    workflow_processdefinition workflow_processinstance
    intake_clientrecord intake_departmentchoice intake_integrationchoice
    intake_question intake_mutationreceipt intake_ratehit intake_workflowdocument
""".split()
AUDIT = "access_auditentry breakglass_breakglassevent workflow_advancereceipt tenancy_tenantsettingversion".split()
REGISTRY = """
    registry_metric registry_device_type registry_device registry_gateway registry_sensor
    registry_twin registry_twin_threshold
""".split()
CREDENTIALS = ["registry_device_credential", "registry_webhook_source"]
CONTACTS = ["registry_notification_target", "registry_notification_route"]
FACTS = ["facts_endpoint", "facts_fact", "facts_record_current"]
COLLECTOR_STATE = ["collector_state", "collector_run"]
# Count snapshot. The collector writes it. The web role records staged-read latency
# on the same row because moab_ro cannot write. Dedup counters are written by the capture engine.
VIEWS = [
    "v_shared_facts", "v_operational_facts",
    "v_shared_current_facts", "v_operational_current_facts",
    *(f"v_{table}" for table in REGISTRY),
    # The collector reads the deployment beat here. It has no grant on the settings table.
    "v_system_heartbeat",
]
DML = {"SELECT", "INSERT", "UPDATE", "DELETE"}
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
COLUMN_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
COMMAND_UPDATES = {
    "canopy_app": {"status", "published_at", "cancelled_at"},
    "agora_collector": {"status", "dispatched_at", "broker_acked_at", "device_acked_at", "last_error_class", "retry_count"},
}
# Auto tuning writes the rung. The worker cannot enable a row, retarget it, or edit credentials.
CADENCE_UPDATES = {
    "agora_collector": ("aligned_beat_seconds", "cadence_seconds"),
}
# The owner's beat or pin is saved in the web transaction. That save may move an
# ordinary deadline. The moment it takes effect is a row in the schedule history,
# which this role inserts. The collector still owns every other column on the
# state row.
DEADLINE_UPDATES = {
    # backoff_until is cleared when the owner toggles backoff, re-enables the
    # row, or pins a manual cadence. The collector still writes the wait.
    "agora_app": ("due_at", "backoff_until"),
}

CAPTURE_UPDATES = {"capture_evidence", "capture_credential_digest"}


def relation_grants(table):
    """Only listed relations receive privileges. Future migrations extend this map explicitly."""
    grants = {}

    def give(role, *privileges):
        grants.setdefault(role, set()).update(privileges)

    if table in {
        "moab_local.documents_document", "moab_local.documents_documenttable",
        "moab_local.leaderboard_boardstate", "moab_local.leaderboard_player",
        "moab_local.leaderboard_scoreevent", "moab_local.leaderboard_standing",
        "moab_local.shell_answervote", "moab_local.shell_queryhistory", "moab_local.shell_selectedcontext",
        "moab_local.shell_selectedpolicyversion", "moab_local.shell_pin", "moab_local.shell_boardstate",
        "moab_local.shell_userpreference", "moab_local.shell_queryplan",
        # Kept through the expand/contract overlap: the previous web build still reads it on /login.
        "moab_local.access_kiosksetting", "moab_local.shell_chessgame",
    }:
        give("moab_app", *DML)
    if table in KERNEL:
        give("agora_app", *DML)
    if table == "tenancy_tenantsettingversion":
        give("agora_app", "DELETE")
    if table in AUDIT:
        give("agora_app", "SELECT", "INSERT")
    if table in [*FACTS, *REGISTRY, *CONTACTS, *COLLECTOR_STATE, "telemetry_measurement"]:
        give("agora_app", "SELECT")
    if table == "django_migrations":
        for role in MIGRATION_CHECK_ROLES:
            give(role, "SELECT")
    if table == "collector_integration":
        give("agora_app", *DML)
        give("agora_collector", "SELECT")
    # The owner manages this list from the web process. The collector does not tune.
    if table == "composer_model":
        give("agora_app", *DML)
    if table == "v_system_heartbeat":
        give("agora_app", "SELECT")
        give("agora_collector", "SELECT")
    # The collector worker has no agora_app login. It records integration-health
    # events and the matching admin-log line, and it clears the event in place.
    # It does not create opt-ins. The log trigger limits retention deletes.
    if table == "notifications_notificationevent":
        give("agora_collector", "SELECT", "INSERT", "UPDATE")
    if table == "logs_logentry":
        give("agora_collector", "SELECT", "INSERT", "DELETE")
    if table == "collector_credential":
        give("agora_app", "SELECT", "INSERT", "UPDATE")
        give("agora_collector", "SELECT", "INSERT", "DELETE")
    if table == "collector_snapshot_schedule":
        give("agora_app", "SELECT", "UPDATE")
    if table == "collector_capture_state":
        give("agora_collector", "SELECT")
    if table == "collector_capture_stat":
        give("agora_app", "SELECT", "INSERT", "UPDATE")
        give("agora_collector", *DML)
    # A save, a dispatch observation, a mark, and a settlement each insert
    # the schedule that takes effect at that moment. The collector trims history.
    if table == "collector_schedule_revision":
        give("agora_app", "SELECT", "INSERT")
        give("agora_collector", "SELECT", "INSERT", "DELETE")
    # One row per endpoint per credited boundary. Retention deletes a row when
    # that endpoint's facts age out. The collector writes the credit and the
    # windowed snapshot. The web role reads.
    if table == "collector_compression_credit":
        give("agora_app", "SELECT")
        give("agora_collector", "SELECT", "INSERT", "DELETE")
    if table == "collector_secret.oauth_token":
        give("agora_app", "INSERT")
    if table == "collector_conformance_flag":
        give("agora_app", "SELECT")
    if table in {"collector_conformance_flag", "collector_conformance_pass"}:
        give("agora_collector", "SELECT", "INSERT", "UPDATE")
    if table == "quickbooks_source_request":
        give("agora_app", "SELECT", "INSERT", "DELETE")
        give("agora_collector", "SELECT", "UPDATE", "DELETE")
    if table in {"collector_settlement_spool", "collector_backoff_incident"}:
        give("agora_collector", *DML)
    if table in FACTS + COLLECTOR_STATE + ["registry_device_seen", "collector_secret.oauth_token"]:
        give("agora_collector", *DML)
    if table in REGISTRY + CREDENTIALS + ["control_endpoint", "control_command"]:
        give("agora_collector", "SELECT")
    if table == "telemetry_measurement":
        give("agora_collector", "INSERT")
    if table in REGISTRY + CREDENTIALS + CONTACTS + ["control_endpoint"]:
        give("canopy_app", *DML)
    if table == "control_command":
        give("canopy_app", "SELECT", "INSERT")
    if table == "control_command_audit":
        give("agora_app", "SELECT", "INSERT")
        give("canopy_app", "INSERT")
        give("agora_collector", "SELECT", "INSERT")
    if table in ["locations_location", "telemetry_measurement", "v_operational_facts"]:
        give("canopy_app", "SELECT")
    if table in [
        "v_shared_facts", "v_shared_current_facts", "v_operational_current_facts",
        "telemetry_measurement", *(f"v_{t}" for t in REGISTRY),
    ]:
        give("moab_ro", "SELECT")
    return grants


def role_defaults(cursor):
    cursor.execute("SELECT greatest(1, least(10, current_setting('max_connections')::integer / 4))")
    cap = cursor.fetchone()[0]
    for role in (*RUNTIME, MIGRATE):
        cursor.execute(f"ALTER ROLE {role} SET search_path = {PATHS[role]}")
        if role in READ_ONLY:
            cursor.execute(f"ALTER ROLE {role} CONNECTION LIMIT {cap}")
            cursor.execute(f"ALTER ROLE {role} SET default_transaction_read_only = on")
            cursor.execute(f"ALTER ROLE {role} SET lock_timeout = '2s'")
        if role in READ_ONLY or role in {"agora_app", "moab_app", "canopy_app"}:
            timeout = "15s" if role in READ_ONLY else "30s"
            cursor.execute(f"ALTER ROLE {role} SET statement_timeout = '{timeout}'")
            cursor.execute(f"ALTER ROLE {role} SET idle_in_transaction_session_timeout = '{timeout}'")


def managed_relations(cursor):
    cursor.execute("""
        SELECT c.oid, n.nspname, c.relname, c.relkind, pg_get_userbyid(c.relowner),
               parent_namespace.nspname, parent.relname, c.reloptions
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_depend seq ON seq.classid = 'pg_class'::regclass AND seq.objid = c.oid
            AND seq.refclassid = 'pg_class'::regclass AND seq.deptype IN ('a', 'i')
            AND c.relkind = 'S'
        LEFT JOIN pg_class parent ON parent.oid = seq.refobjid
        LEFT JOIN pg_namespace parent_namespace ON parent_namespace.oid = parent.relnamespace
        WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
        AND NOT EXISTS (
            SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                AND d.objid = c.oid AND d.deptype = 'e'
        )
    """, (list(SCHEMA_ROLES),))
    return cursor.fetchall()


def table_key(schema, table):
    return table if schema == "public" else f"{schema}.{table}"


def expected_grants(schema, table, kind, parent_schema, parent):
    if kind == "S":
        return {
            role: {"USAGE"} for role, privileges in relation_grants(table_key(parent_schema, parent)).items()
            if "INSERT" in privileges
        }
    return relation_grants(table_key(schema, table))


def apply_grants(connection):
    """Apply the explicit ACL map after migration, before the checker runs."""
    def quote(identifier):
        return '"' + identifier.replace('"', '""') + '"'
    with connection.cursor() as cursor:
        cursor.execute("GRANT USAGE ON SCHEMA collector_secret TO agora_migrate")
        for schema, roles in SCHEMA_ROLES.items():
            cursor.execute(f"REVOKE ALL ON SCHEMA {quote(schema)} FROM PUBLIC")
            if roles:
                cursor.execute(f"GRANT USAGE ON SCHEMA {quote(schema)} TO {', '.join(sorted(roles))}")
        for _, schema, table, kind, _, parent_schema, parent, _ in managed_relations(cursor):
            name = f"{quote(schema)}.{quote(table)}"
            object_type = "SEQUENCE" if kind == "S" else "TABLE"
            cursor.execute(f"REVOKE ALL ON {object_type} {name} FROM PUBLIC")
            if (schema, table) == ("public", "django_migrations"):
                continue
            for role, privileges in expected_grants(schema, table, kind, parent_schema, parent).items():
                cursor.execute(f"GRANT {', '.join(sorted(privileges))} ON {object_type} {name} TO {role}")
        # Apply the startup grant even if the managed-relation scan omits the table.
        cursor.execute("GRANT SELECT ON TABLE public.django_migrations TO " + ", ".join(MIGRATION_CHECK_ROLES))
        for role, columns in COMMAND_UPDATES.items():
            cursor.execute(f"GRANT UPDATE ({', '.join(sorted(columns))}) ON public.control_command TO {role}")
        for role, columns in CADENCE_UPDATES.items():
            cursor.execute(
                f"GRANT UPDATE ({', '.join(sorted(columns))}) ON public.collector_integration TO {role}"
            )
        for role, columns in DEADLINE_UPDATES.items():
            cursor.execute(
                f"GRANT UPDATE ({', '.join(sorted(columns))}) ON public.collector_state TO {role}"
            )
        cursor.execute(
            f"GRANT UPDATE ({', '.join(sorted(CAPTURE_UPDATES))}) ON public.collector_capture_state TO agora_collector"
        )
        cursor.execute("GRANT SELECT (integration_key) ON collector_secret.oauth_token TO agora_app")
        # The worker reads the integration's node only to attach the health event. Not the rest of the org row.
        cursor.execute("GRANT SELECT (id, tenant_id) ON public.tenancy_orgnode TO agora_collector")
        # Keep ownership for DDL while stripping the owner's ordinary secret-read privileges.
        cursor.execute("REVOKE ALL ON TABLE collector_secret.oauth_token FROM agora_migrate")
        cursor.execute("REVOKE ALL ON SCHEMA collector_secret FROM agora_migrate")


def require(condition, message):
    if not condition:
        raise CommandError(message)


def verify_migration_history_access(cursor, role):
    cursor.execute("SELECT has_table_privilege(%s, 'public.django_migrations', 'SELECT')", (role,))
    require(cursor.fetchone() == (True,), f"{role} lacks SELECT on public.django_migrations")


def verify_catalog(connection):
    """Verify effective privileges (including inherited and PUBLIC ACLs)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_role")
        require(cursor.fetchone()[0] == MIGRATE, "Catalog verification requires agora_migrate")
        for role in (*RUNTIME, MIGRATE):
            cursor.execute("""
                SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole,
                       rolreplication, rolconnlimit, coalesce(rolconfig, ARRAY[]::text[]),
                       EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid),
                       has_database_privilege(rolname, current_database(), 'TEMP,CREATE')
                FROM pg_roles WHERE rolname = %s
            """, (role,))
            row = cursor.fetchone()
            require(row and row[0] and not any(row[1:6]) and not row[8] and (role == MIGRATE or not row[9]),
                    f"Unsafe or missing database role: {role}")
            defaults = dict(setting.split("=", 1) for setting in row[7])
            require(defaults.get("search_path") == PATHS[role], f"Unexpected search_path for {role}")
            if role in READ_ONLY:
                cursor.execute("SELECT current_setting('max_connections')::integer / 4")
                require(0 < row[6] <= cursor.fetchone()[0] and all(
                    defaults.get(key) == value for key, value in {
                        "default_transaction_read_only": "on", "statement_timeout": "15s",
                        "lock_timeout": "2s", "idle_in_transaction_session_timeout": "15s",
                    }.items()
                ), f"Unsafe read-only defaults for {role}")
        cursor.execute("""
            SELECT setting.setrole::regrole::text FROM pg_db_role_setting setting
            WHERE setting.setdatabase = (SELECT oid FROM pg_database WHERE datname = current_database())
              AND (setting.setrole = 0 OR setting.setrole IN
                   (SELECT oid FROM pg_roles WHERE rolname = ANY(%s)))
        """, ([*RUNTIME, MIGRATE],))
        require(not cursor.fetchall(), "Unexpected database-specific role defaults")
        cursor.execute("""
            SELECT nspname FROM pg_namespace
            WHERE left(nspname, 3) <> 'pg_' AND left(nspname, 13) <> '_timescaledb_'
              AND nspname NOT IN ('information_schema', 'timescaledb_information', 'timescaledb_experimental')
        """)
        schemas = {row[0] for row in cursor.fetchall()}
        require(schemas == SCHEMA_ROLES.keys(), f"Unexpected schema inventory: {sorted(schemas)}")
        for schema, roles in SCHEMA_ROLES.items():
            for role in RUNTIME:
                cursor.execute("SELECT has_schema_privilege(%s, %s, 'USAGE'), has_schema_privilege(%s, %s, 'CREATE')",
                               (role, schema, role, schema))
                require(cursor.fetchone() == (role in roles, False), f"Unexpected schema ACL: {role} on {schema}")

        for role in MIGRATION_CHECK_ROLES:
            verify_migration_history_access(cursor, role)

        relations = managed_relations(cursor)
        names = {table_key(schema, table) for _, schema, table, _, _, _, _, _ in relations}
        required = {
            *KERNEL, *AUDIT, *REGISTRY, *CREDENTIALS, *CONTACTS, *FACTS, *COLLECTOR_STATE, *VIEWS,
            "django_migrations", "registry_device_seen", "collector_integration", "collector_capture_stat", "collector_capture_state",
            "collector_schedule_revision", "collector_compression_credit",
            "collector_conformance_flag", "collector_conformance_pass", "composer_model",
            "quickbooks_source_request", "collector_backoff_incident",
            "collector_secret.oauth_token", "collector_credential",
            "telemetry_measurement", "control_endpoint", "control_command", "control_command_audit",
        }
        require(required <= names, f"Missing relations: {sorted(required - names)}")
        for oid, schema, table, kind, owner, parent_schema, parent, options in relations:
            key = table_key(schema, table)
            require(owner == MIGRATE, f"Unexpected owner of {key}: {owner}")
            if key in VIEWS:
                require(options and "security_barrier=true" in options and "security_invoker=true" not in options,
                        f"Unsafe view options on {key}")
                verify_view_dependencies(cursor, oid, key)
            expected = expected_grants(schema, table, kind, parent_schema, parent)
            function = "has_sequence_privilege" if kind == "S" else "has_table_privilege"
            privileges = ("USAGE", "SELECT", "UPDATE") if kind == "S" else TABLE_PRIVILEGES
            for role in RUNTIME:
                cursor.execute(f"SELECT p FROM unnest(%s::text[]) p WHERE {function}(%s, %s, p)",
                               (list(privileges), role, oid))
                actual = {row[0] for row in cursor.fetchall()}
                require(actual == expected.get(role, set()), f"Unexpected relation ACL: {role} on {key}: {actual}")
                if kind != "S":
                    verify_columns(cursor, role, oid, key, actual)
        secret_oid = next(oid for oid, schema, table, *_ in relations
                          if schema == "collector_secret" and table == "oauth_token")
        cursor.execute("""
            SELECT has_schema_privilege(current_user, 'collector_secret', 'USAGE'),
                   has_table_privilege(current_user, %s, 'SELECT')
        """, (secret_oid,))
        require(cursor.fetchone() == (False, False), "Migration login has ordinary secret-read privileges")
        cursor.execute("""
            SELECT n.nspname, p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = ANY(%s) AND p.prosecdef
              AND (has_function_privilege('moab_ro', p.oid, 'EXECUTE')
                OR EXISTS (SELECT FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner)))
                           WHERE grantee = 0 AND privilege_type = 'EXECUTE'))
        """, (list(SCHEMA_ROLES),))
        require(not cursor.fetchall(), "Unsafe SECURITY DEFINER function grants")
        cursor.execute("""
            SELECT FROM pg_default_acl WHERE defaclrole = current_user::regrole AND defaclnamespace = 0
        """)
        require(not cursor.fetchall(), "Unscoped default ACL for agora_migrate")


def verify_columns(cursor, role, oid, key, table_privileges):
    cursor.execute("""
        SELECT attname, p FROM pg_attribute CROSS JOIN unnest(%s::text[]) p
        WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped
            AND has_column_privilege(%s, attrelid, attnum, p)
    """, (list(COLUMN_PRIVILEGES), oid, role))
    actual = {(column, privilege) for column, privilege in cursor.fetchall() if privilege not in table_privileges}
    expected = set()
    if key == "control_command":
        expected.update({(column, "UPDATE") for column in COMMAND_UPDATES.get(role, ())})
    if key == "collector_integration":
        expected.update({(column, "UPDATE") for column in CADENCE_UPDATES.get(role, ())})
    if key == "collector_state":
        expected.update({(column, "UPDATE") for column in DEADLINE_UPDATES.get(role, ())})
    if key == "collector_secret.oauth_token" and role == "agora_app":
        expected.add(("integration_key", "SELECT"))
    if key == "collector_capture_state" and role == "agora_collector":
        expected.update((column, "UPDATE") for column in CAPTURE_UPDATES)
    if key == "tenancy_orgnode" and role == "agora_collector":
        expected.update({("id", "SELECT"), ("tenant_id", "SELECT")})
    require(actual == expected, f"Unexpected column ACL: {role} on {key}: {actual}")


def verify_view_dependencies(cursor, oid, name):
    cursor.execute("""
        WITH RECURSIVE deps(oid) AS (
            SELECT %s::oid
            UNION
            SELECT d.refobjid FROM deps
            JOIN pg_rewrite r ON r.ev_class = deps.oid
            JOIN pg_depend d ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass
            WHERE d.refclassid = 'pg_class'::regclass
        )
        SELECT n.nspname, c.relname FROM deps
        JOIN pg_class c ON c.oid = deps.oid JOIN pg_namespace n ON n.oid = c.relnamespace
    """, (oid,))
    allowed = {name}
    if name in {"v_shared_facts", "v_operational_facts"}:
        allowed.update((*FACTS, "v_shared_facts", "collector_integration", "tenancy_orgnode", "tenancy_tenant"))
    elif name in {"v_shared_current_facts", "v_operational_current_facts"}:
        allowed.update((
            *FACTS, "v_shared_current_facts", "facts_record_current",
            "collector_integration", "tenancy_orgnode", "tenancy_tenant",
        ))
    elif name == "v_system_heartbeat":
        allowed.update(("tenancy_tenantsettingversion", "tenancy_tenant"))
    else:
        allowed.add(name.removeprefix("v_"))
    require(all(schema == "public" and table in allowed for schema, table in cursor.fetchall()),
            f"Unexpected view dependency on {name}")
