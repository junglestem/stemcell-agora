"""Option A (owner ruling, Dec 9, 2026; docs/schema/claims-v1.md): the effective tier and rights ride the claims and the feed.

One builder (`apps.oidc.claims.ClaimsBuilder`) feeds the ID token, /userinfo and the feed row, so these tests check the builder against the
permission model and then check that every carrier says the same thing and that entitlement follows the audience's reach."""
from django.test import TestCase

from apps.access import resolver
from apps.access import services as access
from apps.access.models import Grant
from apps.locations import services as locations
from apps.oidc.claims import claims_for
from config import testkit
from config.testkit import ADDRESS, member

from . import support
from .support import ReferenceCache, with_issuer_key
from .test_backchannel import LOGIN_CLIENTS, validate


CANOPY_WITH_CREDENTIALS = """
[[clients]]
id = "canopy-creds"
name = "Canopy identity cache with login data"
kind = "sync"
audience = "canopy"
scopes = ["sync:read", "sync:credentials"]
"""


def ids(*nodes):
    return sorted(str(n.pk) for n in nodes)


@with_issuer_key
class OptionAWorld(TestCase):
    @classmethod
    def setUpTestData(cls):
        w = cls.w = testkit.World()
        cls.eagle = locations.create_company(w.olive, w.acme, "Eagle Foods")
        cls.dock = locations.create_client_site(w.olive, cls.eagle, name="Eagle Dock", **ADDRESS)
        cls.yard = locations.create_client_site(w.olive, cls.eagle, name="Eagle Yard", **ADDRESS)
        cls.bridge = locations.create_company(w.olive, w.acme, "Bridge Co")
        cls.bdock = locations.create_client_site(w.olive, cls.bridge, name="Bridge Dock", **ADDRESS)
        cls.admin = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        cls.mgr = member(w.olive, w.acme, "mia@acme.example", (w.north, "agora.site_manager"))
        cls.user = member(w.olive, w.acme, "uma@acme.example", (w.north, "agora.site_user"))
        cls.cmgr = member(w.olive, w.acme, "cam@eagle.example", (cls.eagle, "agora.client_manager"))
        cls.cuser = member(w.olive, w.acme, "cy@eagle.example", (cls.dock.node, "agora.client_site_user"))
        cls.nobody = member(w.olive, w.acme, "nan@acme.example")
        cls.every_node = [w.acme_root, w.north, w.south, cls.eagle, cls.dock.node, cls.yard.node, cls.bridge, cls.bdock.node]

    def setUp(self):
        self.secrets = support.register_clients()
        from apps.oidc import clients

        self.secrets.update({a.client_id: a.secret for a in clients.apply(clients.parse(LOGIN_CLIENTS + CANOPY_WITH_CREDENTIALS))})

    def claim(self, user, audience):
        return claims_for(user, audience)

    def sync_token_for(self, client_id):
        scope = "sync:read sync:credentials" if client_id != "canopy-sync" else "sync:read"  # the shared fixture's Canopy cache holds no credentials
        response = support.client_credentials(self.client, client_id, self.secrets[client_id], scope)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]


class TierAndRightsByAudienceTests(OptionAWorld):
    def test_the_tenant_owner_and_the_tenant_administrator_are_in_both_audiences_view_only(self):
        for user, tier in ((self.w.olive, "tenant_owner"), (self.admin, "tenant_admin")):
            for audience in ("canopy", "moab"):
                claims = self.claim(user, audience)
                self.assertEqual((claims["tier"], claims["rights"]), (tier, {"view": ids(*self.every_node)}), (user.email, audience))

    def test_the_owner_needs_no_app_grant_for_any_of_it(self):
        self.assertEqual(Grant.objects.filter(user=self.w.olive).count(), 1)  # bootstrap grants the seat and nothing else
        for audience in ("canopy", "moab"):
            self.assertEqual(self.claim(self.w.olive, audience)["grants"], {})

    def test_site_managers_site_users_and_client_users_are_absent_from_canopy(self):
        for user in (self.mgr, self.user, self.cmgr, self.cuser, self.nobody):
            claims = self.claim(user, "canopy")
            self.assertEqual((claims["tier"], claims["rights"], claims["grants"]), ("", {}, {}), user.email)

    def test_moab_reaches_every_tier_that_can_read_restricted_to_the_nodes_they_read(self):
        w = self.w
        everything = ids(*self.every_node)
        expected = {
            self.mgr: ("site_manager", everything),  # a tenant account reads every node (tier governs level, not reachability)
            self.user: ("site_user", everything),
            self.cmgr: ("client_manager", ids(self.eagle, self.dock.node, self.yard.node)),  # their company and its sites, nothing else
            self.cuser: ("client_site_user", ids(self.dock.node)),  # the assigned site only
        }
        for user, (tier, view) in expected.items():
            claims = self.claim(user, "moab")
            self.assertEqual((claims["tier"], claims["rights"]), (tier, {"view": view}), user.email)
        self.assertEqual(self.claim(self.nobody, "moab")["tier"], "")
        self.assertNotIn(str(w.south.pk), self.claim(self.cuser, "moab")["rights"]["view"])

    def test_no_write_verb_is_ever_shown_to_either_audience(self):
        for user in (self.w.olive, self.admin, self.mgr, self.user, self.cmgr, self.cuser):
            for audience in ("canopy", "moab"):
                self.assertLessEqual(set(self.claim(user, audience)["rights"]), {"view"}, (user.email, audience))

    def test_an_unknown_audience_reaches_nobody(self):
        self.assertEqual(self.claim(self.w.olive, "elsewhere")["tier"], "")

    def test_a_deactivated_user_or_one_whose_membership_ended_gets_nothing(self):
        from apps.accounts import services as accounts

        w = self.w
        gone = member(w.olive, w.acme, "gone@acme.example", (w.acme_root, "agora.tenant_admin"))
        accounts.set_active(gone, False)
        left = member(w.olive, w.acme, "left@acme.example", (w.acme_root, "agora.tenant_admin"))
        access.end_membership(w.olive, w.acme, left)
        for user in (gone, left):
            for audience in ("canopy", "moab"):
                claims = self.claim(user, audience)
                self.assertEqual((claims["tier"], claims["rights"], claims["grants"]), ("", {}, {}), (user.email, audience))

    def test_a_site_created_later_reaches_the_owner_and_the_site_manager_with_no_regrant(self):
        w = self.w
        east = locations.create_site(w.olive, w.acme, "facility", name="East", **ADDRESS).node
        self.assertIn(str(east.pk), self.claim(w.olive, "canopy")["rights"]["view"])
        self.assertIn(str(east.pk), self.claim(self.mgr, "moab")["rights"]["view"])  # tenant-wide read


