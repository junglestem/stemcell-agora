"""Test fixtures for the kernel, built ONLY through app services (never models), so a test exercises the same paths the UI does.

`World` is a platform tenant with one platform administrator, and a customer tenant, Acme, with a corporate root and two sites:

    platform (tenant)            acme (tenant)
      jungle (corporate)           Acme Corp (corporate)  <- olive: tenant_owner
        padmin: platform_admin       |-- North (site)
        psupport: platform_support   `-- South (site)
"""
from functools import lru_cache

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings

from apps.access import services as access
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


def member(actor, tenant, email: str, *roles, name: str = "", password: str = PASSWORD):
    """Invite `email` into `tenant` as `actor`, set a password, and grant each (node, role)."""
    access.invite_member(actor, tenant, email, name or email.split("@")[0].title())
    person = accounts.get_by_email(email)
    if password:
        accounts.set_password(person, password)
    for node, role in roles:
        access.grant_role(actor, person, node, role)
    return person


class World:
    def __init__(self):
        self.platform, self.platform_root = _tenant_and_root(access.bootstrap_platform("padmin@jungle.example", "Pat Admin", PASSWORD))
        self.padmin = accounts.get_by_email("padmin@jungle.example")
        self.psupport = member(self.padmin, self.platform, "psupport@jungle.example", (self.platform_root, "agora.platform_support"))
        self.acme = access.create_tenant(self.padmin, "Acme", "acme", "olive@acme.example", "Olive Owner")
        self.acme_root = tenancy.root_of(self.acme)
        self.olive = accounts.get_by_email("olive@acme.example")
        accounts.set_password(self.olive, PASSWORD)
        self.loc_north = locations.create_site(self.padmin, self.acme, "production_site", name="North", **ADDRESS)
        self.loc_south = locations.create_site(self.padmin, self.acme, "facility", name="South", **ADDRESS)
        self.north, self.south = self.loc_north.node, self.loc_south.node

    def second_tenant(self, slug="globex", owner="gina@globex.example"):
        tenant = access.create_tenant(self.padmin, slug.title(), slug, owner, "Gina Owner")
        accounts.set_password(accounts.get_by_email(owner), PASSWORD)
        return tenant, accounts.get_by_email(owner), tenancy.root_of(tenant)


def _tenant_and_root(result):
    tenant, _user = result
    return tenant, tenancy.root_of(tenant)
