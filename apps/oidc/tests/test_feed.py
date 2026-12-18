"""The ruling-5 identity feed: one-directional, authenticated, pull-based, honest about every write."""
from django.db import connection, transaction
from django.test import TestCase

from apps.access import services as access
from apps.accounts import services as accounts
from apps.oidc import services as oidc
from apps.oidc.models import FeedChange
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import member

from . import support
from .support import ReferenceCache, bearer, with_issuer_key


@with_issuer_key
class FeedTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.secrets = support.register_clients()
        self.ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "moab.operator"), (w.north, "canopy.viewer"))
        self.bob = member(w.olive, w.acme, "bob@acme.example", (w.north, "agora.site_manager"), (w.north, "moab.viewer"))
        self.nogrants = member(w.olive, w.acme, "nogrants@acme.example")
        self.token = self.sync_token("moab-sync", "sync:read sync:credentials")

    def sync_token(self, client_id, scope):
        response = support.client_credentials(self.client, client_id, self.secrets[client_id], scope)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]

    def feed(self, token=None, **params):
        return self.client.get("/sync/v1/feed", params, **bearer(token or self.token))

    def synced(self, token=None):
        cache = ReferenceCache()
        cache.pull(self.client, token or self.token)
        return cache


class FeedAuthTests(FeedTestCase):
    def test_no_token_or_a_bad_token_is_401(self):
        self.assertEqual(self.client.get("/sync/v1/feed").status_code, 401)
        self.assertEqual(self.feed("garbage").status_code, 401)

    def test_the_feed_needs_the_read_scope(self):
        credentials_only = self.sync_token("moab-sync", "sync:credentials")
        self.assertEqual(self.feed(credentials_only).status_code, 401)

    def test_a_signed_in_users_access_token_is_not_a_feed_credential(self):
        support.sign_in(self.client, "ann@acme.example")
        user_token = support.login_and_tokens(self.client, "ann@acme.example", "moab", self.secrets)["access_token"]
        self.assertEqual(self.feed(user_token).status_code, 401)

    def test_a_web_client_cannot_obtain_a_client_credentials_token(self):
        response = support.client_credentials(self.client, "moab", self.secrets["moab"], "sync:read")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("access_token", response.json())

    def test_a_sync_client_cannot_request_scopes_outside_its_declaration(self):
        response = support.client_credentials(self.client, "canopy-sync", self.secrets["canopy-sync"], "sync:read sync:credentials")
        self.assertEqual(response.status_code, 400)

    def test_it_is_read_only_no_write_verb_exists(self):
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.client, method)("/sync/v1/feed", **bearer(self.token)).status_code, 405, method)

    def test_responses_are_not_cacheable(self):
        self.assertEqual(self.feed()["Cache-Control"], "no-store")

    def test_bad_paging_parameters_are_a_400(self):
        for params in ({"after": "x"}, {"after": "-1"}, {"limit": "many"}):
            self.assertEqual(self.feed(**params).status_code, 400, params)


