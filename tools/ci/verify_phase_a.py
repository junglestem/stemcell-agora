"""Exercise the provisioner and migration job on the disposable CI database."""
import json
import os
import secrets
from select import select
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from cryptography.fernet import Fernet
from psycopg import errors

ROLES = ("agora_migrate", "agora_app", "agora_collector", "moab_ro", "moab_app", "canopy_app")


def manage(*args, env, succeeds=True):
    result = subprocess.run([sys.executable, "manage.py", *args], env=env, check=succeeds, capture_output=not succeeds)
    if not succeeds and result.returncode == 0:
        raise AssertionError(f"{args} unexpectedly succeeded")
    return result


def verify_collector_startup(env):
    with psycopg.connect(env["AGORA_COLLECTOR_DATABASE_URL"]) as connection:
        seeded, enabled = connection.execute("""
            SELECT count(*), count(*) FILTER (WHERE enabled)
            FROM public.collector_integration
        """).fetchone()
    assert seeded and enabled == 0, f"Expected a disabled collector catalog, got {seeded} rows and {enabled} enabled"

    with subprocess.Popen([sys.executable, "manage.py", "run_collector"], env=env,
                          stdout=subprocess.PIPE, text=True) as worker:
        try:
            # herd-box1 (jstem-devops) can spend half a minute starting one
            # manage.py process. 15s false-fails that box while this process is
            # still importing and has not exited.
            if not select([worker.stdout], [], [], 120)[0]:
                raise AssertionError("Collector did not report startup within 120s")
            startup = worker.stdout.readline().strip()
            assert startup == f"collector started with {seeded} disabled integrations", startup
            assert worker.poll() is None
        finally:
            worker.terminate()


