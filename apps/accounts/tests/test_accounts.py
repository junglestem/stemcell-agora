import re
from pathlib import Path

from django.contrib.staticfiles import finders

from django.core import mail
from django.test import Client, TestCase, override_settings

from apps.accounts import services as accounts, views
from apps.core import services as core, throttle
from apps.outbox import services as outbox
from apps.outbox.models import OutboxMessage
from config import testkit


class UserModelTests(TestCase):
    def test_the_user_model_is_custom_from_the_first_migration(self):
        from django.conf import settings
        from django.db.migrations.loader import MigrationLoader

        self.assertEqual(settings.AUTH_USER_MODEL, "accounts.User")
        initial = MigrationLoader(None).get_migration("accounts", "0001_initial")
        self.assertIn("User", [op.name for op in initial.operations if op.__class__.__name__ == "CreateModel"])

    def test_the_id_is_an_opaque_stable_uuid_and_email_is_lowercased_and_unique(self):
        user = accounts.create_user("  Mixed.Case@Example.COM ", "Mixed Case", testkit.PASSWORD)
        self.assertEqual(user.email, "mixed.case@example.com")
        self.assertEqual(len(str(user.pk)), 36)
        with self.assertRaises(accounts.AccountsError):
            accounts.create_user("MIXED.case@example.com", "Dup")

    def test_the_database_refuses_a_non_lowercase_email(self):
        from django.db import IntegrityError, transaction

        from apps.accounts.models import User

        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create(email="Upper@Example.com", name="X")

    def test_an_invited_user_has_no_usable_password_until_they_choose_one(self):
        user = accounts.create_user("new@example.com", "New")
        self.assertFalse(user.has_usable_password())
        self.assertIsNone(accounts.authenticate_password(_post(), "new@example.com", ""))

    def test_there_is_exactly_one_password_hasher_pinned_for_the_sync_feed(self):
        from django.conf import settings

        self.assertEqual(settings.PASSWORD_HASHERS, ["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
        self.assertTrue(accounts.create_user("h@example.com", "H", testkit.PASSWORD).password.startswith("pbkdf2_sha256$"))


class SignInTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = accounts.create_user("sam@example.com", "Sam", testkit.PASSWORD)

    def post(self, email="sam@example.com", password=testkit.PASSWORD, **extra):
        return self.client.post("/login/", {"email": email, "password": password, **extra})

    def test_a_good_sign_in_redirects_and_starts_a_session(self):
        response = self.post()
        self.assertEqual((response.status_code, response["Location"]), (302, "/"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_failures_are_one_uniform_message_for_every_cause(self):
        accounts.create_user("off@example.com", "Off", testkit.PASSWORD)
        accounts.set_active(accounts.get_by_email("off@example.com"), False)
        bodies = {self.post(*args).content.decode() for args in [("sam@example.com", "wrong password here"), ("nobody@example.com", "x" * 14), ("off@example.com", testkit.PASSWORD)]}
        errors = {re.search(r'role="alert">(.*?)</p>', b, re.S).group(1) for b in bodies}
        self.assertEqual(len(errors), 1)

    def test_repeated_failures_throttle_and_even_the_right_password_is_then_refused(self):
        from django.conf import settings

        for _ in range(settings.LOGIN_THROTTLE_MAX_FAILURES):
            self.post(password="wrong password here")
        response = self.post()  # the correct password
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_throttle_is_per_account_and_per_address(self):
        from django.conf import settings

        for _ in range(settings.LOGIN_THROTTLE_MAX_FAILURES):
            self.client.post("/login/", {"email": "target@example.com", "password": "nope nope nope"}, REMOTE_ADDR="10.0.0.1")
        # another address, same account: still blocked (per account)
        self.assertTrue(throttle.is_blocked("login", "target@example.com", "10.0.0.2"))
        # same address, another account: blocked (per address)
        self.assertTrue(throttle.is_blocked("login", "other@example.com", "10.0.0.1"))
        self.assertFalse(throttle.is_blocked("login", "other@example.com", "10.0.0.3"))

    def test_sign_in_never_redirects_off_site(self):
        for target in ("https://evil.example/x", "//evil.example/x", "javascript:alert(1)"):
            self.assertEqual(self.post(next=target)["Location"], "/")
            self.client.post("/logout/")
        self.assertEqual(self.post(next="/authorize/?client_id=x")["Location"], "/authorize/?client_id=x")

    def test_logout_is_post_only_and_ends_the_session(self):
        self.post()
        self.assertEqual(self.client.get("/logout/").status_code, 405)
        self.client.post("/logout/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_session_key_changes_on_sign_in(self):
        self.client.get("/login/")
        before = self.client.session.session_key
        self.post()
        self.assertNotEqual(self.client.session.session_key, before)

    def test_a_password_change_ends_other_sessions_and_needs_the_current_password(self):
        self.post()
        other = self.client_class()
        other.post("/login/", {"email": "sam@example.com", "password": testkit.PASSWORD})
        bad = self.client.post("/settings/security/", {"current": "wrong", "password": "another long passphrase 7", "confirm": "another long passphrase 7"})
        self.assertContains(bad, "not your current password")
        ok = self.client.post("/settings/security/", {"current": testkit.PASSWORD, "password": "another long passphrase 7", "confirm": "another long passphrase 7"})
        self.assertContains(ok, "Password changed")
        self.assertEqual(self.client.get("/settings/security/").status_code, 200)  # this session survives
        self.assertEqual(other.get("/settings/security/").status_code, 302)  # the other does not


    def test_account_holds_the_password_form_and_the_old_route_still_works(self):
        self.post()
        settings_page = self.client.get("/settings/")
        self.assertContains(settings_page, "<title>Account · Agora</title>")
        self.assertContains(settings_page, "<h1>Account</h1>")
        self.assertRedirects(self.client.get("/account/profile"), "/settings/", status_code=301)
        self.assertContains(settings_page, 'action="/settings/security/"')
        self.assertContains(settings_page, "Current password")
        self.assertContains(self.client.get("/settings/security/"), "<h1>Security</h1>")
        self.assertEqual(Client().get("/settings/")["Location"].split("?")[0], "/login/")

    def test_the_profile_disclosure_links_to_account_and_security(self):
        self.post()
        body = self.client.get("/settings/").content.decode()
        profile = body[body.index('class="shell-profile"'):body.index('id="shell-search-trigger"')]
        self.assertRegex(profile, r'<a href="/settings/">(?:(?!</a>)[\s\S])*<span>Account</span></a>')
        self.assertRegex(profile, r'<a href="/settings/security/">(?:(?!</a>)[\s\S])*<span>Security</span></a>')
        self.assertIn("Log out", profile)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class LoginScreenTests(TestCase):
    """The screen itself (issue #40): the owner's rulings, as rendered."""

    def setUp(self):
        self.html = self.client.get("/login/").content.decode()

    def test_the_identifier_is_the_email_address_and_is_never_called_a_username(self):
        self.assertIn('name="email" type="email" placeholder="email" aria-label="Email"', self.html)
        self.assertNotRegex(self.html.lower(), r'(placeholder|aria-label|title)="[^"]*username|>[^<]*username')  # (`autocomplete="username"` is the browser's token for it, not a label)

    def test_the_product_name_and_the_tagline_in_lowercase_italics(self):
        from django.contrib.staticfiles import finders

        self.assertIn('<span class="login-tagline">smarter systems, brilliant business.</span>', self.html)
        self.assertRegex(open(finders.find("core/base.css")).read(), r"\.login-tagline \{[^}]*font-size:\.75em; font-style:italic")

    def test_nothing_else_is_on_the_screen(self):
        from django.conf import settings

        lowered = self.html.lower()
        for absent in ("sign up", "sign-up", "register", "create account", settings.BREAKGLASS_LOGIN_PATH, "break-glass", "breakglass", "local sign-in", "data-theme-option", "theme-item"):
            self.assertNotIn(absent, lowered, absent)
        self.assertEqual(self.html.count("<a "), 2)  # the logo's home link and "Forgot password?"
        self.assertIn('<a href="/password/reset/">Forgot password?</a>', self.html)

    def test_account_entry_uses_the_default_theme_for_every_deployment_theme(self):
        world = testkit.World()
        logo = Path(finders.find("core/img/junglestem-logo.png")).read_bytes()
        colors = core.derive("#226622")
        core.save_generated_logo(world.acme, "#226622", colors["light"], colors["dark"], png=logo)
        user = accounts.create_user("recover@example.com", "Recover", testkit.PASSWORD)
        accounts.send_reset_email(user)
        outbox.drain()
        confirm_path = re.search(r"https?://[^/\s]+(/password/set/\S+)", mail.outbox[-1].body).group(1)
        for choice in core.theme_choices(world.acme):
            theme = choice["id"]
            core.set_tenant_theme(world.acme, theme)
            for path, status in (
                ("/login/", 200),
                ("/password/reset/", 200),
                (confirm_path, 200),
                ("/password/set/invalid/invalid/", 400),
            ):
                with self.subTest(theme=theme, path=path):
                    response = self.client.get(path)
                    self.assertContains(
                        response,
                        '<html lang="en" data-palette="junglestem" data-theme-lock="default">',
                        status_code=status,
                    )
                    self.assertNotContains(response, 'id="logo-theme"', status_code=status)

    def test_a_failed_sign_in_never_says_which_field_failed(self):
        testkit.user("ann@acme.example")
        wrong_password = self.client.post("/login/", {"email": "ann@acme.example", "password": "nope"}).content.decode()
        unknown_account = self.client.post("/login/", {"email": "nobody@acme.example", "password": "nope"}).content.decode()
        error = lambda html: re.search(r'<p class="login-error" role="alert">(.*?)</p>', html).group(1)  # noqa: E731
        self.assertEqual(error(wrong_password), error(unknown_account))
        self.assertEqual(error(wrong_password), views.LOGIN_FAILED)
        self.assertNotRegex(error(wrong_password).lower(), r"password (is )?(wrong|incorrect|invalid)|no such|unknown|not found|username")


class ReauthParameterTests(TestCase):
    """`?reauth=1` (set only by the issuer) makes a signed-in user sign in again; any other value is not a request to."""

    def setUp(self):
        accounts.create_user("sam@example.com", "Sam", testkit.PASSWORD)
        self.client.post("/login/", {"email": "sam@example.com", "password": testkit.PASSWORD})

    def test_only_the_exact_value_forces_a_fresh_sign_in(self):
        self.assertContains(self.client.get("/login/?reauth=1"), "Confirm it is you")
        for value in ("0", "false", "nan", "", "yes"):
            response = self.client.get("/login/", {"reauth": value})
            self.assertEqual(response.status_code, 302, value)  # already signed in, not asked to confirm


class SetPasswordAndResetTests(TestCase):
    def link(self):
        outbox.drain()
        body = mail.outbox[-1].body
        return re.search(r"https?://[^/\s]+(/password/set/\S+)", body).group(1)

    def test_an_invite_link_sets_a_first_password_once(self):
        user = accounts.create_user("inv@example.com", "Inv")
        accounts.send_invite_email(user, "Acme")
        path = self.link()
        self.assertEqual(self.client.get(path).status_code, 200)
        weak = self.client.post(path, {"password": "short", "confirm": "short"})
        self.assertContains(weak, "too short")
        mismatch = self.client.post(path, {"password": "a perfectly fine passphrase 9", "confirm": "different passphrase 99"})
        self.assertContains(mismatch, "do not match")
        self.assertContains(self.client.post(path, {"password": "a perfectly fine passphrase 9", "confirm": "a perfectly fine passphrase 9"}), "Password saved")
        self.assertEqual(self.client.get(path).status_code, 400)  # single use: the token bound the old hash
        self.assertEqual(self.client.post("/login/", {"email": "inv@example.com", "password": "a perfectly fine passphrase 9"}).status_code, 302)

    def test_invite_and_reset_links_are_root_urls_on_the_issuer_with_no_tenant_prefix(self):
        from django.conf import settings
        user = accounts.create_user("root@example.com", "Root")
        for send in (lambda: accounts.send_invite_email(user, "Acme"), lambda: accounts.send_reset_email(user)):
            send()
            outbox.drain()
            url = re.search(r"https?://\S+/password/set/\S+", mail.outbox[-1].body).group(0)
            self.assertTrue(url.startswith(settings.AGORA_ISSUER + "/password/set/"), url)
            self.assertNotIn("/t/", url)
        accounts.send_added_notice(user, "Acme")
        outbox.drain()
        self.assertIn(f"Sign in at {settings.AGORA_ISSUER}/.", mail.outbox[-1].body)

    def test_reset_answers_the_same_for_known_and_unknown_addresses_and_only_sends_to_known(self):
        accounts.create_user("known@example.com", "Known", testkit.PASSWORD)
        first = self.client.post("/password/reset/", {"email": "known@example.com"}).content.decode()
        second = self.client.post("/password/reset/", {"email": "unknown@example.com"}).content.decode()
        strip = lambda html: re.sub(r'"X-CSRFToken": "[^"]+"|name="csrfmiddlewaretoken" value="[^"]+"', "", html)  # noqa: E731
        self.assertEqual(strip(first), strip(second))
        self.assertEqual(list(OutboxMessage.objects.values_list("to_email", flat=True)), ["known@example.com"])

    def test_a_deactivated_user_gets_no_reset_and_their_old_links_die(self):
        user = accounts.create_user("gone@example.com", "Gone", testkit.PASSWORD)
        accounts.send_reset_email(user)
        path = self.link()
        accounts.set_active(user, False)
        self.assertEqual(self.client.get(path).status_code, 400)
        OutboxMessage.objects.all().delete()
        self.client.post("/password/reset/", {"email": "gone@example.com"})
        self.assertFalse(OutboxMessage.objects.exists())

    def test_a_tampered_or_garbage_link_is_just_invalid(self):
        for path in ("/password/set/AAAA/not-a-token/", "/password/set/!!!/x/"):
            self.assertEqual(self.client.get(path).status_code, 400)

    def test_reset_requests_are_throttled(self):
        from django.conf import settings

        for _ in range(settings.LOGIN_THROTTLE_MAX_FAILURES + 3):
            self.client.post("/password/reset/", {"email": "spam@example.com"})
        accounts.create_user("spam@example.com", "Spam")
        OutboxMessage.objects.all().delete()
        self.client.post("/password/reset/", {"email": "spam@example.com"})
        self.assertFalse(OutboxMessage.objects.exists())


def _post():
    from django.test import RequestFactory

    return RequestFactory().post("/login/")
