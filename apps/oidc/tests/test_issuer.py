from urllib.parse import parse_qs, urlparse

from django.test import TestCase
from django.utils import timezone

from apps.access import services as access
from config import testkit
from config.testkit import member

from . import support
from .support import with_issuer_key


@with_issuer_key
class IssuerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()
        cls.secrets = {}

    def setUp(self):
        self.secrets = support.register_clients()
        self.ann = member(self.w.olive, self.w.acme, "ann@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.acme_root, "moab.operator"), (self.w.north, "canopy.viewer"), (self.w.south, "agora.right_view"))

    def tokens(self, client_id="moab", email="ann@acme.example", **extra):
        support.sign_in(self.client, email)
        return support.login_and_tokens(self.client, email, client_id, self.secrets, **extra)

    # --- discovery and surface ---------------------------------------------------------------------------------------------
    def test_the_issuer_is_the_configured_fqdn_under_jstem_io_and_discovery_says_so(self):
        from django.conf import settings

        doc = self.client.get("/.well-known/openid-configuration").json()
        self.assertEqual(doc["issuer"], settings.AGORA_ISSUER)
        self.assertEqual(doc["jwks_uri"], f"{settings.AGORA_ISSUER}/.well-known/jwks.json")
        self.assertIn("RS256", doc["id_token_signing_alg_values_supported"])
        self.assertEqual(doc["code_challenge_methods_supported"], ["S256"])

    def test_the_issuer_is_configuration_never_a_literal_in_code(self):
        from pathlib import Path

        from django.conf import settings

        offenders = [str(p) for p in (Path(settings.BASE_DIR) / "apps").rglob("*.py") if "tests" not in p.parts and "jstem.io" in p.read_text() and "checks.py" not in p.name]
        self.assertEqual(offenders, [])

    def test_the_issuer_setting_is_validated_at_startup(self):
        from unittest import mock

        from config import settings as cfg

        with mock.patch.object(cfg, "DEBUG", False):
            self.assertEqual(cfg._issuer("https://agora.acme.jstem.io"), "https://agora.acme.jstem.io")
            for bad in ("", "http://agora.acme.jstem.io", "https://agora.acme.example.com", "https://agora.acme.jstem.io/path", "https://evil.com/.jstem.io", "https://u:p@agora.acme.jstem.io"):
                with self.assertRaises(RuntimeError, msg=bad):
                    cfg._issuer(bad)
        with mock.patch.object(cfg, "DEBUG", True):
            self.assertEqual(cfg._issuer("http://localhost:8000"), "http://localhost:8000")
            with self.assertRaises(RuntimeError):
                cfg._issuer("https://elsewhere.example.com")

    def test_only_protocol_endpoints_are_mounted_not_dots_management_ui(self):
        for path in ("/applications/", "/applications/register/", "/authorized_tokens/", "/device/", "/device-authorization/", "/introspect/", "/register/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get("/.well-known/jwks.json").status_code, 200)

    def test_django_admin_is_not_installed_or_routed(self):
        from django.conf import settings

        self.assertNotIn("django.contrib.admin", settings.INSTALLED_APPS)
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    # --- code + PKCE, signed ID token, claims ------------------------------------------------------------------------------
    def test_authorization_code_with_pkce_issues_a_signed_id_token_with_expanded_audience_filtered_claims(self):
        from django.conf import settings

        w = self.w
        token = self.tokens("moab")
        claims = support.verified_claims(self.client, token["id_token"])
        self.assertEqual((claims["iss"], claims["aud"], claims["sub"], claims["nonce"]), (settings.AGORA_ISSUER, "moab", str(self.ann.pk), "n0nce"))
        self.assertEqual(claims["email"], "ann@acme.example")
        self.assertEqual(claims["grants"], {"moab.operator": sorted(str(n.pk) for n in (w.acme_root, w.north, w.south))})  # inherited, expanded
        self.assertNotIn("canopy.viewer", claims["grants"])  # another audience's role
        self.assertNotIn("agora.right_view", claims["grants"])  # kernel roles never reach client tokens
        self.assertLessEqual(claims["exp"] - claims["iat"], settings.OIDC_TOKEN_SECONDS)  # short-lived: minutes
        self.assertLessEqual(settings.OIDC_TOKEN_SECONDS, 600)

    def test_a_different_client_gets_its_own_audiences_grants(self):
        w = self.w
        canopy = support.verified_claims(self.client, self.tokens("canopy")["id_token"])
        self.assertEqual((canopy["aud"], canopy["grants"]), ("canopy", {"canopy.viewer": [str(w.north.pk)]}))

    def test_userinfo_and_the_id_token_say_the_same_thing(self):
        token = self.tokens("moab")
        info = self.client.get("/userinfo/", **support.bearer(token["access_token"])).json()
        claims = support.verified_claims(self.client, token["id_token"])
        self.assertEqual({k: info[k] for k in ("sub", "email", "name", "grants")}, {k: claims[k] for k in ("sub", "email", "name", "grants")})

    def test_kernel_administrators_get_no_kernel_roles_in_any_token(self):
        """The tenant owner holds agora.* roles only; the `agora` module is not an audience, so their tokens carry no role keys at all in
        `grants`. What the seat does carry, in both audiences, is Option A's tier and a view list of every node (it holds every permission,
        and bootstrap grants it nothing else)."""
        w = self.w
        for client_id in ("moab", "canopy"):
            self.client.logout()
            claims = support.verified_claims(self.client, self.tokens(client_id, email="olive@acme.example")["id_token"])
            self.assertEqual(claims["grants"], {})
            self.assertEqual(claims["tier"], "tenant_owner")
            self.assertEqual(claims["rights"], {"view": sorted(str(n.pk) for n in (w.acme_root, w.north, w.south))})

    def test_pkce_is_mandatory_and_only_s256_is_accepted(self):
        support.sign_in(self.client, "ann@acme.example")
        _verifier, challenge = support.pkce_pair()
        plain = support.authorize(self.client, "moab", challenge=challenge, method="plain")
        self.assertNotIn("code", parse_qs(urlparse(plain["Location"]).query) if plain.status_code == 302 else {})
        no_pkce = self.client.get("/authorize/", {"response_type": "code", "client_id": "moab", "redirect_uri": support.REDIRECT["moab"], "scope": "openid", "state": "s"})
        self.assertNotIn("code", parse_qs(urlparse(no_pkce["Location"]).query) if no_pkce.status_code == 302 else {})

    def test_a_wrong_code_verifier_is_refused(self):
        support.sign_in(self.client, "ann@acme.example")
        _v, challenge = support.pkce_pair()
        code = support.code_from(support.authorize(self.client, "moab", challenge=challenge))
        bad = support.exchange(self.client, "moab", self.secrets["moab"], code, "not-the-verifier" * 4)
        self.assertEqual((bad.status_code, bad.json()["error"]), (400, "invalid_grant"))

    def test_redirect_uris_must_match_exactly(self):
        support.sign_in(self.client, "ann@acme.example")
        _v, challenge = support.pkce_pair()
        response = self.client.get("/authorize/", {"response_type": "code", "client_id": "moab", "redirect_uri": "https://evil.example/cb", "scope": "openid", "code_challenge": challenge, "code_challenge_method": "S256"})
        self.assertNotEqual(response.status_code, 302)  # an error page: never a redirect to an unregistered URI

    def test_a_web_client_cannot_ask_for_the_identity_feed_scopes(self):
        support.sign_in(self.client, "ann@acme.example")
        _v, challenge = support.pkce_pair()
        response = support.authorize(self.client, "moab", challenge=challenge, scope="openid sync:read")
        self.assertNotIn("code", parse_qs(urlparse(response["Location"]).query) if response.status_code == 302 else {})

    def test_a_wrong_client_secret_is_refused(self):
        support.sign_in(self.client, "ann@acme.example")
        verifier, challenge = support.pkce_pair()
        code = support.code_from(support.authorize(self.client, "moab", challenge=challenge))
        self.assertEqual(support.exchange(self.client, "moab", "wrong-secret", code, verifier).status_code, 401)

    def test_client_secrets_are_stored_hashed(self):
        from oauth2_provider.models import Application

        self.assertTrue(Application.objects.get(client_id="moab").client_secret.startswith("pbkdf2_sha256$"))

    # --- refresh, revocation, deactivation ---------------------------------------------------------------------------------
    def test_refresh_rotates_the_token_and_reuse_revokes_the_family(self):
        token = self.tokens("moab")
        refreshed = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]})
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(refreshed.json()["refresh_token"], token["refresh_token"])
        replay = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]})
        self.assertEqual(replay.status_code, 400)
        again = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": refreshed.json()["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]})
        self.assertEqual(again.status_code, 400)  # the whole family is dead

    def test_a_grant_change_shows_up_in_the_next_refreshed_token(self):
        w = self.w
        token = self.tokens("moab")
        access.revoke_role(w.olive, self.ann, w.acme_root, "moab.operator")
        testkit.stored_grant(self.ann, w.south, "moab.viewer")
        refreshed = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]}).json()
        self.assertEqual(support.verified_claims(self.client, refreshed["id_token"])["grants"], {"moab.viewer": [str(w.south.pk)]})

    def test_deactivation_revokes_tokens_so_refresh_is_refused(self):
        token = self.tokens("moab")
        access.set_user_active(self.w.olive, self.ann, False)
        refused = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(self.client.get("/userinfo/", **support.bearer(token["access_token"])).status_code, 401)

    def test_the_refresh_validator_is_a_second_lock_even_if_the_token_was_not_revoked(self):
        """DOT does not check is_active on refresh (S0 finding). Simulate a bypass that deactivates without the signal."""
        from apps.accounts.models import User

        token = self.tokens("moab")
        User.objects.filter(pk=self.ann.pk).update(is_active=False)  # no signal, no revocation
        refused = self.client.post("/token/", {"grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": "moab", "client_secret": self.secrets["moab"]})
        self.assertEqual(refused.status_code, 400)

    # --- step-up and prompt handling ---------------------------------------------------------------------------------------
    def _authorize_url(self, **extra):
        _v, challenge = support.pkce_pair()
        return support.authorize(self.client, "moab", challenge=challenge, **extra)

    def test_prompt_none_without_a_session_answers_login_required_not_a_login_page_or_a_500(self):
        response = self._authorize_url(prompt="none")
        query = parse_qs(urlparse(response["Location"]).query)
        self.assertTrue(response["Location"].startswith(support.REDIRECT["moab"]))
        self.assertEqual((query["error"], query["state"]), (["login_required"], ["st8"]))

    def test_prompt_none_with_a_session_returns_a_code_silently(self):
        support.sign_in(self.client, "ann@acme.example")
        self.assertTrue(support.code_from(self._authorize_url(prompt="none")))

    def test_prompt_login_forces_a_fresh_sign_in_and_advances_auth_time(self):
        support.sign_in(self.client, "ann@acme.example")
        response = self._authorize_url(prompt="login")
        self.assertEqual(response.status_code, 302)
        target = urlparse(response["Location"])
        self.assertEqual(target.path, "/login/")
        query = parse_qs(target.query)
        self.assertEqual(query["reauth"], ["1"])
        self.assertNotIn("prompt", query["next"][0])  # consumed: no loop
        # the login page lets a signed-in user re-authenticate when asked to, instead of bouncing them straight back
        self.assertEqual(self.client.get(response["Location"]).status_code, 200)
        from apps.accounts.models import User

        User.objects.filter(pk=self.ann.pk).update(last_login=timezone.now() - timezone.timedelta(hours=1))
        old = support.verified_claims(self.client, support.login_and_tokens(self.client, "ann@acme.example", "moab", self.secrets)["id_token"])["auth_time"]
        self.client.post("/login/?reauth=1", {"email": "ann@acme.example", "password": testkit.PASSWORD})
        new = support.verified_claims(self.client, support.login_and_tokens(self.client, "ann@acme.example", "moab", self.secrets)["id_token"])["auth_time"]
        self.assertGreater(new, old)

    def test_max_age_forces_reauthentication_when_the_session_is_older_and_not_otherwise(self):
        from apps.accounts.models import User

        support.sign_in(self.client, "ann@acme.example")
        self.assertTrue(support.code_from(self._authorize_url(max_age="3600")))  # fresh enough
        User.objects.filter(pk=self.ann.pk).update(last_login=timezone.now() - timezone.timedelta(seconds=600))
        stale = self._authorize_url(max_age="60")
        self.assertEqual(urlparse(stale["Location"]).path, "/login/")
        self.assertNotIn("max_age", parse_qs(urlparse(stale["Location"]).query)["next"][0])  # stripped: cannot loop
        self.assertTrue(support.code_from(self._authorize_url(max_age="86400")))

    def test_an_anonymous_prompt_login_is_asked_once_not_twice(self):
        response = self._authorize_url(prompt="login")
        query = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(urlparse(response["Location"]).path, "/login/")
        self.assertNotIn("reauth", query)
        self.assertNotIn("prompt", query["next"][0])
