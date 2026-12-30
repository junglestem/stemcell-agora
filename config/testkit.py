"""Test fixtures for the kernel, built ONLY through app services (never models), so a test exercises the same paths the UI does.

`World` is one tenant, Acme, provisioned the way a deploy does it (`access.bootstrap_tenant`), with a corporate root and two sites:

    acme (tenant)
      Acme Corp (corporate)  <- olive: tenant_owner
        |-- North (site)
        `-- South (site)

The tenant owner is global full CRUD and single (stemcell-agora#48); there is no authority above them, so there is no fixture for one. `second_tenant` adds a second, unrelated tenant to
exercise the hard tenant boundary.
"""
from functools import lru_cache
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase
from psycopg import sql

from apps.access import services as access
from apps.access.models import Grant
from apps.accounts import services as accounts
from apps.locations import services as locations
from apps.tenancy import services as tenancy

PASSWORD = "correct horse battery staple 42"
ADDRESS = dict(address_line1="1 Mill Road", city="Boise", region="ID", postal_code="83702", country="US", timezone="America/Boise")


@lru_cache(maxsize=1)
def test_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def oauth2_provider_settings(**extra) -> dict:
    """OAUTH2_PROVIDER for tests: the real settings plus a throwaway signing key (generated in memory, never written), pinned to the
    PRODUCTION posture (https redirect URIs only) so a developer's DEBUG=1 environment cannot change what the tests prove."""
    return {**settings.OAUTH2_PROVIDER, "OIDC_RSA_PRIVATE_KEY": test_key_pem(), "ALLOWED_REDIRECT_URI_SCHEMES": ["https"], **extra}


def user(email: str, name: str = "", password: str = PASSWORD):
    return accounts.create_user(email, name or email.split("@")[0].title(), password)


def stored_grant(person, node, role: str):
    """A `canopy.*` / `moab.*` row exactly as one stored BEFORE Option A (nothing can grant these any more; they are not migrated). Written
    straight to the table, which is the only way such a row can exist now. It shows in the legacy `grants` claim and nothing else."""
    return Grant.objects.create(user=person, node=node, role=role, granted_by=None)


def member(actor, tenant, email: str, *roles, name: str = "", password: str = PASSWORD):
    """Invite `email` into `tenant` as `actor`, set a password, and grant each (node, role). A `canopy.*` / `moab.*` role is written as a
    stored legacy row (`stored_grant`): the catalog no longer lets anyone grant them."""
    access.invite_member(actor, tenant, email, name or email.split("@")[0].title())
    person = accounts.get_by_email(email)
    if password:
        accounts.set_password(person, password)
    for node, role in roles:
        if role.split(".")[0] in access.audiences():
            stored_grant(person, node, role)
        else:
            access.grant_role(actor, person, node, role)
    return person


def crud(node):
    """The rights overrides that together give read / write / create / delete business data at `node` and below: what the retired
    locations manager carried, expressed as the model's own per-user rights (stemcell-agora#48)."""
    return [(node, role) for role in ("agora.right_update", "agora.right_create", "agora.right_delete")]


class World:
    def __init__(self):
        self.acme, self.olive = access.bootstrap_tenant("Acme", "acme", "olive@acme.example", "Olive Owner", PASSWORD)
        self.acme_root = tenancy.root_of(self.acme)
        self.loc_north = locations.create_site(self.olive, self.acme, "production_site", name="North", **ADDRESS)
        self.loc_south = locations.create_site(self.olive, self.acme, "facility", name="South", **ADDRESS)
        self.north, self.south = self.loc_north.node, self.loc_south.node

    def second_tenant(self, slug="globex", owner="gina@globex.example"):
        tenant, gina = access.provision_tenant(slug.title(), slug, owner, "Gina Owner", PASSWORD)
        return tenant, gina, tenancy.root_of(tenant)


class RealCommitTestCase(TransactionTestCase):
    """Flush FK-dependent tables and suspend truncation guards only during test teardown."""

    def _fixture_teardown(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT n.nspname, c.relname, t.tgname
                FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE (t.tgtype & 32) = 32 AND t.tgenabled = 'O'
                  AND t.tgfoid IN ('agora_forbid_change'::regproc, 'agora_forbid_delete'::regproc)
            """)
            guards = cursor.fetchall()
            for schema, table, trigger in guards:
                cursor.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(
                    sql.Identifier(schema, table), sql.Identifier(trigger),
                ))

        flush = connection.ops.sql_flush

        def cascade_flush(style, tables, *, reset_sequences=False, allow_cascade=False):
            return flush(style, tables, reset_sequences=reset_sequences, allow_cascade=True)

        try:
            with patch.object(connection.ops, "sql_flush", cascade_flush):
                super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for schema, table, trigger in guards:
                    cursor.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(
                        sql.Identifier(schema, table), sql.Identifier(trigger),
                    ))


def github_fixture_dates(moment):
    """Source dates for tests that synthesize a complete GitHub capture."""
    stamp = moment.isoformat()
    return {
        "updated_at": stamp, "created_at": stamp, "started_at": stamp,
        "commit": {"committer": {"date": stamp}},
    }
