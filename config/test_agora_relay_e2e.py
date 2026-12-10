"""Agora's own sending, end to end against the relay (stemcell-agora #62): the outbox drain submits with Django's SMTP backend and
the EMAIL_* names, exactly as the Blueprint configures the cron service, and the relay (running on loopback, Graph mocked) takes it.
No Graph code or secret is involved on Agora's side; the test double sits where Graph would be."""
from unittest import mock

from django.core.mail.utils import DNS_NAME
from django.test import TestCase, override_settings

from apps.outbox import services
from apps.outbox.models import OutboxMessage
from relay.tests.support import CREDENTIALS, RecordingMailbox, start_relay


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