class FeedContentTests(FeedTestCase):
    def test_a_full_pull_carries_tenants_nodes_and_users_with_effective_audience_filtered_grants(self):
        w = self.w
        cache = self.synced()
        self.assertEqual({t["slug"] for t in cache.tenants.values()}, {"acme"})
        self.assertEqual(set(cache.tenants[str(w.acme.pk)]), {"id", "slug", "name", "is_active"})  # the contract's tenant object: no platform flag
        self.assertEqual({n["name"] for n in cache.nodes.values() if n["tenant"] == str(w.acme.pk)}, {"Acme", "North", "South"})
        root = cache.nodes[str(w.acme_root.pk)]
        self.assertEqual((root["kind"], root["parent"]), ("corporate", None))
        self.assertEqual(cache.nodes[str(w.north.pk)]["parent"], str(w.acme_root.pk))
        self.assertEqual(cache.users[str(self.ann.pk)]["grants"], {"moab.operator": sorted(str(n.pk) for n in (w.acme_root, w.north, w.south))})
        self.assertEqual(cache.users[str(self.bob.pk)]["grants"], {"moab.viewer": [str(w.north.pk)]})
        for user in cache.users.values():
            self.assertFalse([r for r in user["grants"] if not r.startswith("moab.")], "only the audience's own roles")

    def test_the_canopy_feed_is_filtered_to_canopy(self):
        token = self.sync_token("canopy-sync", "sync:read")
        cache = self.synced(token)
        self.assertEqual(cache.users[str(self.ann.pk)]["grants"], {"canopy.viewer": [str(self.w.north.pk)]})
        self.assertEqual(cache.users[str(self.bob.pk)]["grants"], {})

    def test_feed_claims_equal_token_claims_for_every_user(self):
        """ONE claims builder: the cache cannot disagree with what a token says."""
        cache = self.synced()
        for email in ("ann@acme.example", "bob@acme.example"):
            self.client.logout()
            support.sign_in(self.client, email)
            claims = support.verified_claims(self.client, support.login_and_tokens(self.client, email, "moab", self.secrets)["id_token"])
            self.assertEqual(cache.claims(claims["sub"]), {k: claims[k] for k in ("sub", "email", "name", "grants", "tier", "rights")})

    def test_password_hashes_only_with_the_credentials_scope_and_only_for_entitled_active_users(self):
        w = self.w
        cache = self.synced()
        self.assertTrue(cache.users[str(self.ann.pk)]["password_hash"].startswith("pbkdf2_sha256$"))
        self.assertIsNone(cache.users[str(self.nogrants.pk)]["password_hash"])  # no access in this audience: no credential check data
        self.assertTrue(cache.users[str(w.olive.pk)]["password_hash"].startswith("pbkdf2_sha256$"))  # the owner holds no app role, and is in reach
        read_only = self.synced(self.sync_token("moab-sync", "sync:read"))
        self.assertTrue(all(u["password_hash"] is None for u in read_only.users.values()))
        invited = accounts.create_user("pending@acme.example", "Pending")  # never chose a password
        access.invite_member(w.olive, w.acme, invited.email, "Pending")
        testkit.stored_grant(invited, w.north, "moab.viewer")
        self.assertIsNone(self.synced().users[str(invited.pk)]["password_hash"])

    def test_cached_login_works_from_the_cache_alone_and_refuses_the_right_people(self):
        w = self.w
        cache = self.synced()
        self.assertEqual(cache.login("ann@acme.example", testkit.PASSWORD)["sub"], str(self.ann.pk))
        self.assertIsNone(cache.login("ann@acme.example", "wrong password here"))
        self.assertIsNone(cache.login("nogrants@acme.example", testkit.PASSWORD))  # no access in this app
        access.set_user_active(w.olive, self.bob, False)
        cache.pull(self.client, self.token)
        self.assertIsNone(cache.login("bob@acme.example", testkit.PASSWORD))
        self.assertFalse(cache.users[str(self.bob.pk)]["is_active"])

    def test_the_feed_never_includes_the_break_glass_account(self):
        from apps.breakglass import services as bg

        bg.provision("x" * 32)
        body = self.feed().content.decode()
        self.assertNotIn("breakglass", body)