class RightsComeFromTheEffectivePermissionTests(OptionAWorld):
    """`rights` is `Authority.permissions_at` for every node: inheritance, tenant_read, per-user overrides and the client cut-down."""

    def full(self, user):
        return resolver.AccessResolver().access_for(user.pk)

    def test_the_resolver_agrees_with_the_authority_for_every_user_and_every_node(self):
        for user in (self.w.olive, self.admin, self.mgr, self.user, self.cmgr, self.cuser, self.nobody):
            _tier, rights = self.full(user)
            authority = access.authority(user)
            for verb, permission in (("view", "data.view"), ("update", "data.update"), ("create", "data.create"), ("delete", "data.delete")):
                held = sorted(str(n.pk) for n in self.every_node if authority.has_permission(n, permission))
                self.assertEqual(rights.get(verb, []), held, (user.email, verb))

    def test_the_tiers_write_where_the_model_says(self):
        w = self.w
        self.assertEqual(self.full(self.admin)[1]["delete"], ids(*self.every_node))  # global CRUD, client sites included
        self.assertEqual(self.full(self.mgr)[1]["delete"], ids(w.north))  # CRUD at their own site only
        self.assertEqual(self.full(self.user)[1]["update"], ids(w.north))
        self.assertEqual(self.full(self.user)[1]["create"], [])  # write, not create, not delete
        for client in (self.cmgr, self.cuser):
            self.assertEqual({v for v, nodes in self.full(client)[1].items() if nodes}, {"view"})

    def test_a_per_user_override_is_visible_in_the_rights(self):
        w = self.w
        access.grant_role(w.olive, self.user, w.south, "agora.right_create")
        tier, rights = self.full(self.user)
        self.assertEqual((tier, rights["create"], rights["update"]), ("site_user", ids(w.south), ids(w.north)))

    def test_a_grant_forced_onto_a_client_account_cannot_write(self):
        Grant.objects.create(user=self.cuser, node=self.w.acme_root, role="agora.tenant_admin")  # as if forced into the table
        tier, rights = self.full(self.cuser)
        self.assertEqual(tier, "client_site_user")
        self.assertEqual({v for v, nodes in rights.items() if nodes}, {"view"})
        self.assertEqual(rights["view"], ids(*self.every_node))

    def test_the_highest_tier_held_wins(self):
        w = self.w
        both = member(w.olive, w.acme, "both@acme.example", (w.north, "agora.site_user"), (w.north, "agora.site_manager"))
        self.assertEqual(self.full(both)[0], "site_manager")


class StoredAppRolesTests(OptionAWorld):
    def test_a_stored_app_row_adds_no_node_and_entitles_nobody(self):
        w = self.w
        legacy = member(w.olive, w.acme, "legacy@acme.example", (w.acme_root, "moab.operator"), (w.north, "canopy.admin"))
        for audience, role in (("moab", "moab.operator"), ("canopy", "canopy.admin")):
            claims = self.claim(legacy, audience)
            self.assertIn(role, claims["grants"])  # still read, for a consumer that has not moved
            self.assertEqual((claims["tier"], claims["rights"]), ("", {}), audience)
        cache = ReferenceCache()
        cache.pull(self.client, self.sync_token("moab-sync"))
        self.assertIsNone(cache.users[str(legacy.pk)]["password_hash"])
        self.assertIsNone(cache.login("legacy@acme.example", testkit.PASSWORD))
        self.assertEqual(validate(self.client, "moab-login", self.secrets["moab-login"], "legacy@acme.example", testkit.PASSWORD).status_code, 400)

    def test_a_stored_row_does_not_widen_the_nodes_of_a_tier(self):
        w = self.w
        before = self.claim(self.cuser, "moab")["rights"]
        testkit.stored_grant(self.cuser, w.acme_root, "moab.operator")
        self.assertEqual(self.claim(self.cuser, "moab")["rights"], before)
        self.assertEqual(before, {"view": ids(self.dock.node)})

    def sync_token(self, client_id):
        return self.sync_token_for(client_id)


