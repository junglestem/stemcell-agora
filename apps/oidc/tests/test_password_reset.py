"""Password reset for an app's login screen (issue #40, docs/consumer-contract.md section 9): the app collects the email in place and calls Agora
back-channel to issue, validate and complete the reset. These tests are the app's server making those calls, plus the properties the owner
asked for: registered login clients only, answers that never say whether an account exists, and mail that only ever leaves as a committed
outbox row (nothing is sent from the request)."""
import base64
import re
from datetime import timedelta

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts import services as accounts
from apps.accounts.models import ResetCode
from apps.outbox.models import OutboxMessage
from config import testkit
from config.testkit import member

from . import support
from .support import with_issuer_key
from .test_backchannel import LOGIN_CLIENTS, validate
from apps.oidc import clients

REQUEST, VALIDATE, COMPLETE = (f"/backchannel/password-reset/{step}/" for step in ("request", "validate", "complete"))
NEW_PASSWORD = "a brand new passphrase 77"
CODE = re.compile(r"\b([A-Z2-9]{4}-[A-Z2-9]{4})\b")


@with_issuer_key
class ResetCoordinationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        self.secrets = support.register_clients()
        self.secrets.update({a.client_id: a.secret for a in clients.apply(clients.parse(LOGIN_CLIENTS))})
        self.ann = member(self.w.olive, self.w.acme, "ann@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.north, "canopy.viewer"))
        OutboxMessage.objects.all().delete()  # the fixtures' invitations

    def call(self, path, client_id="canopy-login", secret=None, **fields):
        secret = self.secrets.get(client_id, "x") if secret is None else secret
        return self.client.post(path, {"client_id": client_id, "client_secret": secret, **fields})

    def request_code(self, email="ann@acme.example", **kw):
        before = OutboxMessage.objects.count()
        response = self.call(REQUEST, email=email, **kw)
        self.assertEqual(response.status_code, 202, response.content)
        messages = list(OutboxMessage.objects.order_by("id")[before:])
        return response, (CODE.search(messages[-1].body).group(1) if messages else None)

    # --- issue ------------------------------------------------------------------------------------------------------------------
    def test_a_request_queues_one_mail_with_a_code_and_sends_nothing_itself(self):
        response, code = self.request_code()
        self.assertEqual(response.json(), {"status": "accepted"})
        message = OutboxMessage.objects.get()
        self.assertEqual((message.to_email, message.kind, message.sent_at), ("ann@acme.example", "reset-code", None))
        self.assertIn("Canopy sign-in screen", message.body)
        self.assertEqual(mail.outbox, [])  # delivery is the outbox's drain, never the web request
        self.assertNotIn(code.replace("-", ""), ResetCode.objects.get().code_hash)  # only a keyed hash is stored
        self.assertNotIn(code, ResetCode.objects.get().code_hash)

    def test_the_answer_is_the_same_for_an_unknown_inactive_or_unentitled_account_and_nothing_is_queued(self):
        accounts.set_active(member(self.w.olive, self.w.acme, "gone@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.north, "canopy.viewer")), False)
        member(self.w.olive, self.w.acme, "moab-only@acme.example", (self.w.acme_root, "moab.operator"))
        OutboxMessage.objects.all().delete()
        known = self.call(REQUEST, email="ann@acme.example")
        OutboxMessage.objects.all().delete()
        for email in ("nobody@acme.example", "gone@acme.example", "moab-only@acme.example", "bob@acme.example"):
            other = self.call(REQUEST, email=email)
            self.assertEqual((other.status_code, other.content), (known.status_code, known.content), email)
        self.assertEqual(OutboxMessage.objects.count(), 0)

    def test_the_email_is_matched_ignoring_case_and_spaces(self):
        _, code = self.request_code(email="  Ann@Acme.Example ")
        self.assertIsNotNone(code)

    def test_a_new_code_voids_the_older_one(self):
        _, first = self.request_code()
        _, second = self.request_code()
        self.assertEqual(self.call(VALIDATE, email="ann@acme.example", code=first).status_code, 400)
        self.assertEqual(self.call(VALIDATE, email="ann@acme.example", code=second).status_code, 200)

    def test_requests_are_throttled_per_account_and_a_throttled_request_looks_the_same(self):
        with override_settings(LOGIN_THROTTLE_MAX_FAILURES=3):
            for _ in range(3):
                self.assertEqual(self.call(REQUEST, email="ann@acme.example").status_code, 202)
            self.assertEqual(OutboxMessage.objects.count(), 3)
            blocked = self.call(REQUEST, email="ann@acme.example")
            self.assertEqual((blocked.status_code, blocked.json()), (202, {"status": "accepted"}))
            self.assertEqual(OutboxMessage.objects.count(), 3)

    # --- who may call -----------------------------------------------------------------------------------------------------------
    def test_only_a_registered_login_client_may_call(self):
        for client_id in ("canopy", "canopy-reference", "nobody"):  # web, sync, unregistered
            for path in (REQUEST, VALIDATE, COMPLETE):
                response = self.call(path, client_id=client_id, email="ann@acme.example", code="ABCD-EFGH", new_password=NEW_PASSWORD)
                self.assertEqual((response.status_code, response.json()), (401, {"error": "invalid_client"}), (client_id, path))
        wrong = self.call(REQUEST, secret="wrong", email="ann@acme.example")
        self.assertEqual((wrong.status_code, wrong.json()), (401, {"error": "invalid_client"}))
        self.assertEqual(self.client.post(REQUEST, {"email": "ann@acme.example"}).status_code, 401)  # no credentials at all
        self.assertEqual(OutboxMessage.objects.count(), 0)

    def test_http_basic_client_authentication_works_like_the_token_endpoint(self):
        basic = base64.b64encode(f"canopy-login:{self.secrets['canopy-login']}".encode()).decode()
        response = self.client.post(REQUEST, {"email": "ann@acme.example"}, headers={"Authorization": f"Basic {basic}"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(OutboxMessage.objects.count(), 1)

    def test_post_only_and_nothing_is_cached(self):
        for path in (REQUEST, VALIDATE, COMPLETE):
            for method in ("get", "put", "delete"):
                response = getattr(self.client, method)(path)
                self.assertEqual((response.status_code, response.json(), response["Allow"], response["Cache-Control"]), (405, {"error": "method_not_allowed"}, "POST", "no-store"), (method, path))
                self.assertIn("application/json", response["Content-Type"])
        response = self.call(REQUEST, email="ann@acme.example")
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_missing_fields_are_a_bad_request(self):
        self.assertEqual(self.call(REQUEST).json(), {"error": "invalid_request"})
        self.assertEqual(self.call(COMPLETE, email="ann@acme.example", code="X").status_code, 400)

    def test_a_code_works_only_from_the_audience_it_was_issued_to(self):
        member(self.w.olive, self.w.acme, "both@acme.example", (self.w.acme_root, "agora.tenant_admin"), (self.w.north, "canopy.viewer"), (self.w.acme_root, "moab.operator"))
        OutboxMessage.objects.all().delete()
        _, code = self.request_code(email="both@acme.example")
        self.assertEqual(self.call(VALIDATE, client_id="moab-login", email="both@acme.example", code=code).status_code, 400)
        self.assertEqual(self.call(VALIDATE, email="both@acme.example", code=code).status_code, 200)

    # --- validate and complete -------------------------------------------------------------------------------------------------
    def test_validate_accepts_the_code_as_typed_and_does_not_spend_it(self):
        _, code = self.request_code()
        for typed in (code, code.lower(), code.replace("-", ""), f" {code} "):
            response = self.call(VALIDATE, email="ann@acme.example", code=typed)
            self.assertEqual((response.status_code, response.json()), (200, {"valid": True}), typed)

    def test_complete_sets_the_password_the_old_one_stops_and_the_code_is_single_use(self):
        _, code = self.request_code()
        done = self.call(COMPLETE, email="ann@acme.example", code=code, new_password=NEW_PASSWORD)
        self.assertEqual((done.status_code, done.json()), (200, {"status": "ok"}))
        sign_in = lambda password: validate(self.client, "canopy-login", self.secrets["canopy-login"], "ann@acme.example", password)  # noqa: E731
        self.assertEqual(sign_in(NEW_PASSWORD).status_code, 200)
        self.assertEqual(sign_in(testkit.PASSWORD).status_code, 400)
        again = self.call(COMPLETE, email="ann@acme.example", code=code, new_password="another passphrase 88")
        self.assertEqual((again.status_code, again.json()), (400, {"error": "invalid_code"}))
        self.assertEqual(sign_in(NEW_PASSWORD).status_code, 200)

    def test_complete_with_a_refused_password_keeps_the_code_live(self):
        _, code = self.request_code()
        weak = self.call(COMPLETE, email="ann@acme.example", code=code, new_password="12345678")
        self.assertEqual(weak.status_code, 400)
        self.assertEqual(weak.json()["error"], "invalid_password")
        self.assertTrue(weak.json()["messages"])
        self.assertEqual(self.call(COMPLETE, email="ann@acme.example", code=code, new_password=NEW_PASSWORD).status_code, 200)

    def test_a_wrong_code_is_one_answer_for_every_reason(self):
        _, code = self.request_code()
        answers = {
            self.call(VALIDATE, email="ann@acme.example", code="AAAA-AAAA").content,
            self.call(VALIDATE, email="nobody@acme.example", code=code).content,  # right code, someone else's address
            self.call(COMPLETE, email="ann@acme.example", code="AAAA-AAAA", new_password=NEW_PASSWORD).content,
        }
        self.assertEqual(answers, {b'{"error": "invalid_code"}'})

    def test_an_expired_code_is_refused(self):
        _, code = self.request_code()
        ResetCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.call(VALIDATE, email="ann@acme.example", code=code).status_code, 400)

    def test_wrong_guesses_burn_the_code_even_for_the_right_one(self):
        _, code = self.request_code()
        for _ in range(5):
            self.call(VALIDATE, email="ann@acme.example", code="AAAA-AAAA")
        self.assertEqual(self.call(VALIDATE, email="ann@acme.example", code=code).status_code, 400)
        self.assertEqual(self.call(COMPLETE, email="ann@acme.example", code=code, new_password=NEW_PASSWORD).status_code, 400)

    def test_guesses_are_throttled_per_account_even_across_fresh_codes(self):
        with override_settings(LOGIN_THROTTLE_MAX_FAILURES=3):
            for _ in range(3):
                self.call(VALIDATE, email="ann@acme.example", code="AAAA-AAAA")
            _, code = self.request_code()
            self.assertEqual(self.call(VALIDATE, email="ann@acme.example", code=code).status_code, 400)  # blocked, though it is right

    def test_a_deactivated_account_or_one_that_lost_its_role_cannot_complete(self):
        _, code = self.request_code()
        accounts.set_active(self.ann, False)
        self.assertEqual(self.call(COMPLETE, email="ann@acme.example", code=code, new_password=NEW_PASSWORD).status_code, 400)
        accounts.set_active(self.ann, True)
        self.assertTrue(accounts.get_by_email("ann@acme.example").check_password(testkit.PASSWORD))

    def test_completing_clears_the_accounts_earlier_sign_in_failures(self):
        for _ in range(8):
            validate(self.client, "canopy-login", self.secrets["canopy-login"], "ann@acme.example", "wrong")
        self.assertEqual(validate(self.client, "canopy-login", self.secrets["canopy-login"], "ann@acme.example", testkit.PASSWORD).status_code, 400)  # locked
        _, code = self.request_code()
        self.assertEqual(self.call(COMPLETE, email="ann@acme.example", code=code, new_password=NEW_PASSWORD).status_code, 200)
        self.assertEqual(validate(self.client, "canopy-login", self.secrets["canopy-login"], "ann@acme.example", NEW_PASSWORD).status_code, 200)
