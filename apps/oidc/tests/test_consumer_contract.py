"""docs/consumer-contract.md, executed: the shipped client declaration (deploy/oidc-clients.example.toml) brings up Moab and Canopy, and
the whole consumer story runs for each audience against the real issuer and feed, with the reference cache standing in for the apps.
It also fails when the contract page's examples or role table drift from the live issuer and the catalog."""
import base64
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from apps.access import catalog
from apps.access import services as access
from apps.oidc import clients
from apps.oidc.models import ClientProfile
from config import testkit
from config.testkit import member

from apps.oidc import services as oidc_services

from . import support
from .support import ReferenceCache, bearer, with_issuer_key
from .test_push import Wire, claims_of

ROOT = Path(settings.BASE_DIR)
EXAMPLE = (ROOT / "deploy" / "oidc-clients.example.toml").read_text()
CONTRACT = (ROOT / "docs" / "consumer-contract.md").read_text()
SHIPPED = EXAMPLE.replace("<stack>", "acme")
ROLES = {"canopy": ("canopy.manager", "canopy.viewer"), "moab": ("moab.viewer", "moab.operator")}


class DeclarationTests(SimpleTestCase):
    def test_the_example_declares_moab_and_canopy_each_as_login_plus_web_plus_sync(self):
        got = {d.id: (d.kind, d.audience, d.scopes) for d in clients.parse(SHIPPED)}
        full, web = ("sync:read", "sync:credentials"), ("openid", "profile", "email")
        self.assertEqual(got, {
            "canopy-login": ("login", "canopy", web), "canopy": ("web", "canopy", web), "canopy-sync": ("sync", "canopy", full),
            "moab-login": ("login", "moab", web), "moab": ("web", "moab", web), "moab-sync": ("sync", "moab", full),
        })

    def test_the_declared_callbacks_are_the_ones_the_contract_page_documents(self):
        for d in clients.parse(SHIPPED):
            for uri in d.redirect_uris:
                self.assertIn(uri.replace("acme", "<stack>"), CONTRACT, d.id)

    def test_the_example_holds_no_secret(self):
        self.assertNotRegex(EXAMPLE, r"(?i)secret\s*=")
        self.assertNotRegex(EXAMPLE, r"[A-Za-z0-9_\-]{40,}")


@with_issuer_key
class UnreplacedPlaceholderTests(TestCase):
    def test_an_unedited_copy_is_refused_so_a_placeholder_cannot_reach_production(self):
        with self.assertRaises(clients.ClientConfigError):
            clients.apply(clients.parse(EXAMPLE))
        self.assertFalse(ClientProfile.objects.exists())  # nothing half-applied


