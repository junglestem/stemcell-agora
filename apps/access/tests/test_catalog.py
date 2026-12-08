"""The role catalog's invariants, one assertion each. These are CI tests, not runtime hopes: a catalog change that breaks one cannot merge."""
from django.test import SimpleTestCase

from apps.access import catalog as cat

BASE = (cat.CATALOG_PATH).read_text()


class CatalogInvariantTests(SimpleTestCase):
    def setUp(self):
        self.catalog = cat.load()

    def test_the_shipped_catalog_has_no_invariant_problems(self):
        self.assertEqual(cat.invariant_problems(self.catalog), [])

    def test_delegation_is_closed_for_every_role(self):
        """Monotonicity: whoever may grant Y can grant everything Y can grant, so nobody can mint a role stronger than their own."""
        for role in self.catalog.roles.values():
            for granted in role.can_grant:
                self.assertLessEqual(self.catalog.roles[granted].can_grant, role.can_grant, f"{role.key} -> {granted}")

    def test_platform_powers_are_never_tenant_grantable(self):
        for role in self.catalog.roles.values():
            if role.scope == cat.TENANT:
                self.assertFalse({k for k in role.can_grant if self.catalog.roles[k].scope == cat.PLATFORM}, role.key)

    def test_platform_roles_never_reach_client_tokens(self):
        for role in self.catalog.roles.values():
            if role.scope == cat.PLATFORM:
                self.assertNotIn(role.module, self.catalog.audiences)

    def test_admin_does_not_imply_use(self):
        for key in ("agora.tenant_owner", "agora.tenant_admin"):
            role = self.catalog.roles[key]
            self.assertTrue(role.identity_class)
            self.assertTrue(all(p.startswith("identity.") for p in role.permissions), key)
            self.assertFalse(role.can_grant & {"agora.platform_admin", "agora.platform_support"})

    def test_tenant_admin_cannot_mint_identity_class_roles(self):
        self.assertFalse(self.catalog.roles["agora.tenant_admin"].can_grant & {"agora.tenant_owner", "agora.tenant_admin"})

    def test_there_are_no_deny_rules_and_no_ranks(self):
        for role in self.catalog.roles.values():
            self.assertFalse(hasattr(role, "deny") or hasattr(role, "rank"))

    def test_every_role_key_is_prefixed_by_its_module(self):
        for key, role in self.catalog.roles.items():
            self.assertTrue(key.startswith(role.module + "."))

    def test_the_detector_catches_each_broken_shape(self):
        """The invariant checks themselves must fail when they should."""
        escalating = BASE.replace('can_grant = ["agora.locations_manager", "agora.locations_viewer", "moab.*", "canopy.*"]\n\n# --- locations',
                                  'can_grant = ["agora.locations_manager", "agora.locations_viewer", "moab.*", "canopy.*", "agora.tenant_owner"]\n\n# --- locations')
        with self.assertRaises(cat.CatalogError):  # tenant_admin granting tenant_owner: owner's list is not inside admin's
            cat.parse(escalating)
        platform_leak = BASE.replace('can_grant = [\n  "agora.tenant_owner", "agora.tenant_admin", "agora.locations_manager", "agora.locations_viewer",\n  "moab.*", "canopy.*",\n]',
                                     'can_grant = [\n  "agora.tenant_owner", "agora.tenant_admin", "agora.platform_support", "agora.locations_manager", "agora.locations_viewer",\n  "moab.*", "canopy.*",\n]', 1)
        with self.assertRaises(cat.CatalogError):
            cat.parse(platform_leak)
        with self.assertRaises(cat.CatalogError):
            cat.parse(BASE.replace('"moab.*", "canopy.*",\n]\n\n[roles."agora.platform_support"]', '"moab.*", "nothing.*",\n]\n\n[roles."agora.platform_support"]', 1))
        with self.assertRaises(cat.CatalogError):
            cat.parse(BASE.replace('permissions = ["identity.view", "identity.invite", "identity.members.end"]\ncan_grant = ["agora.locations_manager"',
                                   'permissions = ["identity.view", "locations.manage"]\ncan_grant = ["agora.locations_manager"', 1))
