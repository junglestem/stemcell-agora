"""Break-glass local admin, per the suite standard: CLI-provisioned, unadvertised path, narrow scope, every use logged and alerted,
password rotates after use. And it is isolated: it can touch Agora's own OIDC configuration and nothing about identity."""
import ast
import io
import logging
import os
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings

from apps.breakglass import services
from apps.breakglass.models import BreakGlassAccount, BreakGlassEvent
from apps.oidc.tests import support
from apps.outbox.models import OutboxMessage
from config import testkit

PW = "g" * 40
LOGIN = f"/{settings.BREAKGLASS_LOGIN_PATH}/login/"
HOME = f"/{settings.BREAKGLASS_LOGIN_PATH}/"


class ProvisioningTests(TestCase):
    def test_it_is_created_from_the_command_line_only_and_once(self):
        out = io.StringIO()
        call_command("provision_breakglass", "--generate", stdout=out)
        self.assertIn("password (shown once", out.getvalue())
        self.assertEqual(BreakGlassAccount.objects.count(), 1)
        with self.assertRaises(CommandError):
            call_command("provision_breakglass", "--generate")
        self.assertEqual(BreakGlassEvent.objects.filter(kind="provision").count(), 1)

    def test_the_password_comes_from_the_environment_never_an_argument_and_must_be_strong(self):
        with mock.patch.dict(os.environ, {"BREAKGLASS_PASSWORD": "short"}), self.assertRaises(CommandError):
            call_command("provision_breakglass")
        with mock.patch.dict(os.environ, {"BREAKGLASS_PASSWORD": PW}):
            call_command("provision_breakglass")
        self.assertTrue(BreakGlassAccount.objects.get().password.startswith("pbkdf2_sha256$"))
        with self.assertRaises(CommandError):  # there is no --password option at all
            call_command("provision_breakglass", "--password", "x")

    def test_there_is_no_ui_to_create_it(self):
        self.assertEqual(self.client.post(f"{HOME}create/", {"password": PW}).status_code, 404)
        self.assertFalse(BreakGlassAccount.objects.exists())


class SignInTests(TestCase):
    def setUp(self):
        services.provision(PW)

    def sign_in(self, password=PW, username="breakglass", **kw):
        return self.client.post(LOGIN, {"username": username, "password": password}, **kw)

    def test_the_path_is_configured_and_not_the_obvious_one(self):
        self.assertNotIn(settings.BREAKGLASS_LOGIN_PATH, {"admin", "login", "breakglass", "break-glass"})
        self.assertEqual(self.client.get(LOGIN).status_code, 200)

    def test_it_is_unadvertised_no_page_links_to_it(self):
        w = testkit.World()
        support_pages = ["/login/", "/password/reset/"]
        self.client.post("/login/", {"email": w.olive.email, "password": testkit.PASSWORD})
        support_pages += ["/", "/t/acme/", "/t/acme/people/", "/t/acme/sites/", "/t/acme/locations/", "/t/acme/audit/", "/account/password/"]
        self.client.logout()
        self.client.post("/login/", {"email": w.padmin.email, "password": testkit.PASSWORD})
        support_pages += ["/platform/", "/platform/audit/"]
        for page in support_pages:
            response = self.client.get(page, follow=True)
            self.assertNotIn(settings.BREAKGLASS_LOGIN_PATH, response.content.decode(), page)
        self.assertEqual(self.client.get("/robots.txt").status_code, 404)

    def test_a_good_sign_in_is_logged_alerted_and_marks_the_password_for_rotation(self):
        with override_settings(BREAKGLASS_ALERT_TO="ops@jungle.example"), self.assertLogs("agora.breakglass", level=logging.WARNING) as logs:
            response = self.sign_in(HTTP_USER_AGENT="curl/8")
        self.assertEqual((response.status_code, response["Location"]), (302, HOME))
        event = BreakGlassEvent.objects.get(kind="login.success")
        self.assertEqual(event.user_agent, "curl/8")
        self.assertIn("USED", logs.output[0])
        self.assertEqual(OutboxMessage.objects.get().to_email, "ops@jungle.example")  # alerts go through the outbox like all mail
        self.assertTrue(BreakGlassAccount.objects.get().rotation_required)

    def test_after_any_use_new_sign_ins_are_refused_until_the_password_is_rotated(self):
        self.sign_in()
        self.client.post(f"{HOME}logout/")
        refused = self.sign_in()  # the CORRECT password, but it has been used
        self.assertEqual(refused.status_code, 200)
        self.assertTrue(BreakGlassEvent.objects.filter(kind="login.refused_rotation_pending").exists())
        out = io.StringIO()
        call_command("rotate_breakglass", "--generate", stdout=out)
        new = out.getvalue().split("password (shown once; put it in the vault now): ")[1].strip()
        self.assertEqual(self.sign_in(PW).status_code, 200)  # the old password is dead
        self.assertEqual(self.sign_in(new).status_code, 302)

    def test_failures_are_uniform_logged_and_throttled_with_an_alert_on_lockout(self):
        with override_settings(BREAKGLASS_ALERT_TO="ops@jungle.example"), self.assertLogs("agora.breakglass", level=logging.WARNING):
            bodies = {self.sign_in("wrong", username=u).content.decode().count("not accepted") for u in ("breakglass", "nobody")}
            for _ in range(settings.LOGIN_THROTTLE_MAX_FAILURES):
                self.sign_in("wrong")
            self.assertEqual(self.sign_in(PW).status_code, 200)  # locked out even for the right password
        self.assertEqual(bodies, {1})
        self.assertTrue(BreakGlassEvent.objects.filter(kind="login.failure").exists())
        self.assertTrue(BreakGlassEvent.objects.filter(kind="login.blocked").exists())
        self.assertTrue(OutboxMessage.objects.filter(subject__contains="locked out").exists())

    def test_the_session_is_short_and_the_log_cannot_be_edited(self):
        self.sign_in()
        self.assertEqual(self.client.get(HOME).status_code, 200)
        with override_settings(BREAKGLASS_SESSION_SECONDS=-1):
            self.assertEqual(self.client.get(HOME).status_code, 302)
        for sql in ("UPDATE breakglass_breakglassevent SET kind = 'x'", "DELETE FROM breakglass_breakglassevent", "TRUNCATE breakglass_breakglassevent"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)

    def test_a_break_glass_session_is_not_a_signed_in_user_and_shows_no_icon_bar(self):
        self.sign_in()
        response = self.client.get(HOME)
        self.assertNotIn("app-switcher", response.content.decode())
        self.assertEqual(self.client.get("/").status_code, 302)  # not a console user