@with_issuer_key
class ConsumerStoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.secrets = {a.client_id: a.secret for a in clients.apply(clients.parse(SHIPPED))}
        self.ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "canopy.manager"), (w.north, "canopy.viewer"), (w.acme_root, "moab.viewer"), (w.south, "moab.operator"))

    def sync_token(self, audience):
        response = support.client_credentials(self.client, f"{audience}-sync", self.secrets[f"{audience}-sync"], "sync:read sync:credentials")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]

    def test_discovery_advertises_exactly_what_agora_does(self):
        doc = self.client.get("/.well-known/openid-configuration").json()
        self.assertEqual(doc["id_token_signing_alg_values_supported"], ["RS256"])  # no HS256: every client is RS256
        self.assertEqual(doc["response_types_supported"], ["code"])
        self.assertEqual(doc["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(set(doc["token_endpoint_auth_methods_supported"]), {"client_secret_post", "client_secret_basic"})
        self.assertTrue({"sub", "email", "name", "grants"} <= set(doc["claims_supported"]))
        self.assertTrue({"authorization_code", "refresh_token", "client_credentials", "password"} <= set(doc["grant_types_supported"]))
        self.assertTrue(doc["authorization_response_iss_parameter_supported"])
        self.assertNotIn("end_session_endpoint", doc)
        for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "jwks_uri"):
            self.assertTrue(doc[key].startswith(settings.AGORA_ISSUER + "/"), key)

    def test_back_channel_login_from_the_shipped_declaration_names_the_same_identity_the_cache_holds(self):
        """The app's own login screen (docs/consumer-contract.md section 3): validate typed credentials, resolve `sub`, authorize from the cache."""
        for audience in ("canopy", "moab"):
            with self.subTest(audience=audience):
                login = f"{audience}-login"
                ok = self.client.post("/token/", {"grant_type": "password", "username": "ann@acme.example", "password": testkit.PASSWORD, "scope": "openid profile email", "client_id": login, "client_secret": self.secrets[login]})
                self.assertEqual(ok.status_code, 200, ok.content)
                info = self.client.get("/userinfo/", **bearer(ok.json()["access_token"])).json()
                cache = ReferenceCache()
                cache.pull(self.client, self.sync_token(audience))
                self.assertEqual(info["sub"], str(self.ann.pk))
                self.assertEqual(cache.claims(info["sub"])["grants"], info["grants"])  # the app signs in on Agora's word and authorizes from the cache
                self.assertEqual(set(info["grants"]), set(ROLES[audience]))
                bad = self.client.post("/token/", {"grant_type": "password", "username": "ann@acme.example", "password": "wrong password entirely", "client_id": login, "client_secret": self.secrets[login]})
                self.assertEqual((bad.status_code, bad.json()["error"]), (400, "invalid_grant"))

    def test_the_whole_story_for_each_audience(self):
        for audience in ("canopy", "moab"):
            with self.subTest(audience=audience):
                self.client.logout()
                self._story(audience)

    def _story(self, audience):
        w, ann = self.w, self.ann
        # sign-in: code + PKCE, success redirect carries `iss`, token endpoint accepts HTTP basic client authentication
        support.sign_in(self.client, "ann@acme.example")
        verifier, challenge = support.pkce_pair()
        redirect = support.authorize(self.client, audience, challenge=challenge)
        self.assertEqual(parse_qs(urlparse(redirect["Location"]).query)["iss"], [settings.AGORA_ISSUER])
        basic = base64.b64encode(f"{audience}:{self.secrets[audience]}".encode()).decode()
        token = self.client.post("/token/", {"grant_type": "authorization_code", "code": support.code_from(redirect), "redirect_uri": support.REDIRECT[audience], "code_verifier": verifier}, HTTP_AUTHORIZATION=f"Basic {basic}")
        self.assertEqual(token.status_code, 200, token.content)
        token = token.json()

        claims = support.verified_claims(self.client, token["id_token"])
        self.assertEqual((claims["iss"], claims["aud"], claims["sub"]), (settings.AGORA_ISSUER, audience, str(ann.pk)))
        self.assertTrue(all(role.startswith(audience + ".") for role in claims["grants"]), claims["grants"])
        self.assertEqual(set(claims["grants"]), set(ROLES[audience]))
        info = self.client.get("/userinfo/", **bearer(token["access_token"])).json()
        self.assertEqual({k: info[k] for k in ("sub", "email", "name", "grants")}, {k: claims[k] for k in ("sub", "email", "name", "grants")})

        # the feed and the token are one builder: the cache holds what the token says, and can answer a cached login without Agora
        cache = ReferenceCache()
        cache.pull(self.client, self.sync_token(audience))
        self.assertEqual(cache.claims(str(ann.pk))["grants"], claims["grants"])
        self.assertEqual(cache.login("ann@acme.example", testkit.PASSWORD)["sub"], str(ann.pk))
        self.assertIsNone(cache.login("ann@acme.example", "wrong password entirely"))
        self.assertIsNone(cache.login("nobody@acme.example", testkit.PASSWORD))
        self.assertTrue(all(r.startswith(audience + ".") for u in cache.users.values() for r in u["grants"]))

        # a deactivation reaches an established session at refresh, and the cache after its next pull
        refreshed = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": audience, "client_secret": self.secrets[audience]})
        self.assertEqual(refreshed.status_code, 200)
        access.set_user_active(w.olive, ann, False)
        refused = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": refreshed.json()["refresh_token"], "client_id": audience, "client_secret": self.secrets[audience]})
        self.assertEqual((refused.status_code, refused.json()["error"]), (400, "invalid_grant"))
        self.assertIsNotNone(cache.login("ann@acme.example", testkit.PASSWORD))  # not synced yet: the documented revocation window
        cache.pull(self.client, self.sync_token(audience))
        self.assertIsNone(cache.login("ann@acme.example", testkit.PASSWORD))
        self.assertFalse(cache.users[str(ann.pk)]["is_active"])
        self.assertIsNone(cache.users[str(ann.pk)]["password_hash"])
        access.set_user_active(w.olive, ann, True)

    def test_the_shipped_declaration_with_its_push_lines_enabled_pushes_a_change_and_a_revocation_to_each_cache(self):
        """Issue #8, push-on-change: uncommenting the example's `push_url` lines subscribes both apps; a change and a deactivation then reach
        each audience's cache with no pull, and only that audience's roles are in what is pushed."""
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        from apps.oidc import push

        self.assertIn("# push_url", EXAMPLE)
        clients.apply(clients.parse(EXAMPLE.replace("# push_url", "push_url").replace("<stack>", "acme")))
        jwks = self.client.get("/.well-known/jwks.json").content.decode()
        caches, wires = {}, {}
        for audience in ("canopy", "moab"):
            caches[audience] = ReferenceCache()
            caches[audience].pull(self.client, self.sync_token(audience))
            wires[audience] = Wire(self, caches[audience], f"{audience}-sync", jwks)

        def route(url, body, timeout):
            audience = "canopy" if "canopy" in url else "moab"
            return wires[audience](url, body, timeout)

        clock = timezone.now()
        with mock.patch("apps.oidc.push.post", route):
            push.deliver_due(clock)  # a new subscription's first push: a heartbeat at the head
            access.revoke_role(self.w.olive, self.ann, self.w.north, "canopy.viewer")
            access.set_user_active(self.w.olive, self.ann, False)
            push.deliver_due(clock + timedelta(seconds=2))
        for audience, cache in caches.items():
            row = cache.users[str(self.ann.pk)]
            self.assertEqual((row["is_active"], row["grants"], row["password_hash"]), (False, {}, None), audience)
            self.assertIsNone(cache.login("ann@acme.example", testkit.PASSWORD), audience)
            self.assertEqual(cache.cursor, oidc_services.feed_head(), audience)
        for audience, wire in wires.items():
            roles = {r for body in wire.sent for u in claims_of(body)["page"]["users"] for r in u["grants"]}
            self.assertTrue(all(r.startswith(audience + ".") for r in roles), (audience, roles))

    def test_a_rotated_or_wrong_client_secret_is_invalid_client(self):
        for client_id in ("canopy", "moab"):
            response = self.client.post("/token/", {"grant_type": "authorization_code", "code": "x", "client_id": client_id, "client_secret": "not-the-secret"})
            self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"), client_id)

    def test_the_other_apps_sync_client_gets_the_other_audience_and_no_one_elses_roles(self):
        pages = {a: ReferenceCache() for a in ("canopy", "moab")}
        for audience, cache in pages.items():
            cache.pull(self.client, self.sync_token(audience))
        self.assertEqual(set(pages["canopy"].users[str(self.ann.pk)]["grants"]), set(ROLES["canopy"]))
        self.assertEqual(set(pages["moab"].users[str(self.ann.pk)]["grants"]), set(ROLES["moab"]))
        self.assertEqual(pages["canopy"].epoch, pages["moab"].epoch)  # one feed history, two audience views

    def test_a_restore_announced_by_a_new_epoch_resets_both_caches(self):
        from apps.oidc import services as oidc

        for audience in ("canopy", "moab"):
            cache = ReferenceCache()
            cache.pull(self.client, self.sync_token(audience))
            known = cache.epoch
            oidc.new_feed_epoch()
            cache.pull(self.client, self.sync_token(audience))  # discards, then re-pulls from zero
            self.assertNotEqual(cache.epoch, known)
            self.assertIn(str(self.ann.pk), cache.users)


class ContractPageDriftTests(TestCase):
    """The page is checked against the code it describes, so a client PR checked against the page is checked against Agora."""

    def test_the_claims_example_has_exactly_the_claims_the_issuer_builds(self):
        from apps.oidc.claims import claims_for

        w = testkit.World()
        user = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.north, "canopy.viewer"))
        example = json.loads(re.search(r"```json\n(.*?)\n```", CONTRACT.split("## 4. Claims and roles", 1)[1], re.S).group(1).replace("…", ""))
        self.assertEqual(set(example), set(claims_for(user, "canopy")))

    def test_the_role_table_is_the_catalogs_set_for_each_client_audience(self):
        cat = catalog.load()
        for audience in ("canopy", "moab"):
            keys = {k for k, role in cat.roles.items() if role.module == audience}
            roles_section = CONTRACT.split("## 4. Claims and roles", 1)[1].split("## 5.", 1)[0]
            row = next(line for line in roles_section.splitlines() if line.startswith(f"| `{audience}` |"))
            self.assertEqual(set(re.findall(rf"`({audience}\.\w+)`", row)), keys, audience)
        self.assertEqual({k for k, r in cat.roles.items() if r.module == "canopy"}, {"canopy.admin", "canopy.manager", "canopy.viewer"})  # Canopy's own roles

    def test_every_documented_endpoint_is_mounted_and_the_unmounted_ones_are_not(self):
        for path in ("/.well-known/openid-configuration", "/.well-known/jwks.json", "/authorize/", "/token/", "/userinfo/", "/revoke_token/", "/sync/v1/feed"):
            self.assertIn(path.split("?")[0], CONTRACT)
            self.assertNotEqual(self.client.get(path).status_code, 404, path)
        for path in ("/introspect/", "/device/", "/register/", "/applications/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