def assert_tune_schema(url):
    """0019 and 0020 exist only after migrate_agora, which runs as agora_migrate."""
    expected = {
        "model_override", "tuned_model", "tune_state", "tuned_at", "tune_due_at", "bakeoff",
        "tune_generation", "override_generation", "tune_clear_generation",
    }
    with psycopg.connect(url) as connection:
        names = {row[0] for row in connection.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'collector_integration'
              AND column_name = ANY(%s)
        """, (list(expected),))}
        applied = {row[0] for row in connection.execute("""
            SELECT name FROM django_migrations
            WHERE app = 'commondata' AND name = ANY(%s)
        """, (["0019_integration_model", "0020_tune_generation"],))}
    if names != expected or applied != {"0019_integration_model", "0020_tune_generation"}:
        raise AssertionError(
            f"migrate_agora did not apply the tune schema: columns={sorted(names)} migrations={sorted(applied)}"
        )


def assert_denied(connection, statement):
    try:
        connection.execute(statement)
    except errors.InsufficientPrivilege:
        return
    raise AssertionError(f"Unexpected privilege: {statement}")


def main():
    administrator_url = os.environ["DATABASE_URL"]
    endpoint = urlsplit(administrator_url).netloc.rsplit("@", 1)[1]
    database = urlsplit(administrator_url).path
    passwords = {role: secrets.token_hex(24) for role in ROLES}
    urls = {role: f"postgresql://{role}:{password}@{endpoint}{database}" for role, password in passwords.items()}
    provision = dict(os.environ, AGORA_PROVISION_DATABASE_URL=administrator_url,
                     **{f"{role.upper()}_PASSWORD": password for role, password in passwords.items()})
    migrate = dict(os.environ, DATABASE_URL=urls["agora_migrate"])
    web = dict(os.environ, AGORA_APP_DATABASE_URL=urls["agora_app"], MOAB_RO_DATABASE_URL=urls["moab_ro"],
               MOAB_APP_DATABASE_URL=urls["moab_app"], CANOPY_APP_DATABASE_URL=urls["canopy_app"])

    collector = {key: value for key, value in os.environ.items()
                 if key not in {"DATABASE_URL", "COLLECTOR_VAULT_KEY"}}
    collector["AGORA_COLLECTOR_DATABASE_URL"] = urls["agora_collector"]
    # Huey runs in this process only. The web and migrate environments above stay on the web role,
    # which does not read REDIS_URL. The sandbox sidecar is redis:6379 and publishes no host port.
    collector["AGORA_PROCESS_ROLE"] = "collector"
    collector["REDIS_URL"] = os.environ.get("REDIS_URL", "redis://redis:6379/0")

    # Exercise ownership transfer on a populated migration history first.
    manage("migrate", "locations", "--noinput", env=os.environ)
    with psycopg.connect(administrator_url) as connection:
        connection.execute("CREATE ROLE grafana_ro LOGIN")
        connection.execute("GRANT USAGE ON SCHEMA public TO grafana_ro")
        connection.execute("GRANT SELECT ON public.locations_location TO grafana_ro")
    manage("provision_db_roles", env=provision)
    with psycopg.connect(administrator_url) as connection:
        assert connection.execute("SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro'").fetchone() is None
    manage("migrate", "--check", "--database", "agora_app", env=web, succeeds=False)
    manage("migrate_agora", env=migrate)
    manage("migrate_agora", env=migrate)
    assert_tune_schema(urls["agora_migrate"])
    with psycopg.connect(urls["agora_migrate"]) as connection:
        assert connection.execute("SELECT to_regclass('canopy_local.canopy_generated_dashboard')").fetchone() == (None,)
    with psycopg.connect(urls["agora_app"], autocommit=True) as connection:
        assert_denied(connection, "ALTER TABLE public.collector_integration ADD COLUMN tune_probe text")
    manage("verify_db_roles", "--catalog", env=migrate)
    manage("migrate", "--check", "--database", "agora_app", env=web)
    manage("verify_db_roles", "--aliases", env=web)
    manage("migrate", "--check", "--database", "agora_collector", env=collector)
    manage("verify_db_roles", "--aliases", env=dict(web, MOAB_RO_DATABASE_URL=urls["canopy_app"]), succeeds=False)

    for role, runtime_env in (("agora_app", web), ("agora_collector", collector)):
        with psycopg.connect(urls["agora_migrate"], autocommit=True) as connection:
            connection.execute(f"REVOKE SELECT ON public.django_migrations FROM {role}")
        message = f"{role} lacks SELECT on public.django_migrations".encode()
        assert message in manage("verify_db_roles", "--catalog", env=migrate, succeeds=False).stderr
        if role == "agora_app":
            assert message in manage("verify_db_roles", "--aliases", env=web, succeeds=False).stderr
        manage("migrate_agora", env=migrate)
        manage("migrate", "--check", "--database", role, env=runtime_env)

    manage("bootstrap_tenant", "--tenant-name", "Sandbox", "--owner-email", "owner@example.test",
           "--owner-name", "Sandbox Owner", env=dict(web, AGORA_BOOTSTRAP_PASSWORD=secrets.token_hex(24)))
    with psycopg.connect(urls["agora_app"], autocommit=True) as connection:
        node = connection.execute("SELECT id FROM tenancy_orgnode").fetchone()[0]
    manage("seed_collector_config", "--org-node-id", str(node), env=web)
    manage("evaluate_thresholds", env=web)
    verify_collector_startup(collector)
    # Schema is already applied by migrate_agora as agora_migrate, and agora_app
    # cannot ALTER. Stage as the database owner, then run the web process: a
    # sidecar first enable and a sidecar Auto-tune, each finished by one tick.
    # Composer settings and moab_ro are that process's. The provider call is
    # patched inside the handoff; this probe has no live composer credential.
    # This enables GitHub, so it runs after the collector's disabled-catalog check.
    shell = "import runpy; runpy.run_path('tools/ci/web_tune_handoff.py', run_name='__main__')"
    manage("shell", "-c", shell, env=dict(os.environ, HANDOFF_STEP="stage"))
    manage("shell", "-c", shell, env=dict(
        web,
        COMPOSER_API_KEY="present",
        COMPOSER_MODEL="test/default",
        COLLECTOR_VAULT_KEY=Fernet.generate_key().decode(),
        HANDOFF_STEP="tick",
    ))
    with psycopg.connect(urls["agora_app"], autocommit=True) as connection:
        connection.execute("""
            INSERT INTO collector_integration (integration_key, org_node_id, rbac_domain)
            VALUES ('sandbox', %s, 'operational')
        """, (node,))
    company, first_site, other_node = uuid4(), uuid4(), uuid4()
    with psycopg.connect(urls["agora_app"]) as connection:
        for child, parent, kind, name in (
            (company, node, "company", "Client company"),
            (first_site, company, "site", "First site"),
            (other_node, company, "site", "Second site"),
        ):
            connection.execute("""
                INSERT INTO tenancy_orgnode (id, kind, name, is_active, created_at, parent_id, tenant_id)
                SELECT %s, %s, %s, true, now(), id, tenant_id
                FROM tenancy_orgnode WHERE id = %s
            """, (child, kind, name, parent))
    with psycopg.connect(urls["agora_collector"]) as connection:
        for fact_node in (first_site, other_node):
            for domain, published in (
                ("operational", True), ("operational", False), ("financial", False),
                ("people", False), ("customer_service", False), ("sales_marketing", False),
            ):
                endpoint_id = connection.execute("""
                    INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category, public)
                    VALUES ('sandbox', %s, %s, %s, 'sandbox', %s) RETURNING id
                """, (f"{domain}-{published}", fact_node, domain, published)).fetchone()[0]
                connection.execute("""
                    INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                    VALUES (%s, 'sample', now(), 'settled', '{}')
                """, (endpoint_id,))
    with psycopg.connect(urls["moab_ro"]) as connection:
        assert connection.execute("SELECT count(*) FROM v_shared_facts").fetchone() == (0,)
        grants = {"operations": {"read": [str(first_site)]},
                  "finance": {"read": [str(other_node)], "update": [str(first_site)]},
                  "human_resources": {"read": [str(first_site)]},
                  "customer_service": {"read": [str(first_site)]},
                  "sales_marketing": {"read": [str(other_node)]}}
        connection.execute("""
            SELECT set_config('app.fact_grants', %s, true),
                   set_config('app.public_only', 'false', true)
        """, (json.dumps(grants),))
        granted = {
            ("operations", first_site), ("finance", other_node), ("human_resources", first_site),
            ("customer_service", first_site), ("sales_marketing", other_node),
        }
        assert set(connection.execute("SELECT rbac_domain, org_node_id FROM v_shared_facts")) == granted
        connection.execute("SELECT set_config('app.public_only', 'true', true)")
        assert set(connection.execute("SELECT rbac_domain, org_node_id FROM v_shared_facts")) == granted
        connection.commit()
        assert connection.execute("SELECT count(*) FROM v_shared_facts").fetchone() == (0,)

    with psycopg.connect(urls["moab_ro"], autocommit=True) as connection:
        assert connection.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        connection.execute("SET default_transaction_read_only = off")
        assert connection.execute("SELECT count(*) FROM telemetry_measurement").fetchone() == (0,)
        assert_denied(connection, "INSERT INTO telemetry_measurement (sensor_id, metric, ts, value) VALUES (1, 'x', now(), 1)")
        assert_denied(connection, "CREATE TEMP TABLE scratch (id integer)")
        assert_denied(connection, "SELECT * FROM collector_secret.oauth_token")
    with psycopg.connect(urls["canopy_app"], autocommit=True) as connection:
        assert connection.execute("SELECT count(*) FROM v_operational_facts").fetchone() == (0,)
        connection.autocommit = False
        connection.execute("""
            SELECT set_config('app.fact_grants', %s, true),
                   set_config('app.public_only', 'false', true)
        """, (json.dumps(grants),))
        assert set(connection.execute("SELECT org_node_id FROM v_operational_facts")) == {(first_site,)}
        connection.execute("SELECT set_config('app.fact_grants', %s, true)",
                           (json.dumps({"operations": {"read": [str(company)]}}),))
        assert set(connection.execute("SELECT org_node_id FROM v_operational_facts")) == {
            (first_site,), (other_node,),
        }
        connection.commit()
        connection.autocommit = True
        assert_denied(connection, "SELECT * FROM facts_fact")
        assert_denied(connection, "SELECT * FROM registry_device_seen")
        assert_denied(connection, "UPDATE control_command SET parameters = '{}'")
        assert_denied(connection, "SELECT * FROM collector_secret.oauth_token")
    with psycopg.connect(urls["agora_collector"], autocommit=True) as connection:
        assert connection.execute("SELECT count(*) FROM collector_secret.oauth_token").fetchone() == (0,)
        assert_denied(connection, "UPDATE accounts_user SET is_active = false")
        assert_denied(connection, "INSERT INTO control_command DEFAULT VALUES")
        connection.execute("""
            INSERT INTO telemetry_measurement (sensor_id, metric, ts, value)
            VALUES (1, 'x', timestamp with time zone '2026-01-01 00:00:00+00', 1)
            ON CONFLICT DO NOTHING
        """)
    with psycopg.connect(urls["agora_app"], autocommit=True) as connection:
        assert connection.execute("""
            SELECT org_node_id, rbac_domain, enabled
            FROM collector_integration WHERE integration_key = 'websites'
        """).fetchone() == (node, "operations", False)
    with psycopg.connect(urls["agora_collector"]) as connection:
        for dataset, domain, published, record in (
            ("http", "operational", True, "public"),
            ("http", "financial", False, "private finance"),
            ("verdict", "operational", False, "private operations"),
        ):
            endpoint = connection.execute(
                """INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category, public)
                   VALUES ('websites', %s, %s, %s, 'sandbox', %s) RETURNING id""",
                (dataset, node, domain, published),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                   VALUES (%s, %s, now(), 'settled', '{}')""", (endpoint, record),
            )
    manage("shell", "-c", (
        "from datetime import timedelta; from django.utils.timezone import now; "
        "from apps.accounts.services import get_by_email; "
        "from apps.commondata.services import moab_read_grants, moab_website_facts; "
        "since = now()-timedelta(days=1); "
        "grants = moab_read_grants(get_by_email('owner@example.test')); "
        "assert [row[0] for row in moab_website_facts(dataset='http', since=since, "
        "grants=grants)] == ['public']; "
        "assert [row[0] for row in moab_website_facts(dataset='verdict', since=since, "
        "grants=grants)] == ['private operations']; "
        "assert moab_website_facts(dataset='verdict', since=since, grants=()) == []"
    ), env=web)

    with psycopg.connect(administrator_url, autocommit=True) as connection:
        # A single test measurement is inside the disposable sandbox only.
        assert connection.execute("""
            SELECT count(*) FROM timescaledb_information.chunks
            WHERE hypertable_name = 'telemetry_measurement'
        """).fetchone() == (1,)
        connection.execute("GRANT SELECT (verification_digest) ON registry_webhook_source TO moab_ro")
        manage("verify_db_roles", "--catalog", env=migrate, succeeds=False)


if __name__ == "__main__":
    main()
