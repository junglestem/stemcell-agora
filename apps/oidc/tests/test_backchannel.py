"""Back-channel credential validation (issue #34, docs/consumer-contract.md section 3): an app's own login screen sends what the user typed to
Agora's token endpoint (the OAuth password grant, django-oauth-toolkit's standard machinery) and Agora, the sole credential authority, checks
it with Django's `authenticate`. These tests are the app's side of that call: a registered login client, a user, the form-encoded POST."""
from datetime import timedelta
from urllib.parse import urlparse

from django.test import Client, TestCase
from django.utils import timezone
from oauth2_provider.models import AccessToken

from apps.access import services as access
from apps.accounts import services as accounts
from apps.core.models import LoginAttempt
from apps.oidc import clients
from apps.oidc.models import ClientProfile
from config import testkit
from config.testkit import member

from . import support
from .support import with_issuer_key

LOGIN_CLIENTS = """
[[clients]]
id = "canopy-login"
name = "Canopy login screen"
kind = "login"
audience = "canopy"

[[clients]]
id = "moab-login"
name = "Moab login screen"
kind = "login"
audience = "moab"
"""


def validate(client, client_id, secret, email, password, scope="openid profile email", **extra):
    """What an app's login view sends. `username` is the OAuth parameter name; Agora's account key is the email."""
    return client.post("/token/", {"grant_type": "password", "username": email, "password": password, "scope": scope, "client_id": client_id, "client_secret": secret, **extra})


