"""Agora's own sending, end to end against the relay (stemcell-agora #62): the outbox drain submits with Django's SMTP backend and
the EMAIL_* names, exactly as the Blueprint configures the cron service, and the relay (running on loopback, Graph mocked) takes it.
No Graph code or secret is involved on Agora's side; the test double sits where Graph would be."""
import base64
from email import policy
from email.parser import BytesParser
from io import BytesIO
from unittest import mock

import segno
from django.core.mail.utils import DNS_NAME
from django.template.loader import render_to_string
from django.test import TestCase, override_settings

from apps.outbox import services
from apps.outbox.models import OutboxMessage
from relay.mailbox import MailboxClient
from relay.tests.support import CREDENTIALS, GRAPH, FakeGraph, RecordingMailbox, start_relay


class AgoraOutboxToRelayTests(TestCase):
    def setUp(self):
        self.mailbox = RecordingMailbox()
        controller, self.config = start_relay(self.mailbox)
        self.addCleanup(controller.stop)
        patcher = mock.patch.object(DNS_NAME, "_fqdn", "agora.test", create=True)  # no reverse-DNS wait in the SMTP HELO
        patcher.start()
        self.addCleanup(patcher.stop)

    def settings(self, password=CREDENTIALS["agora"], user="agora"):
        return override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            EMAIL_HOST=self.config.host,
            EMAIL_PORT=self.config.port,
            EMAIL_HOST_USER=user,
            EMAIL_HOST_PASSWORD=password,
            EMAIL_USE_TLS=False,  # the Blueprint's value for the private-network listener
            EMAIL_TIMEOUT=10,
            DEFAULT_FROM_EMAIL="agora@acme.jstem.io",
        )

    def test_the_outbox_drain_delivers_through_the_relay_with_agoras_own_credential(self):
        services.enqueue("a@example.com", "Invite", "the invite link", kind="invite")
        with self.settings():
            self.assertEqual(services.drain(), {"sent": 1, "failed": 0})
        (sent,) = self.mailbox.sent
        self.assertEqual((sent["subject"], sent["toRecipients"]), ("Invite", [{"emailAddress": {"address": "a@example.com"}}]))
        self.assertEqual(OutboxMessage.objects.get().body, "")  # sent, so the token in it is spent

    def test_a_wrong_credential_leaves_the_message_in_the_outbox_to_retry(self):
        services.enqueue("a@example.com", "Invite", "the invite link", kind="invite")
        with self.settings(password="wrong-credential-0123456789abcdef"):
            self.assertEqual(services.drain(), {"sent": 0, "failed": 1})
        message = OutboxMessage.objects.get()
        self.assertEqual((message.attempts, message.sent_at), (1, None))
        self.assertEqual(self.mailbox.sent, [])


class WelcomeQrRelayTests(TestCase):
    """The intake welcome message, through the outbox and the relay, as Graph receives it (#521, #523)."""

    def test_the_welcome_payload_keeps_the_plain_part_the_html_and_the_recipients_qr(self):
        url = "http://localhost:8000/client-intake/r/example-token-for-ada/"
        context = {
            "name": "Ada",
            "resume_url": url,
            "contact_url": "https://junglestem.com/contact/",
            "logo_url": "http://localhost/logo.png",
        }
        plain = render_to_string("intake/email/resume.txt", context).strip()
        html = render_to_string("intake/email/resume.html", context)
        services.enqueue(
            "ada@example.com", "Welcome to your jungleSTEM client intake", plain,
            kind="intake", qr_url=url, html_body=html,
        )
        graph = FakeGraph()
        controller, config = start_relay(MailboxClient(GRAPH, http=graph))
        self.addCleanup(controller.stop)
        patcher = mock.patch.object(DNS_NAME, "_fqdn", "agora.test", create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            EMAIL_HOST=config.host,
            EMAIL_PORT=config.port,
            EMAIL_HOST_USER="agora",
            EMAIL_HOST_PASSWORD=CREDENTIALS["agora"],
            EMAIL_USE_TLS=False,
            EMAIL_TIMEOUT=10,
            DEFAULT_FROM_EMAIL="agora@acme.jstem.io",
        ):
            self.assertEqual(services.drain(), {"sent": 1, "failed": 0})

        (request,) = graph.sendmail_requests
        self.assertEqual(request["headers"]["Content-Type"], "text/plain")
        self.assertIsNone(request["json"])
        delivered = BytesParser(policy=policy.default).parsebytes(base64.b64decode(request["data"]))
        self.assertEqual(delivered["From"], GRAPH.user_id)
        self.assertEqual(delivered["To"], "ada@example.com")
        self.assertEqual(delivered.get_content_type(), "multipart/related")
        self.assertEqual(delivered.get_body(("plain",)).get_content().replace("\r\n", "\n").strip(), plain)
        self.assertNotIn("cid:", delivered.get_body(("plain",)).get_content())
        html_part = delivered.get_body(("html",)).get_content()
        self.assertIn(url, html_part)
        self.assertIn('src="cid:resume-qr@agora"', html_part)
        [qr] = [part for part in delivered.walk() if part.get_content_type() == "image/png"]
        self.assertEqual(str(qr["Content-ID"]), "<resume-qr@agora>")
        self.assertEqual(qr.get_content_disposition(), "inline")
        expected = BytesIO()
        segno.make_qr(url).save(expected, kind="png", scale=6)
        self.assertEqual(qr.get_content(), expected.getvalue())
        self.assertEqual(OutboxMessage.objects.get().qr_url, "")