class FeedPagingTests(FeedTestCase):
    def test_paging_in_small_pages_converges_on_the_same_cache_as_one_big_pull(self):
        whole = self.synced()
        paged = ReferenceCache()
        pages = 0
        while True:
            response = self.feed(after=paged.cursor, limit=2)
            page = response.json()
            paged.apply(page)
            pages += 1
            if not page["has_more"]:
                break
        self.assertGreater(pages, 2)
        self.assertEqual((paged.users, paged.nodes, paged.tenants), (whole.users, whole.nodes, whole.tenants))

    def test_replaying_a_page_is_harmless(self):
        cache = self.synced()
        snapshot = (dict(cache.users), dict(cache.nodes), dict(cache.tenants))
        page = self.feed(after=0).json()
        cache.apply(page)
        cache.apply(page)
        self.assertEqual((cache.users, cache.nodes, cache.tenants), snapshot)

    def test_the_cursor_is_monotonic_and_an_empty_pull_stands_still(self):
        first = self.feed().json()
        again = self.feed(after=first["next_cursor"]).json()
        self.assertEqual((again["users"], again["nodes"], again["tenants"], again["has_more"], again["next_cursor"]), ([], [], [], False, first["next_cursor"]))

    def test_a_cursor_beyond_the_head_is_visible_to_the_client(self):
        page = self.feed(after=10**9).json()
        self.assertLess(page["head"], 10**9)  # the signal a client uses to detect a restored issuer
        self.assertEqual((page["users"], page["has_more"]), ([], False))

    def test_a_cache_resets_when_the_epoch_changes(self):
        from apps.oidc.models import FeedState

        cache = self.synced()
        stale = dict(cache.users)
        FeedState.objects.update(epoch="00000000-0000-0000-0000-000000000001")
        cache.users["ghost"] = {"sub": "ghost"}
        cache.pull(self.client, self.token)
        self.assertNotIn("ghost", cache.users)
        self.assertEqual(set(cache.users), set(stale))

    def test_signing_in_does_not_create_feed_traffic(self):
        head = oidc.feed_head()
        support.sign_in(self.client, "ann@acme.example")
        self.assertEqual(oidc.feed_head(), head)  # last_login is not feed data


class FeedChangeTests(FeedTestCase):
    def test_an_incremental_pull_returns_exactly_what_changed(self):
        w = self.w
        cache = self.synced()
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        page = self.feed(after=cache.cursor).json()
        self.assertEqual([u["sub"] for u in page["users"]], [str(self.bob.pk)])
        self.assertEqual(page["users"][0]["grants"], {"moab.operator": [str(w.south.pk)], "moab.viewer": [str(w.north.pk)]})

    def test_a_new_site_reaches_corporate_holders_with_no_regrant_and_not_site_holders(self):
        from apps.locations import services as locations

        w = self.w
        cache = self.synced()
        east = locations.create_site(w.olive, w.acme, "facility", name="East", **testkit.ADDRESS).node
        cache.pull(self.client, self.token)
        self.assertIn(str(east.pk), cache.nodes)
        self.assertIn(str(east.pk), cache.users[str(self.ann.pk)]["grants"]["moab.operator"])
        self.assertNotIn(str(east.pk), cache.users[str(self.bob.pk)]["grants"]["moab.viewer"])

    def test_revocation_and_membership_end_propagate(self):
        w = self.w
        cache = self.synced()
        access.revoke_role(w.olive, self.bob, w.north, "moab.viewer")
        cache.pull(self.client, self.token)
        self.assertEqual(cache.users[str(self.bob.pk)]["grants"], {})
        access.end_membership(w.olive, w.acme, self.ann)
        cache.pull(self.client, self.token)
        self.assertEqual((cache.users[str(self.ann.pk)]["grants"], cache.users[str(self.ann.pk)]["tenants"]), ({}, []))

    def test_deactivation_clears_grants_hash_and_membership_list_but_keeps_the_user(self):
        cache = self.synced()
        access.set_user_active(self.w.olive, self.ann, False)
        cache.pull(self.client, self.token)
        row = cache.users[str(self.ann.pk)]
        self.assertEqual((row["is_active"], row["grants"], row["password_hash"], row["tenants"]), (False, {}, None, []))

    def test_a_retired_tenant_and_site_propagate(self):
        from apps.locations import services as locations

        w = self.w
        cache = self.synced()
        locations.archive_location(w.olive, w.loc_south)
        cache.pull(self.client, self.token)
        self.assertFalse(cache.nodes[str(w.south.pk)]["is_active"])
        self.assertNotIn(str(w.south.pk), cache.users[str(self.ann.pk)]["grants"]["moab.operator"])
        tenancy.set_tenant_active(w.acme, False)
        cache.pull(self.client, self.token)
        self.assertFalse(cache.tenants[str(w.acme.pk)]["is_active"])
        self.assertEqual(cache.users[str(self.ann.pk)]["grants"], {})

    def test_pseudonymizing_a_name_propagates_and_the_sub_is_unchanged(self):
        cache = self.synced()
        access.rename_user(self.w.olive, self.bob, "Former employee 7")
        cache.pull(self.client, self.token)
        self.assertEqual((cache.users[str(self.bob.pk)]["name"], cache.users[str(self.bob.pk)]["sub"]), ("Former employee 7", str(self.bob.pk)))


