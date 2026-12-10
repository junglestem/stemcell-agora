"""Push-on-change (docs/sync-push.md), executed: Agora pushes identity changes and revocations to a registered consumer as they commit; the
consumer applies them with ONE rule (a page applies only when it follows the consumer's own cursor); a missed, duplicated, reordered or
forged push is detected; and the pull feed is only the initial-sync and recovery path. The reference cache stands in for Moab and Canopy.

The network is replaced by `Wire`, an in-process stand-in for the POST between Agora and the consumer. Everything else is real: the page
builder, the signing, the database triggers, the delivery state in the database."""
import copy
import json
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from jwcrypto import jwk, jwt

from apps.access import services as access
from apps.oidc import clients, push
from apps.oidc import services as oidc
from apps.oidc.models import PushEndpoint
from config import testkit
from config.testkit import member

from . import support
from .support import ReferenceCache, bearer, with_issuer_key

ISSUER = settings.AGORA_ISSUER


def claims_of(body: str) -> dict:
    """The signed claims of a captured push body, unverified (tests that tamper with or inspect a push)."""
    payload = body.split(".")[1]
    import base64

    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class Wire:
    """The network between Agora and one consumer. `down` refuses connections; `drop_next` loses the next push after Agora sent it; every
    body that crossed is kept in `sent`, so a test can replay or reorder pushes."""

    def __init__(self, test, cache, client_id, jwks):
        self.test, self.cache, self.client_id, self.jwks = test, cache, client_id, jwks
        self.down, self.drop_next, self.sent, self.reply_override = False, 0, [], None

    def __call__(self, url, body, timeout):
        if url != f"https://{self.client_id.split('-')[0]}.acme.jstem.io/sync/push/":
            return 200, {"cursor": oidc.feed_head()}  # the other registered consumer: healthy and always in step
        if self.down:
            raise push.DeliveryError("ConnectionRefusedError: refused")
        self.sent.append(body)
        if self.drop_next:
            self.drop_next -= 1
            raise push.DeliveryError("TimeoutError: timed out")
        if self.reply_override is not None:
            return 200, self.reply_override(self.cache)
        return self.cache.receive_push(body, self.jwks, issuer=ISSUER, client_id=self.client_id, now=timezone.now())


@with_issuer_key
class PushTestCase(TestCase):
    CLIENT = "moab-sync"

    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.secrets = support.register_clients()
        self.ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "moab.operator"), (w.north, "canopy.viewer"))
        self.bob = member(w.olive, w.acme, "bob@acme.example", (w.north, "agora.site_manager"), (w.north, "moab.viewer"))
        self.jwks = self.client.get("/.well-known/jwks.json").content.decode()
        self.cache = ReferenceCache()
        self.token = support.client_credentials(self.client, self.CLIENT, self.secrets[self.CLIENT], "sync:read sync:credentials" if self.CLIENT == "moab-sync" else "sync:read").json()["access_token"]
        self.cache.pull(self.client, self.token)  # initial sync is a pull
        self.wire = Wire(self, self.cache, self.CLIENT, self.jwks)
        patcher = mock.patch("apps.oidc.push.post", self.wire)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = timezone.now()
        self.deliver()  # the first push to a new subscription is a heartbeat at the head: the consumer is in step

    @property
    def sub(self):
        return PushEndpoint.objects.get(profile__application__client_id=self.CLIENT)

    def deliver(self, advance=0.0):
        """One worker pass at a controlled time (`advance` seconds after the previous one)."""
        self.clock += timedelta(seconds=advance)
        return [r for r in push.deliver_due(self.clock) if r["client"] == self.CLIENT]  # (the other registered consumer is always in step)

    def feed(self, **params):
        return self.client.get("/sync/v1/feed", params, **bearer(self.token))