@support.with_issuer_key
class ScopeTests(TestCase):
    """Local triage and OIDC-config repair: yes. Mint users, change RBAC: no, structurally."""

    def setUp(self):
        services.provision(PW)
        self.secrets = support.register_clients()
        self.client.post(LOGIN, {"username": "breakglass", "password": PW})

    def test_triage_shows_local_health(self):
        body = self.client.get(HOME).content.decode()
        self.assertIn("Signing key", body)
        self.assertIn("valid", body)
        self.assertIn(settings.AGORA_ISSUER, body)
        self.assertIn("awaiting rotation", body)

    def test_it_can_rotate_a_client_secret_and_repair_redirect_uris_and_each_use_is_logged_and_alerted(self):
        with override_settings(BREAKGLASS_ALERT_TO="ops@jungle.example"), self.assertLogs("agora.breakglass", level=logging.WARNING):
            rotated = self.client.post(f"{HOME}clients/moab/rotate/")
            self.assertContains(rotated, "Shown once")
            fixed = self.client.post(f"{HOME}clients/moab/redirects/", {"redirect_uris": "https://moab.fixed.jstem.io/cb/"})
        self.assertEqual(fixed.status_code, 302)
        actions = list(BreakGlassEvent.objects.filter(kind="action").values_list("detail__what", flat=True))
        self.assertIn("rotate client secret", actions)
        self.assertIn("set redirect uris", actions)
        subjects = set(OutboxMessage.objects.values_list("subject", flat=True))
        self.assertTrue(any("secret rotated" in s for s in subjects) and any("redirect URIs changed" in s for s in subjects))

    def test_a_bad_redirect_repair_is_refused_not_applied(self):
        response = self.client.post(f"{HOME}clients/moab/redirects/", {"redirect_uris": "http://insecure.example/cb"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "moab", status_code=400)

    def test_it_has_no_route_that_touches_users_grants_tenants_or_locations(self):
        from django.urls import get_resolver

        names = {p.name for p in get_resolver("apps.breakglass.urls").url_patterns}
        self.assertEqual(names, {"home", "login", "logout", "clients", "rotate_secret", "set_redirects"})
        for path in ("users/", "grants/", "tenants/", "people/", "invite/", "locations/"):
            self.assertEqual(self.client.get(f"{HOME}{path}").status_code, 404, path)

    def test_it_cannot_reach_the_management_console(self):
        for path in ("/platform/", "/t/acme/", "/t/platform/people/"):
            self.assertIn(self.client.get(path).status_code, (302, 404))

    def test_the_app_imports_nothing_from_identity_or_rbac(self):
        forbidden = ("apps.accounts", "apps.access", "apps.tenancy", "apps.locations", "apps.console", "django.contrib.auth.models", "django.contrib.auth")
        offenders = []
        for path in (Path(settings.BASE_DIR) / "apps" / "breakglass").rglob("*.py"):
            if "tests" in path.parts or "migrations" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                names = [node.module] if isinstance(node, ast.ImportFrom) and node.module else [a.name for a in node.names] if isinstance(node, ast.Import) else []
                offenders += [f"{path.name}: {n}" for n in names if n.startswith(forbidden) and n != "django.contrib.auth.hashers"]
        self.assertEqual(offenders, [])

    def test_the_account_is_not_a_user_and_has_no_role_or_flag(self):
        names = {f.name for f in BreakGlassAccount._meta.get_fields()}
        self.assertFalse(names & {"user", "is_staff", "is_superuser", "role", "roles", "is_platform_admin"})
