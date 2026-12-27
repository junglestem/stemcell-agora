import ast
import io
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core import mail
from django.db import transaction
from django.test import TestCase, override_settings

from apps.outbox import services
from apps.outbox.models import OutboxMessage


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", DEFAULT_FROM_EMAIL="agora@acme.jstem.io")
class OutboxTests(TestCase):
    def test_a_rolled_back_transaction_sends_nothing(self):
        class Boom(Exception):
            pass

        with self.assertRaises(Boom), transaction.atomic():
            services.enqueue("a@example.com", "Hi", "body")
            raise Boom
        services.drain()
        self.assertEqual(len(mail.outbox), 0)

    def test_drain_sends_from_the_configured_domain_and_scrubs_the_body(self):
        services.enqueue("a@example.com", "Invite", "secret-token-link", kind="invite")
        self.assertEqual(services.drain(), {"sent": 1, "failed": 0})
        self.assertEqual((mail.outbox[0].to, mail.outbox[0].from_email), (["a@example.com"], "agora@acme.jstem.io"))
        message = OutboxMessage.objects.get()
        self.assertIsNotNone(message.sent_at)
        self.assertEqual(message.body, "")  # the token in it is spent
        self.assertEqual(services.drain(), {"sent": 0, "failed": 0})  # never sent twice

    def test_drain_sends_both_alternatives_and_scrubs_both_bodies(self):
        services.enqueue("a@example.com", "Welcome", "private link", html_body="<p>private link</p>")
        self.assertEqual(services.drain(), {"sent": 1, "failed": 0})
        mime = mail.outbox[0].message()
        self.assertEqual(mime.get_content_type(), "multipart/alternative")
        self.assertEqual([part.get_content_type() for part in mime.get_payload()], ["text/plain", "text/html"])
        message = OutboxMessage.objects.get()
        self.assertEqual((message.body, message.html_body), ("", ""))

    def test_a_failing_transport_backs_off_and_is_eventually_abandoned_with_evidence(self):
        services.enqueue("a@example.com", "Hi", "body")
        with mock.patch("apps.outbox.services.EmailMessage.send", side_effect=OSError("smtp down")):
            self.assertEqual(services.drain()["failed"], 1)
            message = OutboxMessage.objects.get()
            self.assertEqual((message.attempts, message.failed_at), (1, None))
            self.assertIn("smtp down", message.last_error)
            self.assertEqual(services.drain(), {"sent": 0, "failed": 0})  # backing off: not due yet
            for _ in range(services.MAX_ATTEMPTS):
                OutboxMessage.objects.update(next_attempt_at=message.created_at)
                services.drain()
        message.refresh_from_db()
        self.assertIsNotNone(message.failed_at)
        self.assertEqual(services.dead_count(), 1)
        self.assertEqual(services.pending_count(), 0)

    def test_the_management_command_drains(self):
        from django.core.management import call_command

        services.enqueue("a@example.com", "Hi", "b")
        call_command("send_outbox", stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 1)


class OnlyTheOutboxSendsMailTests(TestCase):
    def test_no_other_module_imports_django_mail(self):
        offenders = []
        for path in (Path(settings.BASE_DIR) / "apps").rglob("*.py"):
            if "outbox" in path.parts or "tests" in path.parts or path.name.startswith("test"):
                continue
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                names = [node.module] if isinstance(node, ast.ImportFrom) and node.module else [a.name for a in node.names] if isinstance(node, ast.Import) else []
                if any(n == "django.core.mail" or n.startswith("django.core.mail.") or n == "smtplib" for n in names):
                    offenders.append(str(path))
        self.assertEqual(offenders, [], "transactional email goes through apps.outbox only")