class DeliveryTests(PushTestCase):
    def test_a_new_subscription_starts_with_a_heartbeat_at_the_head_not_a_replay_of_history(self):
        self.assertEqual(len(self.wire.sent), 1)
        page = claims_of(self.wire.sent[0])["page"]
        self.assertEqual((page["after"], page["next_cursor"], page["head"]), (oidc.feed_head(),) * 3)
        self.assertEqual((page["users"], page["nodes"], page["tenants"]), ([], [], []))
        self.assertEqual(self.sub.acked_seq, oidc.feed_head())

    def test_a_grant_change_reaches_the_cache_by_push_with_no_pull(self):
        w = self.w
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        self.assertEqual(len(self.deliver(1)), 1)
        self.assertEqual(self.cache.users[str(self.bob.pk)]["grants"], {"moab.operator": [str(w.south.pk)], "moab.viewer": [str(w.north.pk)]})
        self.assertEqual(self.cache.cursor, oidc.feed_head())
        self.assertEqual(self.sub.failures, 0)

    def test_a_deactivation_is_a_push_and_ends_cached_login_at_once(self):
        """The revocation guarantee (issue #9): no pull, no waiting for a token to expire."""
        self.assertIsNotNone(self.cache.login("bob@acme.example", testkit.PASSWORD))
        access.set_user_active(self.w.olive, self.bob, False)
        self.deliver(1)
        row = self.cache.users[str(self.bob.pk)]
        self.assertEqual((row["is_active"], row["grants"], row["password_hash"], row["tenants"]), (False, {}, None, []))
        self.assertIsNone(self.cache.login("bob@acme.example", testkit.PASSWORD))

    def test_a_removed_grant_and_a_new_password_are_pushed_too(self):
        w = self.w
        old_hash = self.cache.users[str(self.ann.pk)]["password_hash"]
        from apps.accounts import services as accounts

        accounts.set_password(self.ann, "a brand new passphrase 77")
        self.deliver(1)
        row = self.cache.users[str(self.ann.pk)]
        self.assertNotEqual(row["password_hash"], old_hash)
        self.assertIsNotNone(self.cache.login("ann@acme.example", "a brand new passphrase 77"))
        self.assertIsNone(self.cache.login("ann@acme.example", testkit.PASSWORD))
        access.revoke_role(w.olive, self.ann, w.acme_root, "moab.operator")  # a stored legacy row: removable, and it never entitled her
        self.deliver(1)
        self.assertEqual(self.cache.users[str(self.ann.pk)]["grants"], {})
        self.assertIsNotNone(self.cache.login("ann@acme.example", "a brand new passphrase 77"))  # her tier is what entitles her
        access.revoke_role(w.olive, self.ann, w.acme_root, "agora.tenant_admin")
        self.deliver(1)
        row = self.cache.users[str(self.ann.pk)]
        self.assertEqual((row["tier"], row["rights"]), ("", {}))
        self.assertIsNone(self.cache.login("ann@acme.example", "a brand new passphrase 77"))  # no access in the app: out of cached login too

    def test_an_idle_subscription_is_quiet_until_the_heartbeat_interval(self):
        before = len(self.wire.sent)
        self.assertEqual(self.deliver(settings.PUSH_HEARTBEAT_SECONDS - 5), [])
        self.assertEqual(len(self.deliver(10)), 1)  # heartbeat due
        page = claims_of(self.wire.sent[-1])["page"]
        self.assertEqual((page["after"] == page["next_cursor"] == page["head"], page["users"]), (True, []))
        self.assertEqual(len(self.wire.sent), before + 1)
        self.assertEqual(self.cache.heartbeat_seconds, settings.PUSH_HEARTBEAT_SECONDS)  # the consumer learns the silence threshold from Agora

    def test_deliveries_to_one_consumer_are_paced_and_bursts_coalesce(self):
        w = self.w
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        self.deliver(1)
        access.set_user_active(w.olive, self.bob, False)
        self.assertEqual(self.deliver(0.1), [])  # inside the pacing floor
        self.assertEqual(len(self.deliver(1)), 1)
        self.assertFalse(self.cache.users[str(self.bob.pk)]["is_active"])

    def test_a_push_is_exactly_a_feed_page(self):
        """One page shape, one builder: what is pushed for (after, next] equals what a pull of the same range returns."""
        before = self.cache.cursor
        testkit.stored_grant(self.bob, self.w.south, "moab.operator")
        self.deliver(1)
        pushed = claims_of(self.wire.sent[-1])["page"]
        self.assertEqual(pushed, self.feed(after=before).json())
        self.assertEqual(set(pushed), {"version", "issuer", "audience", "epoch", "after", "head", "next_cursor", "has_more", "policy", "tenants", "nodes", "users"})

    def test_the_cached_login_limit_is_provisioned_once_and_travels_in_every_page(self):
        self.assertEqual(self.cache.max_age, 8 * 3600)  # the default
        self.assertEqual(self.feed().json()["policy"], {"cached_login_max_age_seconds": 28800})
        with override_settings(CACHED_LOGIN_MAX_AGE_SECONDS=3600):
            self.assertEqual(self.feed().json()["policy"], {"cached_login_max_age_seconds": 3600})
            access.set_user_active(self.w.olive, self.bob, False)
            self.deliver(1)
        self.assertEqual(self.cache.max_age, 3600)

    def test_only_the_consumers_own_audience_and_scope_are_pushed(self):
        testkit.stored_grant(self.bob, self.w.south, "moab.operator")
        self.deliver(1)
        page = claims_of(self.wire.sent[-1])["page"]
        roles = {role for u in page["users"] for role in u["grants"]}
        self.assertTrue(roles)
        self.assertTrue(all(role.startswith("moab.") for role in roles), roles)  # not canopy.*, never agora.*
        self.assertIn("pbkdf2_sha256$", json.dumps(page))  # moab-sync holds sync:credentials, as for the feed


