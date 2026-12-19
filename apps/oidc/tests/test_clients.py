import io
import os
from unittest import mock

from django.contrib.auth.hashers import check_password
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.checks import run_checks
from django.test import SimpleTestCase, TestCase, override_settings

from apps.oidc import clients, services
from apps.oidc.models import ClientProfile
from config import testkit

from .support import CLIENTS_TOML, with_issuer_key


class ParseTests(SimpleTestCase):
    def test_a_valid_declaration_parses(self):
        declared = clients.parse(CLIENTS_TOML)
        self.assertEqual([d.id for d in declared], ["moab", "canopy", "moab-reference", "canopy-reference"])
        self.assertEqual(declared[3].scopes, ("sync:read",))
        self.assertEqual(declared[0].scopes, ("openid", "profile", "email"))

    def test_a_deployed_file_with_old_identity_subscriptions_still_parses(self):
        legacy = """
[[clients]]
id = "moab-sync"
kind = "sync"
audience = "moab"
scopes = ["sync:read", "sync:credentials"]
push_url = "https://moab.acme.jstem.io/sync/push/"

[[clients]]
id = "canopy-sync"
kind = "sync"
audience = "canopy"
"""
        self.assertEqual(clients.parse(CLIENTS_TOML + legacy), clients.parse(CLIENTS_TOML))

    def test_bad_declarations_are_refused(self):
        bad = {
            "unknown audience": CLIENTS_TOML.replace('audience = "moab"\nredirect', 'audience = "nobody"\nredirect', 1),
            "kernel module is not an audience": CLIENTS_TOML.replace('audience = "moab"\nredirect', 'audience = "agora"\nredirect', 1),
            "web without redirects": '[[clients]]\nid = "x1"\nkind = "web"\naudience = "moab"\n',
            "sync with redirects": '[[clients]]\nid = "x1"\nkind = "sync"\naudience = "moab"\nredirect_uris = ["https://a.example/cb"]\n',
            "duplicate id": CLIENTS_TOML + CLIENTS_TOML,
            "bad id": '[[clients]]\nid = "Bad Id"\nkind = "sync"\naudience = "moab"\n',
            "scope outside kind": '[[clients]]\nid = "x1"\nkind = "sync"\naudience = "moab"\nscopes = ["openid"]\n',
            "bad kind": '[[clients]]\nid = "x1"\nkind = "other"\naudience = "moab"\n',
        }
        for label, text in bad.items():
            with self.assertRaises(clients.ClientConfigError, msg=label):
                clients.parse(text)


