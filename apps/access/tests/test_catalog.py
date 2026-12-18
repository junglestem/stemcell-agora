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

    def test_the_tenant_owner_is_single_global_full_crud_and_holds_everything_by_grant(self):
        """No role can grant the owner seat; it carries every permission any role carries (no hidden feature, no bypass flag)."""
        owner = self.catalog.roles["agora.tenant_owner"]
        vocabulary = {p for r in self.catalog.roles.values() for p in r.permissions}
        self.assertEqual(owner.permissions, vocabulary)
        self.assertEqual(owner.placement, "corporate")
        for role in self.catalog.roles.values():
            self.assertNotIn("agora.tenant_owner", role.can_grant, role.key)

    def test_application_configuration_is_read_by_both_admin_tiers_and_authored_by_the_owner_alone(self):
        owner, admin = self.catalog.roles["agora.tenant_owner"], self.catalog.roles["agora.tenant_admin"]
        self.assertLessEqual({"units.view", "units.manage"}, owner.permissions)
        self.assertIn("units.view", admin.permissions)
        self.assertNotIn("units.manage", admin.permissions)

    def test_owner_only_permissions_are_held_by_no_one_else(self):
        for role in self.catalog.roles.values():
            if role.key != "agora.tenant_owner":
                self.assertFalse(role.permissions & cat.OWNER_ONLY_PERMISSIONS, role.key)

    def test_the_tenant_admin_tier_matches_the_model(self):
        """Read-only configuration and logs; global business-data CRUD; export of business data and nothing about code or configs."""
        admin = self.catalog.roles["agora.tenant_admin"]
        self.assertEqual(admin.placement, "corporate")  # global: held once, at the root
        self.assertLessEqual({"data.view", "data.update", "data.create", "data.delete", "data.export", "config.view", "logs.view"}, admin.permissions)
        self.assertFalse(admin.permissions & {"config.manage", "config.export"})

    def test_a_site_manager_is_the_admin_scoped_to_one_site_with_read_elsewhere_and_no_export(self):
        manager, admin = self.catalog.roles["agora.site_manager"], self.catalog.roles["agora.tenant_admin"]
        self.assertEqual(manager.placement, "tenant_site")
        self.assertEqual(manager.permissions, admin.permissions - {"data.export", "units.view"})  # no export; Units (#52) are read by the owner and administrator only
        self.assertEqual(manager.tenant_read, frozenset({"data.view"}))

    def test_a_site_user_reads_and_writes_but_never_creates_or_deletes(self):
        user = self.catalog.roles["agora.site_user"]
        self.assertEqual(user.permissions, frozenset({"data.view", "data.update"}))
        self.assertEqual(user.tenant_read, frozenset({"data.view"}))

    def test_clients_are_read_only_full_stop(self):
        clients = [r for r in self.catalog.roles.values() if r.side == "client"]
        self.assertEqual({r.key for r in clients}, {"agora.client_manager", "agora.client_site_user"})
        for role in clients:
            self.assertEqual(role.permissions, frozenset({"data.view"}), role.key)
            self.assertFalse(role.tenant_read or role.can_grant or role.identity_class, role.key)
        self.assertEqual(self.catalog.roles["agora.client_manager"].placement, "company")
        self.assertEqual(self.catalog.roles["agora.client_site_user"].placement, "client_site")

    def test_every_right_override_is_a_narrow_tenant_side_role(self):
        rights = {k: r for k, r in self.catalog.roles.items() if k.startswith("agora.right_")}
        self.assertEqual({k.split("_", 1)[1] for k in rights}, {"view", "update", "create", "delete", "operations_read"})
        for key, role in rights.items():
            self.assertEqual(role.side, "tenant", key)
            self.assertFalse(role.can_grant, key)
            self.assertFalse(role.permissions & (cat.OWNER_ONLY_PERMISSIONS | {"data.export", "identity.invite"}), key)

    def test_the_envelope_holds_in_the_catalog_every_grantable_role_is_inside_its_granters_permissions(self):
        for role in self.catalog.roles.values():
            for granted in role.can_grant:
                self.assertLessEqual(self.catalog.roles[granted].permissions, role.permissions, f"{role.key} -> {granted}")

    def test_no_tier_can_mint_a_tier_above_itself(self):
        self.assertFalse(self.catalog.roles["agora.tenant_admin"].can_grant & {"agora.tenant_owner", "agora.tenant_admin"})
        self.assertFalse(self.catalog.roles["agora.site_manager"].can_grant & {"agora.tenant_owner", "agora.tenant_admin", "agora.site_manager"})
        self.assertFalse(self.catalog.roles["agora.site_manager"].can_grant & {"agora.client_manager", "agora.client_site_user"})  # clients are the administrators'

    def test_there_are_no_deny_rules_and_no_ranks(self):
        for role in self.catalog.roles.values():
            self.assertFalse(hasattr(role, "deny") or hasattr(role, "rank"))

    def test_every_role_key_is_prefixed_by_its_module(self):
        for key, role in self.catalog.roles.items():
            self.assertTrue(key.startswith(role.module + "."))

    def test_the_removed_roles_are_gone(self):
        for key in ("agora.locations_manager", "agora.locations_viewer", "moab.owner"):
            self.assertIsNone(self.catalog.role(key))

    def test_the_detector_catches_each_broken_shape(self):
        """The invariant checks themselves must fail when they should."""

        def broken(old, new):
            self.assertIn(old, BASE)
            with self.assertRaises(cat.CatalogError):
                cat.parse(BASE.replace(old, new, 1))

        # an administrator who can grant the owner seat
        admin_block = BASE[BASE.index('[roles."agora.tenant_admin"]'):BASE.index('[roles."agora.site_manager"]')]
        manager_block = BASE[BASE.index('[roles."agora.site_manager"]'):BASE.index('[roles."agora.site_user"]')]
        client_block = BASE[BASE.index('[roles."agora.client_manager"]'):BASE.index('[roles."agora.client_site_user"]')]
        site_user_block = BASE[BASE.index('[roles."agora.site_user"]'):BASE.index("# --- per-user rights overrides")]

        broken(admin_block, admin_block.replace('"agora.site_manager",', '"agora.site_manager", "agora.tenant_owner",', 1))  # grants the owner seat
        broken(admin_block, admin_block.replace('"agora.site_manager",', '"agora.site_manager", "nothing.*",', 1))  # a can_grant entry that names no role
        broken(admin_block, admin_block.replace('"agora.site_manager",', '"agora.site_manager", "canopy.viewer",', 1))  # the superseded app ladders are not offered
        broken(admin_block, admin_block.replace('"agora.site_manager",', '"agora.site_manager", "moab.*",', 1))
        broken(admin_block, admin_block.replace('"config.view", "logs.view",', '"config.view", "config.manage", "logs.view",', 1))  # an owner-only permission
        broken(manager_block, manager_block.replace('"data.view", "data.update", "data.create", "data.delete",', '"data.view",', 1))  # the envelope: it grants a right it lacks
        broken(client_block, client_block.replace('permissions = ["data.view"]', 'permissions = ["data.view", "data.update"]', 1))  # a client that can write
        broken(client_block, client_block.replace('placement = "company"', 'placement = "any"', 1))  # a client role on tenant nodes
        broken(site_user_block, site_user_block.replace('placement = "tenant_site"', 'placement = "any"', 1))  # a tenant role on client nodes
        broken(site_user_block, site_user_block.replace('tenant_read = ["data.view"]', 'tenant_read = ["data.update"]', 1))  # tenant-wide read that is not read