class CanopyCredentialScopeTests(PushTestCase):
    CLIENT = "canopy-sync"

    def test_a_consumer_without_the_credentials_scope_is_never_pushed_a_hash(self):
        testkit.stored_grant(self.bob, self.w.south, "canopy.manager")
        access.set_user_active(self.w.olive, self.ann, False)
        self.deliver(1)
        pushed = [u for body in self.wire.sent for u in claims_of(body)["page"]["users"]]
        self.assertTrue(pushed)
        self.assertTrue(all(u["password_hash"] is None for u in pushed))
        self.assertEqual(set(self.cache.users[str(self.bob.pk)]["grants"]), {"canopy.manager"})


class OrderAndGapTests(PushTestCase):
    def test_a_lost_push_is_sent_again_from_the_consumers_cursor_with_nothing_missing(self):
        w = self.w
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        self.wire.drop_next = 1
        report = self.deliver(1)
        self.assertFalse(report[0]["ok"])
        self.assertEqual((self.sub.failures, self.cache.cursor < oidc.feed_head()), (1, True))
        access.set_user_active(w.olive, self.bob, False)  # a second change while the first is still undelivered
        self.assertEqual(self.deliver(0.2), [])  # backing off
        self.assertEqual(len(self.deliver(2)), 1)
        self.assertEqual(self.cache.cursor, oidc.feed_head())
        self.assertFalse(self.cache.users[str(self.bob.pk)]["is_active"])
        self.assertEqual(self.sub.failures, 0)

    def test_a_consumer_that_missed_a_push_sees_the_gap_and_reconciles_by_pull_or_by_the_next_push(self):
        """A consumer that loses a page (here: it acknowledged one it never applied) sees the NEXT push start beyond its cursor."""
        w = self.w
        cursor = self.cache.cursor
        self.wire.reply_override = lambda cache: {"cursor": oidc.feed_head()}  # a faulty consumer claims it has everything
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        self.deliver(1)
        self.assertEqual(self.cache.cursor, cursor)  # it applied nothing
        self.wire.reply_override = None
        access.set_user_active(w.olive, self.ann, False)
        self.deliver(1)
        page = claims_of(self.wire.sent[-1])["page"]
        self.assertGreater(page["after"], self.cache.cursor)  # the gap, visible in the page itself
        self.assertTrue(self.cache.reconcile_needed)
        self.assertTrue(self.cache.users[str(self.ann.pk)]["is_active"])  # a gapped page is not applied
        # (a) reconcile by pull
        self.cache.pull(self.client, self.token)
        self.assertEqual((self.cache.cursor, self.cache.reconcile_needed), (oidc.feed_head(), False))
        self.assertFalse(self.cache.users[str(self.ann.pk)]["is_active"])
        self.assertIn(str(self.w.south.pk), self.cache.users[str(self.bob.pk)]["grants"]["moab.operator"])

    def test_without_a_pull_the_consumers_reply_alone_repairs_a_gap(self):
        w = self.w
        self.wire.reply_override = lambda cache: {"cursor": oidc.feed_head()}
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        self.deliver(1)
        self.wire.reply_override = None
        access.set_user_active(w.olive, self.ann, False)
        self.deliver(1)  # a gap: the consumer reports its real cursor
        self.deliver(2)  # Agora sends again from there
        self.assertEqual(self.cache.cursor, oidc.feed_head())
        self.assertFalse(self.cache.users[str(self.ann.pk)]["is_active"])

    def test_an_old_push_replayed_after_a_newer_one_cannot_bring_a_revoked_user_back(self):
        """The ordering danger: a delayed page that still shows the user active, arriving after the page that deactivated them."""
        w = self.w
        testkit.stored_grant(self.bob, w.south, "moab.operator")  # a change that carries bob's row while he is active
        self.deliver(1)
        older = self.wire.sent[-1]
        self.assertTrue(claims_of(older)["page"]["users"][0]["is_active"])
        access.set_user_active(w.olive, self.bob, False)
        self.deliver(1)
        self.assertFalse(self.cache.users[str(self.bob.pk)]["is_active"])
        status, reply = self.cache.receive_push(older, self.jwks, issuer=ISSUER, client_id=self.CLIENT)
        self.assertEqual(status, 200)
        self.assertFalse(self.cache.users[str(self.bob.pk)]["is_active"])  # ignored as stale
        self.assertEqual(reply["cursor"], oidc.feed_head())

    def test_a_stale_push_never_wipes_the_cache_even_though_its_head_is_behind_the_cursor(self):
        """Regression for the restore backstop: it applies only to a page that follows the cursor exactly, never to an overtaken one."""
        testkit.stored_grant(self.bob, self.w.south, "moab.operator")
        self.deliver(1)
        older = self.wire.sent[-1]
        access.set_user_active(self.w.olive, self.bob, False)
        self.deliver(1)
        self.assertLess(claims_of(older)["page"]["head"], self.cache.cursor)
        users = dict(self.cache.users)
        self.cache.receive_push(older, self.jwks, issuer=ISSUER, client_id=self.CLIENT)
        self.assertEqual((self.cache.users, self.cache.cursor, self.cache.epoch is not None), (users, oidc.feed_head(), True))

    def test_the_same_push_twice_is_harmless(self):
        testkit.stored_grant(self.bob, self.w.south, "moab.operator")
        self.deliver(1)
        snapshot = (dict(self.cache.users), self.cache.cursor)
        self.cache.receive_push(self.wire.sent[-1], self.jwks, issuer=ISSUER, client_id=self.CLIENT)
        self.assertEqual((self.cache.users, self.cache.cursor), snapshot)

    def test_a_pull_and_a_push_meeting_in_a_consumer_apply_in_order_whichever_arrives_first(self):
        w = self.w
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        pulled = self.feed(after=self.cache.cursor).json()  # the pull's response is in flight...
        self.deliver(1)  # ...while the push for the same range lands first
        self.assertEqual(self.cache.apply(pulled), "stale")
        self.assertEqual(self.cache.cursor, oidc.feed_head())

    @override_settings(PUSH_PAGE_LIMIT=2)
    def test_a_long_backlog_is_several_ordered_pushes(self):
        w = self.w
        for _ in range(2):
            access.set_user_active(w.olive, self.bob, False)
            access.set_user_active(w.olive, self.bob, True)
        testkit.stored_grant(self.bob, w.south, "moab.operator")
        pages, clock = 0, 1
        while self.cache.cursor < oidc.feed_head():
            self.assertTrue(self.deliver(clock), "a push per pass until caught up")
            pages += 1
            clock = 1
            self.assertLess(pages, 20)
        self.assertGreater(pages, 1)
        self.assertEqual(self.cache.users[str(self.bob.pk)]["grants"]["moab.operator"], [str(w.south.pk)])