@with_issuer_key
class ApplyTests(TestCase):
    def test_apply_creates_clients_with_profiles_and_shows_each_secret_once(self):
        applied = clients.apply(clients.parse(CLIENTS_TOML))
        self.assertTrue(all(a.created and a.secret for a in applied))
        self.assertEqual(len({a.secret for a in applied}), 4)  # unique per client
        profile = ClientProfile.objects.get(application__client_id="moab-reference")
        self.assertEqual((profile.kind, profile.audience, profile.application.authorization_grant_type), ("sync", "moab", "client-credentials"))
        self.assertTrue(profile.application.skip_authorization)
        self.assertEqual(profile.application.algorithm, "RS256")

    def test_reapplying_is_idempotent_and_never_rotates_a_secret(self):
        first = {a.client_id: a.secret for a in clients.apply(clients.parse(CLIENTS_TOML))}
        again = clients.apply(clients.parse(CLIENTS_TOML))
        self.assertTrue(all(not a.created and a.secret is None for a in again))
        from oauth2_provider.models import Application

        self.assertTrue(check_password(first["moab"], Application.objects.get(client_id="moab").client_secret))

    def test_a_deployment_may_supply_the_secret_through_the_environment(self):
        with mock.patch.dict(os.environ, {"OIDC_CLIENT_SECRET_MOAB_REFERENCE": "vault-supplied-secret-value-0123456789"}):
            applied = {a.client_id: a for a in clients.apply(clients.parse(CLIENTS_TOML))}
        self.assertIsNone(applied["moab-reference"].secret)  # the vault already has it; it is not echoed
        from oauth2_provider.models import Application

        self.assertTrue(check_password("vault-supplied-secret-value-0123456789", Application.objects.get(client_id="moab-reference").client_secret))

    def test_changing_the_declaration_updates_redirects_but_not_the_secret(self):
        clients.apply(clients.parse(CLIENTS_TOML))
        moved = CLIENTS_TOML.replace("https://moab.acme.jstem.io/oidc/callback/", "https://moab2.acme.jstem.io/oidc/callback/")
        clients.apply(clients.parse(moved))
        self.assertEqual(services.list_clients()[[c["client_id"] for c in services.list_clients()].index("moab")]["redirect_uris"], ["https://moab2.acme.jstem.io/oidc/callback/"])

    def test_insecure_redirects_are_refused_outside_debug(self):
        text = CLIENTS_TOML.replace("https://moab.acme.jstem.io/oidc/callback/", "http://moab.acme.jstem.io/oidc/callback/")
        with self.assertRaises(clients.ClientConfigError):
            clients.apply(clients.parse(text))

    def test_rotation_returns_a_new_secret_once_and_the_old_one_stops_working(self):
        from oauth2_provider.models import Application

        old = {a.client_id: a.secret for a in clients.apply(clients.parse(CLIENTS_TOML))}["moab"]
        new = services.rotate_client_secret("moab")
        stored = Application.objects.get(client_id="moab").client_secret
        self.assertTrue(check_password(new, stored) and not check_password(old, stored))
        with self.assertRaises(clients.ClientConfigError):
            services.rotate_client_secret("nope")

    def test_redirect_repair_validates(self):
        clients.apply(clients.parse(CLIENTS_TOML))
        self.assertEqual(services.set_redirect_uris("moab", ["https://moab.fixed.jstem.io/cb/"]), ["https://moab.fixed.jstem.io/cb/"])
        for bad in ([], ["http://insecure.example/cb"], ["not a uri"]):
            with self.assertRaises(clients.ClientConfigError, msg=str(bad)):
                services.set_redirect_uris("moab", bad)
        with self.assertRaises(clients.ClientConfigError):
            services.set_redirect_uris("moab-reference", ["https://x.example/cb"])  # sync clients take none

    def test_the_sync_command_applies_the_declaration_file_and_prints_secrets_once(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(CLIENTS_TOML)
            f.flush()
            out = io.StringIO()
            with override_settings(OIDC_CLIENTS_FILE=f.name):
                call_command("sync_oidc_clients", stdout=out)
                again = io.StringIO()
                call_command("sync_oidc_clients", stdout=again)
        self.assertEqual(out.getvalue().count("client_secret"), 4)
        self.assertEqual(again.getvalue().count("client_secret"), 0)
        self.assertIn("moab: created", out.getvalue())

    def test_vault_only_mode_never_generates_or_prints_a_secret(self):
        """Deploy hooks keep their logs: a new client without its OIDC_CLIENT_SECRET_<ID> is refused, nothing is applied."""
        import tempfile

        from oauth2_provider.models import Application

        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(CLIENTS_TOML)
            f.flush()
            with override_settings(OIDC_CLIENTS_FILE=f.name), self.assertRaisesMessage(CommandError, "is not set"):
                call_command("sync_oidc_clients", "--vault-only", stdout=io.StringIO())
            self.assertEqual(Application.objects.count(), 0)
            env = {clients.secret_env_name(d.id): f"vault-secret-for-{d.id}-0123456789abcdef" for d in clients.parse(CLIENTS_TOML)}
            out = io.StringIO()
            with override_settings(OIDC_CLIENTS_FILE=f.name), mock.patch.dict(os.environ, env):
                call_command("sync_oidc_clients", "--vault-only", stdout=out)
        self.assertNotIn("client_secret", out.getvalue())
        self.assertNotIn("vault-secret-for", out.getvalue())
        self.assertEqual(Application.objects.count(), 4)

    def test_a_broken_file_is_a_command_error(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write('[[clients]]\nid = "x1"\nkind = "web"\naudience = "moab"\n')
            f.flush()
            with override_settings(OIDC_CLIENTS_FILE=f.name), self.assertRaises((CommandError, clients.ClientConfigError)):
                call_command("sync_oidc_clients")


class DeployCheckTests(SimpleTestCase):
    def ids(self, **overrides):
        with override_settings(**overrides):
            return {m.id for m in run_checks(include_deployment_checks=True) if m.id.startswith("oidc.")}

    def test_a_deploy_without_a_signing_key_is_refused(self):
        self.assertIn("oidc.E001", self.ids(OIDC_RSA_PRIVATE_KEY=""))

    def test_a_garbage_or_short_key_is_refused_and_a_good_one_passes(self):
        self.assertIn("oidc.E002", self.ids(OIDC_RSA_PRIVATE_KEY="not a key"))
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        short = rsa.generate_private_key(public_exponent=65537, key_size=1024).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.assertIn("oidc.E003", self.ids(OIDC_RSA_PRIVATE_KEY=short))
        self.assertFalse({"oidc.E001", "oidc.E002", "oidc.E003"} & self.ids(OIDC_RSA_PRIVATE_KEY=testkit.test_key_pem()))

    def test_the_overlap_key_must_differ_from_the_active_one(self):
        key = testkit.test_key_pem()
        self.assertIn("oidc.W001", self.ids(OIDC_RSA_PRIVATE_KEY=key, OIDC_RSA_PRIVATE_KEY_INACTIVE=key))

    def test_key_generation_prints_a_usable_key_to_stdout_and_writes_nothing(self):
        out = io.StringIO()
        call_command("generate_oidc_key", stdout=out)
        pem = out.getvalue()
        self.assertTrue(pem.startswith("-----BEGIN PRIVATE KEY-----"))
        self.assertNotIn("oidc.E002", self.ids(OIDC_RSA_PRIVATE_KEY=pem))


@with_issuer_key
class KeyRotationTests(TestCase):
    def test_the_retiring_key_is_published_during_the_overlap_so_old_tokens_still_verify(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        from apps.oidc.tests import support

        w = testkit.World()
        secrets_ = support.register_clients()
        old_key = testkit.test_key_pem()
        support.sign_in(self.client, "olive@acme.example")
        from config.testkit import member

        member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "moab.operator"))
        self.client.logout()
        support.sign_in(self.client, "ann@acme.example")
        old_token = support.login_and_tokens(self.client, "ann@acme.example", "moab", secrets_)["id_token"]
        new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        with override_settings(OAUTH2_PROVIDER=testkit.oauth2_provider_settings(OIDC_RSA_PRIVATE_KEY=new_key, OIDC_RSA_PRIVATE_KEYS_INACTIVE=[old_key])):
            jwks = self.client.get("/.well-known/jwks.json").json()
            self.assertEqual(len(jwks["keys"]), 2)  # new signs; old is still published
            support.verified_claims(self.client, old_token)  # a token minted before the rotation still verifies
            fresh = support.login_and_tokens(self.client, "ann@acme.example", "moab", secrets_)["id_token"]
            self.assertTrue(support.verified_claims(self.client, fresh)["sub"])
        self.assertEqual(len(self.client.get("/.well-known/jwks.json").json()["keys"]), 1)  # overlap over: only the active key
