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

    def test_kernel_roles_never_reach_client_tokens(self):
        """The `agora` module (owner, admin, locations) is not an audience, so none of its roles can appear in a token or the feed."""
        self.assertNotIn("agora", self.catalog.audiences)
        for role in self.catalog.roles.values():
            if role.module == "agora":
                self.assertNotIn(role.module, self.catalog.audiences)

    def test_no_role_reaches_across_tenants_and_none_sits_above_the_tenant_owner(self):
        """Issue #21: no platform layer. The role table has no scope or reach, and the owner can grant every role any role can grant."""
        owner = self.catalog.roles["agora.tenant_owner"]
        for role in self.catalog.roles.values():
            self.assertLessEqual(role.can_grant, owner.can_grant, role.key)
            self.assertFalse(hasattr(role, "scope") or hasattr(role, "reach_all"), role.key)

    def test_admin_does_not_imply_use(self):
        for key in ("agora.tenant_owner", "agora.tenant_admin"):
            role = self.catalog.roles[key]
            self.assertTrue(role.identity_class)
            # identity.* plus application-configuration permissions (units.*, issue #52); never a business-use permission
            self.assertTrue(all(p.startswith(("identity.", *cat.CONFIG_PREFIXES)) for p in role.permissions), key)
            self.assertFalse({p for p in role.permissions if p.startswith(("locations.", "moab.", "canopy."))}, key)

    def test_application_configuration_is_read_by_both_admin_tiers_and_authored_by_the_owner_alone(self):
        owner, admin = self.catalog.roles["agora.tenant_owner"], self.catalog.roles["agora.tenant_admin"]
        self.assertLessEqual({"units.view", "units.manage"}, owner.permissions)
        self.assertIn("units.view", admin.permissions)
        self.assertNotIn("units.manage", admin.permissions)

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
        with self.assertRaises(cat.CatalogError):  # a can_grant entry that names no role
            cat.parse(BASE.replace('"moab.*", "canopy.*",\n]\n\n[roles."agora.tenant_admin"]', '"moab.*", "nothing.*",\n]\n\n[roles."agora.tenant_admin"]', 1))
        with self.assertRaises(cat.CatalogError):
            cat.parse(BASE.replace('permissions = ["identity.view", "identity.invite", "identity.members.end", "units.view"]\ncan_grant = ["agora.locations_manager"',
                                   'permissions = ["identity.view", "locations.manage"]\ncan_grant = ["agora.locations_manager"', 1))