class OutageTests(PushTestCase):
    def test_a_down_consumer_is_retried_with_a_capped_backoff_and_loses_nothing(self):
        w = self.w
        self.wire.down = True
        access.set_user_active(w.olive, self.bob, False)
        waits = []
        for _ in range(9):
            self.deliver(settings.PUSH_BACKOFF_MAX_SECONDS + 1)
            waits.append(self.sub.next_attempt_at - self.clock)
        self.assertEqual(self.sub.failures, 9)
        self.assertEqual(max(waits), timedelta(seconds=settings.PUSH_BACKOFF_MAX_SECONDS))
        self.assertIn("ConnectionRefusedError", self.sub.last_error)
        access.set_user_active(w.olive, self.ann, False)
        self.wire.down = False
        self.deliver(settings.PUSH_BACKOFF_MAX_SECONDS + 1)
        self.assertEqual(self.cache.cursor, oidc.feed_head())
        self.assertEqual((self.cache.users[str(self.bob.pk)]["is_active"], self.cache.users[str(self.ann.pk)]["is_active"]), (False, False))
        self.assertEqual((self.sub.failures, self.sub.last_error), (0, ""))

    def test_backoff_doubles_from_one_second(self):
        self.wire.down = True
        access.set_user_active(self.w.olive, self.bob, False)
        got = []
        for _ in range(4):
            self.deliver(settings.PUSH_BACKOFF_MAX_SECONDS + 1)
            got.append((self.sub.next_attempt_at - self.clock).total_seconds())
        self.assertEqual(got, [1, 2, 4, 8])

    def test_a_failing_consumer_does_not_delay_another(self):
        other = PushEndpoint.objects.exclude(pk=self.sub.pk).first()
        self.assertIsNotNone(other)  # canopy-sync is declared too
        self.wire.down = True
        access.set_user_active(self.w.olive, self.bob, False)
        reports = push.deliver_due(self.clock + timedelta(seconds=1))
        self.assertEqual({r["client"]: r["ok"] for r in reports}, {"moab-sync": False, "canopy-sync": True})

    def test_a_non_200_a_bad_reply_and_a_redirect_are_failures(self):
        access.set_user_active(self.w.olive, self.bob, False)
        for status, reply in ((500, None), (302, None), (200, None), (200, {"cursor": "7"}), (200, {"cursor": True}), (200, {"cursor": -1})):
            with mock.patch("apps.oidc.push.post", return_value=(status, reply)):
                self.assertFalse(self.deliver(settings.PUSH_BACKOFF_MAX_SECONDS + 1)[0]["ok"], (status, reply))
        self.assertGreaterEqual(self.sub.failures, 6)

    def test_the_cached_login_clock_stops_in_an_outage_and_resets_when_synced(self):
        """Owner ruling 2: freshness is reachable-but-unsynced time; outage time never locks users out."""
        cache, limit = self.cache, self.cache.max_age
        t0 = self.clock
        cache.contact(t0, current=True)
        later = t0 + timedelta(hours=7)
        self.assertIsNotNone(cache.login("ann@acme.example", testkit.PASSWORD, now=later))  # 7 h reachable-but-unsynced: inside 8 h
        cache.unreachable(later)  # Agora went away 7 h in
        for hours in (9, 48, 24 * 14):
            self.assertIsNotNone(cache.login("ann@acme.example", testkit.PASSWORD, now=t0 + timedelta(hours=hours)), hours)  # never locked out
        back = t0 + timedelta(days=15)
        cache.contact(back, current=True)  # sync confirms the cache is current
        self.assertEqual(cache.age(back), 0)
        self.assertIsNotNone(cache.login("ann@acme.example", testkit.PASSWORD, now=back + timedelta(hours=7, minutes=59)))
        self.assertIsNone(cache.login("ann@acme.example", testkit.PASSWORD, now=back + timedelta(seconds=limit + 1)))  # reachable and unsynced for > 8 h
        self.assertEqual(limit, 8 * 3600)

    def test_a_consumer_never_in_contact_cannot_cached_login(self):
        self.assertIsNone(ReferenceCache().login("ann@acme.example", testkit.PASSWORD, now=self.clock))