@with_issuer_key
class BackchannelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        self.secrets = support.register_clients()
        self.secrets.update({a.client_id: a.secret for a in clients.apply(clients.parse(LOGIN_CLIENTS))})
        self.ann = member(self.w.olive, self.w.acme, "ann@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.north, "canopy.viewer"), (self.w.acme_root, "moab.operator"))

    def check(self, email="ann@acme.example", password=testkit.PASSWORD, client_id="canopy-login", **extra):
        return validate(self.client, client_id, self.secrets.get(client_id, "x"), email, password, **extra)

    # --- accepted ---------------------------------------------------------------------------------------------------------------
    def test_valid_credentials_are_accepted_for_a_registered_client_and_name_the_identity(self):
        response = self.check()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual((body["token_type"], body["scope"]), ("Bearer", "openid profile email"))
        # DOT issues no ID token for this grant; the identity is read from /userinfo/ with the access token. The app resolves it by `sub`
        # (permanent) and takes this audience's grants only.
        info = self.client.get("/userinfo/", **support.bearer(body["access_token"])).json()
        self.assertEqual((info["sub"], info["email"]), (str(self.ann.pk), "ann@acme.example"))
        self.assertEqual(info["grants"], {"canopy.viewer": [str(self.w.north.pk)]})

    def test_the_audience_is_the_clients_not_the_users(self):
        token = self.check(client_id="moab-login").json()["access_token"]
        grants = self.client.get("/userinfo/", **support.bearer(token)).json()["grants"]
        self.assertEqual(set(grants), {"moab.operator"})  # no canopy.* key: ann holds one, but this client's audience is moab
        self.assertIn(str(self.w.acme_root.pk), grants["moab.operator"])

    def test_the_email_is_matched_the_way_agoras_own_login_does(self):
        self.assertEqual(self.check(email="  ANN@Acme.Example ").status_code, 200)

    def test_backchannel_success_leaves_the_browser_session_subject_to_max_age(self):
        browser = Client()
        support.sign_in(browser, self.ann.email)
        old_login = timezone.now() - timedelta(minutes=10)
        type(self.ann).objects.filter(pk=self.ann.pk).update(last_login=old_login)

        self.assertEqual(self.check().status_code, 200)
        self.ann.refresh_from_db()
        self.assertEqual(self.ann.last_login, old_login)

        _, challenge = support.pkce_pair()
        response = support.authorize(browser, "canopy", challenge=challenge, max_age="60")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlparse(response["Location"]).path, "/login/")

    def test_backchannel_success_resumes_cache_aging_while_sync_fails(self):
        cache = support.ReferenceCache()
        token = support.client_credentials(self.client, "moab-sync", self.secrets["moab-sync"], "sync:read sync:credentials").json()["access_token"]
        now = timezone.now()
        cache.apply(self.client.get("/sync/v1/feed", **support.bearer(token)).json(), now)
        cache.unreachable(now + timedelta(hours=7))
        recovered = now + timedelta(days=2)

        self.assertEqual(self.client.get("/sync/v1/feed", **support.bearer("invalid")).status_code, 401)
        self.assertEqual(self.check().status_code, 200)
        cache.contact(recovered)

        self.assertIsNone(cache.outage_since)
        self.assertEqual(cache.last_synced_at, now)
        self.assertEqual(cache.age(recovered), 7 * 3600)
        self.assertIsNotNone(cache.login(self.ann.email, testkit.PASSWORD, now=recovered))
        self.assertIsNone(cache.login(self.ann.email, testkit.PASSWORD, now=recovered + timedelta(hours=1, seconds=1)))

    def test_the_credentials_are_never_stored_by_the_token_endpoint(self):
        self.check()
        self.assertEqual(AccessToken.objects.filter(user=self.ann).count(), 1)
        self.assertNotIn(testkit.PASSWORD, str(list(AccessToken.objects.values())))

    def test_the_app_revokes_the_token_once_it_has_read_the_identity(self):
        """The session is the app's own (docs/consumer-contract.md section 3, steps 2 and 4): the token is spent after /userinfo/."""
        body = self.check().json()
        self.assertEqual(self.client.get("/userinfo/", **support.bearer(body["access_token"])).status_code, 200)
        revoked = self.client.post("/revoke_token/", {"token": body["access_token"], "client_id": "canopy-login", "client_secret": self.secrets["canopy-login"]})
        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(self.client.get("/userinfo/", **support.bearer(body["access_token"])).status_code, 401)

    # --- refused ----------------------------------------------------------------------------------------------------------------
    def test_invalid_credentials_are_refused_without_saying_which_part_was_wrong(self):
        wrong_password = self.check(password="not-the-password")
        unknown_user = self.check(email="nobody@acme.example")
        for response in (wrong_password, unknown_user):
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error"], "invalid_grant")
            self.assertNotIn("access_token", response.json())
        self.assertEqual(wrong_password.json(), unknown_user.json())
        self.assertFalse(AccessToken.objects.exists())

    def test_an_empty_password_or_username_is_a_malformed_request_not_a_check(self):
        self.assertEqual(self.check(password="").status_code, 400)
        self.assertEqual(self.check(email="").status_code, 400)

    def test_a_nul_byte_is_refused_not_a_server_error(self):
        self.assertEqual(self.check(email="ann@acme.example\x00").json()["error"], "invalid_grant")

    def test_a_deactivated_user_is_refused_even_with_the_right_password(self):
        access.set_user_active(self.w.olive, self.ann, False)
        self.assertEqual(self.check().json()["error"], "invalid_grant")

    def test_a_user_with_no_role_in_the_clients_audience_is_refused_even_with_the_right_password(self):
        member(self.w.olive, self.w.acme, "bea@acme.example", (self.w.north, "agora.site_manager"), (self.w.north, "moab.operator"))
        self.assertEqual(self.check(email="bea@acme.example").json()["error"], "invalid_grant")  # canopy: no role there
        self.assertEqual(self.check(email="bea@acme.example", client_id="moab-login").status_code, 200)

    def test_an_unregistered_client_is_refused(self):
        response = validate(self.client, "not-registered", "whatever", "ann@acme.example", testkit.PASSWORD)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "invalid_client")
        self.assertFalse(AccessToken.objects.exists())

    def test_a_registered_client_with_the_wrong_secret_is_refused(self):
        response = validate(self.client, "canopy-login", "wrong-secret", "ann@acme.example", testkit.PASSWORD)
        self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"))

    def test_only_a_login_client_may_use_the_password_grant(self):
        """The grant is on in DOT's settings, so the registration is the whole restriction: a web client (code flow) and a sync client
        (client credentials) are refused it (before any password is checked, so they are no password oracle either), and a login client is
        refused the other flows."""
        for client_id in ("canopy", "moab", "canopy-sync", "moab-sync"):
            response = self.check(client_id=client_id)
            self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_grant"), client_id)
        self.assertFalse(AccessToken.objects.exists())
        self.assertFalse(LoginAttempt.objects.exists())  # no credential check ran, so nothing was counted against the account
        for grant in ("client_credentials", "authorization_code"):
            response = self.client.post("/token/", {"grant_type": grant, "client_id": "canopy-login", "client_secret": self.secrets["canopy-login"], "scope": "openid", "code": "x", "redirect_uri": "https://x.example/"})
            self.assertEqual(response.status_code, 400, grant)
            self.assertEqual(response.json()["error"], "unauthorized_client", grant)

    def test_a_login_client_cannot_ask_for_the_feed_scopes(self):
        self.assertEqual(self.check(scope="sync:read sync:credentials").json()["error"], "invalid_scope")
        self.assertEqual(self.check(scope="openid sync:read").json()["error"], "invalid_scope")

    def test_a_login_client_cannot_start_the_browser_flow(self):
        verifier, challenge = support.pkce_pair()
        support.sign_in(self.client, "ann@acme.example")
        response = self.client.get("/authorize/", {"response_type": "code", "client_id": "canopy-login", "redirect_uri": "https://canopy.acme.jstem.io/oidc/callback/", "scope": "openid", "code_challenge": challenge, "code_challenge_method": "S256"})
        self.assertNotEqual(response.status_code, 302)

    def test_the_password_grant_is_not_advertised_as_a_web_flow(self):
        doc = self.client.get("/.well-known/openid-configuration").json()
        self.assertIn("password", doc["grant_types_supported"])
        self.assertEqual(doc["response_types_supported"], ["code"])

    # --- throttling (Django/DOT norms: the throttle the project already uses for sign-in, keyed per account) ----------------------
    def test_repeated_failures_lock_the_account_out_of_the_back_channel_and_the_right_password_is_then_refused_too(self):
        for _ in range(8):
            self.assertEqual(self.check(password="wrong-password-1").status_code, 400)
        locked = self.check()
        self.assertEqual((locked.status_code, locked.json()["error"]), (400, "invalid_grant"))  # the same answer as a wrong password: nothing leaks
        self.assertEqual(self.check(email="bea@acme.example").status_code, 400)  # another account is a plain failure, not blocked by ann's
        self.assertFalse(AccessToken.objects.exists())

    def test_the_lockout_is_per_account_not_per_app_so_one_apps_failures_do_not_lock_everyone_out(self):
        """The caller of a back-channel check is the app's server: one address for all of its users. Keying on it would let eight typos
        from eight different people lock every user of that app out."""
        member(self.w.olive, self.w.acme, "bea@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.north, "canopy.viewer"))
        for n in range(10):
            self.check(email=f"typo{n}@acme.example", password="wrong-password-1")
        self.assertEqual(self.check(email="bea@acme.example").status_code, 200)
        self.assertEqual(self.check().status_code, 200)

    def test_back_channel_failures_do_not_lock_the_account_out_of_agoras_own_login_and_the_reverse(self):
        for _ in range(8):
            self.check(password="wrong-password-1")
        self.assertEqual(self.client.post("/login/", {"email": "ann@acme.example", "password": testkit.PASSWORD}).status_code, 302)
        self.client.logout()
        accounts.set_password(self.ann, testkit.PASSWORD)
        LoginAttempt.objects.all().delete()
        for _ in range(8):
            self.client.post("/login/", {"email": "ann@acme.example", "password": "wrong-password-1"})
        self.assertEqual(self.check().status_code, 200)

    def test_a_success_clears_the_accounts_failures(self):
        for _ in range(7):
            self.check(password="wrong-password-1")
        self.assertEqual(self.check().status_code, 200)
        for _ in range(7):
            self.check(password="wrong-password-1")
        self.assertEqual(self.check().status_code, 200)

    def test_the_failures_recorded_hold_hashes_not_emails(self):
        self.check(password="wrong-password-1")
        rows = list(LoginAttempt.objects.filter(scope="backchannel"))
        self.assertEqual(len(rows), 1)  # the account key only
        self.assertNotIn("ann@acme.example", rows[0].key_hash)


@with_issuer_key
class DeclarationTests(TestCase):
    def test_a_login_client_is_declared_without_redirects_and_with_the_password_grant(self):
        applied = clients.apply(clients.parse(LOGIN_CLIENTS))
        self.assertTrue(all(a.created and a.secret for a in applied))
        profile = ClientProfile.objects.get(application__client_id="canopy-login")
        self.assertEqual((profile.kind, profile.audience, profile.scopes), ("login", "canopy", "openid profile email"))
        self.assertEqual(profile.application.authorization_grant_type, "password")
        self.assertEqual(profile.application.client_type, "confidential")
        self.assertEqual(profile.application.redirect_uris, "")

    def test_a_login_client_is_declared_correctly_or_refused(self):
        base = '[[clients]]\nid = "x1"\nkind = "login"\naudience = "canopy"\n'
        self.assertEqual(clients.parse(base)[0].scopes, ("openid", "profile", "email"))
        for label, text in {
            "redirects": base + 'redirect_uris = ["https://a.example/cb"]\n',
            "feed scope": base + 'scopes = ["sync:read"]\n',
            "push url": base + 'push_url = "https://canopy.acme.jstem.io/sync/push/"\n',
            "kernel audience": base.replace("canopy", "agora"),
        }.items():
            with self.assertRaises(clients.ClientConfigError, msg=label):
                clients.parse(text)