class EveryCarrierSaysTheSameTests(OptionAWorld):
    def sync_token(self, client_id):
        response = support.client_credentials(self.client, client_id, self.secrets[client_id], "sync:read")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]

    def test_the_id_token_userinfo_and_the_feed_row_carry_the_same_tier_and_rights(self):
        for email, audience in (("olive@acme.example", "canopy"), ("olive@acme.example", "moab"), ("mia@acme.example", "moab"), ("cy@eagle.example", "moab")):
            self.client.logout()
            support.sign_in(self.client, email)
            token = support.login_and_tokens(self.client, email, audience, self.secrets)
            claims = support.verified_claims(self.client, token["id_token"])
            info = self.client.get("/userinfo/", **support.bearer(token["access_token"])).json()
            cache = ReferenceCache()
            cache.pull(self.client, self.sync_token(f"{audience}-sync"))
            row = cache.claims(claims["sub"])
            self.assertTrue(claims["tier"], email)
            for key in ("tier", "rights", "grants"):
                self.assertEqual((info[key], row[key]), (claims[key], claims[key]), (email, audience, key))

    def test_a_user_outside_the_audiences_reach_carries_an_empty_tier_and_empty_rights_in_every_carrier(self):
        support.sign_in(self.client, "mia@acme.example")
        # a site manager is not a Canopy user: the web client would sign them in (the session is Agora's), the claims say nothing about reach
        token = support.login_and_tokens(self.client, "mia@acme.example", "canopy", self.secrets)
        claims = support.verified_claims(self.client, token["id_token"])
        self.assertEqual((claims["tier"], claims["rights"], claims["grants"]), ("", {}, {}))
        cache = ReferenceCache()
        cache.pull(self.client, self.sync_token("canopy-sync"))
        row = cache.users[str(self.mgr.pk)]
        self.assertEqual((row["tier"], row["rights"], row["password_hash"]), ("", {}, None))

    def test_discovery_advertises_the_new_claims(self):
        supported = self.client.get("/.well-known/openid-configuration").json()["claims_supported"]
        self.assertTrue({"tier", "rights", "grants"} <= set(supported))


class EntitlementFollowsReachTests(OptionAWorld):
    def test_the_back_channel_password_check_follows_reach(self):
        accepted = {
            ("olive@acme.example", "canopy"), ("olive@acme.example", "moab"), ("adam@acme.example", "canopy"), ("adam@acme.example", "moab"),
            ("mia@acme.example", "moab"), ("uma@acme.example", "moab"), ("cam@eagle.example", "moab"), ("cy@eagle.example", "moab"),
        }
        for email in ("olive@acme.example", "adam@acme.example", "mia@acme.example", "uma@acme.example", "cam@eagle.example", "cy@eagle.example", "nan@acme.example"):
            for audience in ("canopy", "moab"):
                status = validate(self.client, f"{audience}-login", self.secrets[f"{audience}-login"], email, testkit.PASSWORD).status_code
                self.assertEqual(status, 200 if (email, audience) in accepted else 400, (email, audience))

    def test_the_credential_in_the_feed_follows_reach_and_an_empty_grants_map_does_not_withhold_it(self):
        for audience, hashed in (("canopy", {"olive@acme.example", "adam@acme.example"}),
                                 ("moab", {"olive@acme.example", "adam@acme.example", "mia@acme.example", "uma@acme.example", "cam@eagle.example", "cy@eagle.example"})):
            cache = ReferenceCache()
            cache.pull(self.client, self.sync_token_for(f"{audience}-sync" if audience == "moab" else "canopy-creds"))
            with_hash = {u["email"] for u in cache.users.values() if u["password_hash"]}
            self.assertEqual(with_hash & {u.email for u in (self.w.olive, self.admin, self.mgr, self.user, self.cmgr, self.cuser, self.nobody)}, hashed, audience)
            self.assertEqual(cache.users[str(self.w.olive.pk)]["grants"], {})  # no grants, and still entitled

    def test_the_reset_endpoint_follows_reach(self):
        from apps.outbox.models import OutboxMessage

        path = "/backchannel/password-reset/request/"
        for email, audience, queued in (("olive@acme.example", "canopy", 1), ("mia@acme.example", "canopy", 0), ("mia@acme.example", "moab", 1), ("cy@eagle.example", "moab", 1)):
            OutboxMessage.objects.all().delete()
            response = self.client.post(path, {"client_id": f"{audience}-login", "client_secret": self.secrets[f"{audience}-login"], "email": email})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(OutboxMessage.objects.filter(kind="reset-code").count(), queued, (email, audience))