class FeedHonestyTests(FeedTestCase):
    """S0 finding: a write that bypasses the services layer was invisible to the feed. The database triggers close that."""

    def test_writes_that_bypass_every_service_still_reach_the_feed(self):
        from apps.access.models import Grant
        from apps.accounts.models import User
        from apps.tenancy.models import OrgNode

        w = self.w
        cache = self.synced()
        Grant.objects.create(user=self.nogrants, node=w.north, role="moab.viewer")  # ORM, no policy, no audit
        cache.pull(self.client, self.token)
        self.assertEqual(cache.users[str(self.nogrants.pk)]["grants"], {"moab.viewer": [str(w.north.pk)]})
        with connection.cursor() as cur:
            cur.execute("DELETE FROM access_grant WHERE user_id = %s", [self.bob.pk])  # raw SQL
        cache.pull(self.client, self.token)
        self.assertEqual(cache.users[str(self.bob.pk)]["grants"], {})
        User.objects.filter(pk=self.ann.pk).update(is_active=False)  # queryset update: no save(), no signal
        cache.pull(self.client, self.token)
        self.assertFalse(cache.users[str(self.ann.pk)]["is_active"])
        OrgNode.objects.filter(pk=w.south.pk).update(is_active=False)
        cache.pull(self.client, self.token)
        self.assertFalse(cache.nodes[str(w.south.pk)]["is_active"])

    def test_positions_are_assigned_in_commit_order_under_an_advisory_lock(self):
        with connection.cursor() as cur:
            cur.execute("SELECT prosrc FROM pg_proc WHERE proname = 'agora_feed_touch'")
            self.assertIn("pg_advisory_xact_lock", cur.fetchone()[0])  # taken BEFORE the insert, held to commit
        with transaction.atomic():
            testkit.stored_grant(self.nogrants, self.w.north, "moab.viewer")
            testkit.stored_grant(self.nogrants, self.w.south, "moab.viewer")
        with transaction.atomic():
            access.revoke_role(self.w.olive, self.nogrants, self.w.south, "moab.viewer")
        seqs = list(FeedChange.objects.order_by("seq").values_list("seq", flat=True))
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))

    def test_the_log_is_append_only(self):
        from django.db import DatabaseError

        for sql in ("UPDATE oidc_feedchange SET kind = 'x'", "DELETE FROM oidc_feedchange"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)

    def test_a_new_epoch_after_a_restore_makes_every_cache_start_over_and_drop_rows_the_restored_database_never_had(self):
        import io

        from django.core.management import call_command

        cache = ReferenceCache()
        cache.pull(self.client, self.token)
        cache.users["00000000-0000-0000-0000-00000000dead"] = {"sub": "ghost", "email": "ghost@acme.example", "name": "G", "is_active": True, "grants": {"moab.operator": []}, "password_hash": "x"}
        old_epoch = cache.epoch
        call_command("resync_feed", "--new-epoch", stdout=io.StringIO())
        cache.pull(self.client, self.token)
        self.assertNotEqual(cache.epoch, old_epoch)
        self.assertNotIn("00000000-0000-0000-0000-00000000dead", cache.users)
        self.assertIn(str(self.ann.pk), cache.users)

    def test_resync_re_announces_everything(self):
        head = oidc.feed_head()
        count = oidc.resync_feed()
        self.assertGreater(count, 0)
        self.assertEqual(oidc.feed_head(), head + count)
        fresh = ReferenceCache()
        fresh.pull(self.client, self.token)
        self.assertIn(str(self.ann.pk), fresh.users)