class ResetTests(PushTestCase):
    def test_a_new_epoch_resets_the_consumer_and_the_stream_rebuilds_it_from_zero(self):
        self.cache.users["ghost"] = {"sub": "ghost"}
        oidc.new_feed_epoch()
        oidc.resync_feed()
        self.deliver(1)
        self.assertEqual((self.cache.cursor, self.cache.epoch), (0, None))
        self.assertTrue(self.cache.reconcile_needed)
        self.deliver(2)
        self.assertNotIn("ghost", self.cache.users)
        self.assertEqual(self.cache.cursor, oidc.feed_head())
        self.assertIn(str(self.ann.pk), self.cache.users)

    def test_a_consumer_ahead_of_a_restored_agora_is_told_and_resets_itself(self):
        PushEndpoint.objects.filter(pk=self.sub.pk).update(acked_seq=oidc.feed_head() + 50)
        self.cache.cursor = oidc.feed_head() + 50
        self.deliver(1)
        page = claims_of(self.wire.sent[-1])["page"]
        self.assertLess(page["head"], page["after"])  # the signal
        self.assertEqual(self.cache.cursor, 0)
        self.deliver(2)
        self.assertEqual(self.cache.cursor, oidc.feed_head())


class VerificationTests(PushTestCase):
    def setUp(self):
        super().setUp()
        self.before = copy.deepcopy(self.cache)

    def push_body(self):
        self.before = copy.deepcopy(self.cache)  # a consumer that has not seen this push yet
        access.set_user_active(self.w.olive, self.bob, False)
        self.deliver(1)
        return self.wire.sent[-1]

    def receive(self, body, **kw):
        cache = copy.deepcopy(self.before)
        return cache, cache.receive_push(body, kw.get("jwks", self.jwks), issuer=kw.get("issuer", ISSUER), client_id=kw.get("client_id", self.CLIENT))

    def test_the_signed_claims_are_what_the_contract_says(self):
        claims = claims_of(self.push_body())
        self.assertEqual((claims["iss"], claims["aud"]), (ISSUER, self.CLIENT))
        self.assertEqual(set(claims), {"iss", "aud", "iat", "exp", "jti", "heartbeat_seconds", "page"})
        self.assertEqual(claims["exp"] - claims["iat"], settings.PUSH_JWT_SECONDS)
        header = json.loads(__import__("base64").urlsafe_b64decode(self.wire.sent[-1].split(".")[0] + "=="))
        self.assertEqual((header["alg"], header["typ"]), ("RS256", push.JWT_TYPE))
        self.assertIn(header["kid"], {k["kid"] for k in json.loads(self.jwks)["keys"]})

    def test_a_push_verified_against_the_published_jwks_is_applied(self):
        cache, (status, reply) = self.receive(self.push_body())
        self.assertEqual((status, reply["cursor"]), (200, oidc.feed_head()))
        self.assertFalse(cache.users[str(self.bob.pk)]["is_active"])

    def test_a_tampered_push_is_refused_and_changes_nothing(self):
        body = self.push_body()
        head, payload, sig = body.split(".")
        forged = json.loads(__import__("base64").urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        forged["page"]["users"][0]["is_active"] = True
        new_payload = __import__("base64").urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
        cache, (status, _) = self.receive(f"{head}.{new_payload}.{sig}")
        self.assertEqual(status, 400)
        self.assertTrue(cache.users[str(self.bob.pk)]["is_active"])  # nothing applied

    def test_a_push_for_another_consumer_or_issuer_or_signed_by_another_key_is_refused(self):
        body = self.push_body()
        self.assertEqual(self.receive(body, client_id="canopy-sync")[1][0], 400)  # aud
        self.assertEqual(self.receive(body, issuer="https://agora.other.jstem.io")[1][0], 400)  # iss
        stranger = jwk.JWK.generate(kty="RSA", size=2048)
        other = json.dumps({"keys": [{**json.loads(stranger.export_public()), "kid": json.loads(self.jwks)["keys"][0]["kid"], "alg": "RS256", "use": "sig"}]})
        self.assertEqual(self.receive(body, jwks=other)[1][0], 400)  # same kid, different key

    def test_an_expired_push_is_refused_even_though_the_consumer_lists_only_iss_and_aud(self):
        """The trap: a JWT library given `check_claims={iss, aud}` skips `exp` unless it is listed. The contract says to list it."""
        sub = self.sub
        past = timezone.now() - timedelta(hours=2)
        page = self.feed(after=0).json()
        old = push.sign(PushEndpoint.objects.select_related("profile__application").get(pk=sub.pk), page, past)
        self.assertEqual(self.receive(old)[1][0], 400)
        naive = jwt.JWT(algs=["RS256"], check_claims={"iss": ISSUER, "aud": self.CLIENT})
        naive.deserialize(old, jwk.JWKSet.from_json(self.jwks))  # the library accepts it: the reason the contract spells `exp` out

    def test_an_id_token_is_not_a_push_and_a_push_is_not_an_id_token(self):
        support.sign_in(self.client, "ann@acme.example")
        id_token = support.login_and_tokens(self.client, "ann@acme.example", "moab", self.secrets)["id_token"]
        self.assertEqual(self.receive(id_token)[1][0], 400)
        push_body = self.push_body()
        claims = support.verified_claims  # a push carries no `sub`, `nonce` or `grants` for a user: a relying party has nothing to accept
        self.assertNotIn("sub", claims_of(push_body))


class DeclarationTests(TestCase):
    def parse(self, **extra):
        fields = {"id": "x-sync", "kind": "sync", "audience": "moab", "push_url": "https://moab.acme.jstem.io/sync/push/", **extra}
        toml = "[[clients]]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in fields.items())
        return clients.parse(toml)

    def test_a_good_push_url_parses(self):
        self.assertEqual(self.parse()[0].push_url, "https://moab.acme.jstem.io/sync/push/")

    def test_a_push_url_must_be_https_a_name_under_the_stacks_domain_and_plain(self):
        for bad in (
            "http://moab.acme.jstem.io/sync/push/", "https://moab.<stack>.jstem.io/sync/push/", "https://127.0.0.1/sync/push/", "https://[::1]/sync/push/",
            "https://evil.example.com/sync/push/", "https://jstem.io/sync/push/", "https://user:pw@moab.acme.jstem.io/x", "https://moab.acme.jstem.io/x?a=1",
            "https://moab.acme.jstem.io/x#frag", "https://moab.acme.jstem.io.evil.com/x", "https://localhost/x", "moab.acme.jstem.io/x",
        ):
            with self.assertRaises(clients.ClientConfigError, msg=bad):
                self.parse(push_url=bad)
        with self.assertRaises(clients.ClientConfigError):
            self.parse(push_url=7)

    def test_push_belongs_on_a_sync_client_that_can_read_the_feed(self):
        with self.assertRaises(clients.ClientConfigError):
            clients.parse('[[clients]]\nid = "w"\nkind = "web"\naudience = "moab"\nredirect_uris = ["https://moab.acme.jstem.io/cb/"]\npush_url = "https://moab.acme.jstem.io/p/"')
        with self.assertRaises(clients.ClientConfigError):
            self.parse(scopes=["sync:credentials"])

    @with_issuer_key
    def test_the_declaration_is_the_only_source_and_dropping_it_switches_the_subscription_off(self):
        support.register_clients()
        sub = PushEndpoint.objects.get(profile__application__client_id="moab-sync")
        PushEndpoint.objects.filter(pk=sub.pk).update(acked_seq=41, failures=3)
        moved = support.CLIENTS_TOML.replace("https://moab.acme.jstem.io/sync/push/", "https://moab.acme.jstem.io/identity/push/")
        clients.apply(clients.parse(moved))
        sub.refresh_from_db()
        self.assertEqual((sub.url, sub.acked_seq, sub.failures, sub.enabled), ("https://moab.acme.jstem.io/identity/push/", 41, 0, True))  # the consumer's cursor survives a URL change
        dropped = moved.replace('push_url = "https://moab.acme.jstem.io/identity/push/"\n', "")
        clients.apply(clients.parse(dropped))
        sub.refresh_from_db()
        self.assertFalse(sub.enabled)
        self.assertEqual(list(PushEndpoint.objects.filter(enabled=True).values_list("profile__application__client_id", flat=True)), ["canopy-sync"])

    def test_example_declaration_documents_no_push_url_for_an_unbuilt_receiver(self):
        text = (__import__("pathlib").Path(settings.BASE_DIR) / "deploy" / "oidc-clients.example.toml").read_text()
        self.assertIn("# push_url", text)  # shown, commented out, until a consumer has built its receiver


class OperatorTests(PushTestCase):
    def test_push_status_and_a_single_pass_command_report_the_stream(self):
        from io import StringIO

        out = StringIO()
        call_command("push_status", stdout=out)
        self.assertIn("moab-sync [moab] on https://moab.acme.jstem.io/sync/push/", out.getvalue())
        self.assertIn("0 behind", out.getvalue())
        access.set_user_active(self.w.olive, self.bob, False)
        out = StringIO()
        real = push.deliver_due
        with mock.patch("apps.oidc.push.deliver_due", side_effect=lambda: real(self.clock + timedelta(seconds=5))):
            call_command("push_changes", "--once", stdout=out, stderr=out)
        self.assertIn("delivered", out.getvalue())
        self.assertFalse(self.cache.users[str(self.bob.pk)]["is_active"])


class NotifyTests(TestCase):
    """The doorbell. The trigger side (NOTIFY at commit) is Postgres's own guarantee and is shown in the function's definition; what is proved
    here is the worker's side: it blocks on its own LISTEN connection and wakes at once on a ring, not after the whole idle interval."""

    def test_the_feed_trigger_function_rings_the_bell_on_the_channel_the_worker_listens_on(self):
        from django.db import connection

        from apps.oidc.management.commands.push_changes import CHANNEL

        with connection.cursor() as cur:
            cur.execute("SELECT pg_get_functiondef('agora_feed_touch(text, uuid)'::regprocedure)")
            definition = cur.fetchone()[0]
        self.assertIn(f"pg_notify('{CHANNEL}'", definition)
        self.assertLess(definition.index("INSERT INTO oidc_feedchange"), definition.index("pg_notify"))  # after the log row, inside the same transaction

    def test_the_worker_sleeps_until_the_bell_not_for_the_whole_interval(self):
        import time

        import psycopg
        from django.db import connection

        from apps.oidc.management.commands.push_changes import CHANNEL, Command

        command = Command()
        command._listen()
        self.addCleanup(command._close_listener)
        params = {k: v for k, v in connection.get_connection_params().items() if k not in ("cursor_factory", "context", "prepare_threshold")}
        with psycopg.connect(**params, autocommit=True) as ringer:
            ringer.execute(f"SELECT pg_notify('{CHANNEL}', '')")  # a commit elsewhere
        started = time.monotonic()
        command._sleep(30)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_without_a_ring_the_worker_still_wakes_for_the_next_due_subscription(self):
        import time

        from apps.oidc.management.commands.push_changes import Command

        command = Command()
        command._listen()
        self.addCleanup(command._close_listener)
        started = time.monotonic()
        command._sleep(0.3)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertGreaterEqual(time.monotonic() - started, 0.25)
