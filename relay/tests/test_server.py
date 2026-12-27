import json
import logging
import base64
import smtplib
from email import policy
from email.parser import BytesParser
from io import BytesIO
import unittest
from email.message import EmailMessage

import segno

from relay.mailbox import MailboxClient, MailboxError
from relay.server import configure_logging

from .support import CREDENTIALS, GRAPH, TOKEN, FakeGraph, RecordingMailbox, start_relay

PRIVATE_BODY = "the-private-body-text-never-logged"


def message(subject="Weekly report", to="a@example.com", body=PRIVATE_BODY, cc=None):
    m = EmailMessage()
    m["From"] = "agora@acme.jstem.io"
    m["To"] = to
    if cc:
        m["Cc"] = cc
    m["Subject"] = subject
    m.set_content(body)
    return m


class RelayTestCase(unittest.TestCase):
    mailbox_factory = RecordingMailbox

    def setUp(self):
        self.mailbox = self.mailbox_factory()
        self.controller, self.config = start_relay(self.mailbox)
        self.addCleanup(self.controller.stop)

    def connect(self):
        client = smtplib.SMTP(self.config.host, self.config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(lambda: client.close())
        return client

    def submissions(self, logs):
        return [json.loads(line.split(":", 2)[2]) for line in logs.output]


class SubmissionAuthTests(RelayTestCase):
    def test_each_identity_is_accepted_with_its_own_credential(self):
        for identity, secret in CREDENTIALS.items():
            client = self.connect()
            client.login(identity, secret)
            client.send_message(message(subject=f"from {identity}"))
        self.assertEqual([m["subject"] for m in self.mailbox.sent], ["from agora", "from canopy", "from grafana"])

    def test_a_wrong_credential_is_rejected_and_nothing_is_sent(self):
        client = self.connect()
        with self.assertRaises(smtplib.SMTPAuthenticationError) as ctx:
            client.login("agora", "wrong-credential-0123456789abcdef")
        self.assertEqual(ctx.exception.smtp_code, 535)
        self.assertEqual(self.mailbox.sent, [])

    def test_one_identitys_credential_does_not_open_another(self):
        client = self.connect()
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            client.login("canopy", CREDENTIALS["agora"])  # a leaked credential impersonates only its own service

    def test_an_unknown_identity_is_rejected(self):
        client = self.connect()
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            client.login("moab", CREDENTIALS["agora"])
        self.assertEqual(self.mailbox.sent, [])

    def test_submission_without_authentication_is_refused(self):
        client = self.connect()
        client.ehlo()
        with self.assertRaises(smtplib.SMTPSenderRefused) as ctx:
            client.send_message(message())
        self.assertEqual(ctx.exception.smtp_code, 530)
        self.assertEqual(self.mailbox.sent, [])

    def test_failed_authentication_is_logged_without_the_password(self):
        client = self.connect()
        with self.assertLogs("relay.submissions", logging.INFO) as logs:
            with self.assertRaises(smtplib.SMTPAuthenticationError):
                client.login("agora", "wrong-credential-0123456789abcdef")
            with self.assertRaises(smtplib.SMTPException):
                self.connect().login("nobody", "x" * 30)
        entries = self.submissions(logs)
        # smtplib tries each advertised mechanism (PLAIN, then LOGIN), so one attempt may log more than once
        self.assertEqual({e["outcome"] for e in entries}, {"auth-failed"})
        self.assertEqual({e["identity"] for e in entries}, {"-"})
        self.assertEqual({e["detail"] for e in entries}, {"wrong credential", "unknown identity 'nobody'"})
        self.assertNotIn("wrong-credential", "".join(logs.output))


class SubmissionLoggingTests(RelayTestCase):
    def test_a_sent_message_writes_one_entry_with_identity_recipients_subject_outcome(self):
        client = self.connect()
        client.login("canopy", CREDENTIALS["canopy"])
        with self.assertLogs("relay.submissions", logging.INFO) as logs:
            client.send_message(message(subject="Alert fired", to="a@example.com", cc="b@example.com"))
        (entry,) = self.submissions(logs)
        self.assertEqual(entry, {"event": "submission", "identity": "canopy", "recipients": ["a@example.com", "b@example.com"], "subject": "Alert fired", "outcome": "sent", "detail": ""})

    def test_the_log_never_holds_a_body_a_credential_or_a_token(self):
        client = self.connect()
        client.login("agora", CREDENTIALS["agora"])
        with self.assertLogs(level=logging.DEBUG) as logs:  # the root logger at DEBUG: everything any logger emits
            configure_logging()  # what production does: pins mail.log (which echoes AUTH lines) to WARNING
            logging.getLogger("relay.submissions").info("anchor")
            client.send_message(message())
            self.connect().login("agora", CREDENTIALS["agora"])
        text = "\n".join(logs.output)
        for secret in (PRIVATE_BODY, CREDENTIALS["agora"], GRAPH.client_secret, TOKEN):
            self.assertNotIn(secret, text)
        self.assertIn('"outcome": "sent"', text)

    def test_a_hostile_subject_cannot_forge_a_second_entry(self):
        client = self.connect()
        client.login("agora", CREDENTIALS["agora"])
        with self.assertLogs("relay.submissions", logging.INFO) as logs:
            client.send_message(message(subject="x\\n"))
        (line,) = logs.output
        self.assertEqual(len(line.splitlines()), 1)

    def test_a_refused_submission_is_logged_with_its_reason(self):
        client = self.connect()
        client.login("agora", CREDENTIALS["agora"])
        with self.assertLogs("relay.submissions", logging.INFO) as logs:
            client.ehlo()
            client.mail("agora@acme.jstem.io")
            client.rcpt("not-an-address")
            code, _ = client.data("Subject: Bad\r\n\r\nbody\r\n")
        self.assertEqual(code, 554)
        (entry,) = self.submissions(logs)
        self.assertEqual((entry["identity"], entry["subject"], entry["outcome"]), ("agora", "Bad", "rejected"))
        self.assertEqual(self.mailbox.sent, [])


class FailureTests(unittest.TestCase):
    def run_with(self, error):
        mailbox = RecordingMailbox(error=error)
        controller, config = start_relay(mailbox)
        self.addCleanup(controller.stop)
        client = smtplib.SMTP(config.host, config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(client.close)
        client.login("agora", CREDENTIALS["agora"])
        with self.assertLogs("relay.submissions", logging.INFO) as logs:
            with self.assertRaises(smtplib.SMTPDataError) as ctx:
                client.send_message(message())
        return ctx.exception, json.loads(logs.output[0].split(":", 2)[2])

    def test_a_transient_graph_failure_is_a_4xx_so_the_outbox_retries(self):
        error, entry = self.run_with(MailboxError("Graph sendMail failed (503): busy", 503))
        self.assertEqual(error.smtp_code, 451)
        self.assertEqual((entry["outcome"], entry["identity"]), ("failed", "agora"))

    def test_a_permanent_graph_failure_is_a_5xx(self):
        error, entry = self.run_with(MailboxError("Graph sendMail failed (400): bad", 400))
        self.assertEqual(error.smtp_code, 554)
        self.assertEqual(entry["outcome"], "failed")

    def test_an_unexpected_error_does_not_take_the_listener_down(self):
        error, _ = self.run_with(RuntimeError("boom"))
        self.assertEqual(error.smtp_code, 451)


class PolicyTests(unittest.TestCase):
    def test_allowlist_and_recipient_cap_and_size_limit(self):
        mailbox = RecordingMailbox()
        controller, config = start_relay(mailbox, allowlist=frozenset({"ok@example.com"}), max_recipients=2, max_message_bytes=2000)
        self.addCleanup(controller.stop)
        client = smtplib.SMTP(config.host, config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(client.close)
        client.login("agora", CREDENTIALS["agora"])
        client.send_message(message(to="ok@example.com"))
        with self.assertRaises(smtplib.SMTPDataError):
            client.send_message(message(to="other@example.com"))
        with self.assertRaises(smtplib.SMTPException):
            client.send_message(message(to="ok@example.com", body="x" * 5000))
        self.assertEqual(len(mailbox.sent), 1)


class SmtpToGraphTests(unittest.TestCase):
    """The whole path: SMTP in with a service credential, the real Graph engine, a mocked Graph endpoint out."""

    def test_a_submission_reaches_graph_as_the_notifications_mailbox(self):
        graph = FakeGraph()
        controller, config = start_relay(MailboxClient(GRAPH, http=graph))
        self.addCleanup(controller.stop)
        client = smtplib.SMTP(config.host, config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(client.close)
        client.login("grafana", CREDENTIALS["grafana"])
        client.send_message(message(subject="Disk full", to="ops@example.com"))
        (token,) = graph.token_requests
        self.assertEqual(token["data"]["grant_type"], "client_credentials")
        (request,) = graph.sendmail_requests
        self.assertEqual(request["url"], "https://graph.microsoft.com/v1.0/users/notifications%40acme.jstem.io/sendMail")
        self.assertEqual(request["headers"]["Authorization"], f"Bearer {TOKEN}")
        sent = request["json"]["message"]
        self.assertEqual(sent["subject"], "Disk full")
        self.assertEqual(sent["toRecipients"], [{"emailAddress": {"address": "ops@example.com"}}])
        self.assertEqual(sent["body"]["content"].strip(), PRIVATE_BODY)
        self.assertNotIn("from", sent)


    def test_alternatives_reach_graph_with_envelope_recipients(self):
        graph = FakeGraph()
        controller, config = start_relay(MailboxClient(GRAPH, http=graph))
        self.addCleanup(controller.stop)
        client = smtplib.SMTP(config.host, config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(client.close)
        client.login("agora", CREDENTIALS["agora"])
        submitted = message(to="ignored@example.com", body="Plain fallback")
        submitted.add_alternative("<p>HTML welcome</p>", subtype="html")
        client.send_message(submitted, to_addrs=["client@example.com"])

        (request,) = graph.sendmail_requests
        self.assertEqual(request["headers"]["Content-Type"], "text/plain")
        delivered = BytesParser(policy=policy.default).parsebytes(base64.b64decode(request["data"]))
        self.assertEqual(delivered["From"], GRAPH.user_id)
        self.assertEqual(delivered["Bcc"], "client@example.com")
        self.assertIsNone(delivered["To"])
        self.assertEqual(delivered.get_content_type(), "multipart/alternative")
        self.assertEqual(delivered.get_body(("plain",)).get_content().strip(), "Plain fallback")
        self.assertEqual(delivered.get_body(("html",)).get_content().strip(), "<p>HTML welcome</p>")

    def test_an_inline_qr_reaches_graph_with_both_text_parts(self):
        url = "http://localhost:8000/client-intake/r/example-token-for-ada/"
        png = BytesIO()
        segno.make_qr(url).save(png, kind="png", scale=6)
        plain = f"Open your client intake:\n{url}"
        html = f'<p><a href="{url}">{url}</a></p><img src="cid:resume-qr@agora" alt="QR code to open your client intake">'
        submitted = message(subject="Welcome", to="ignored@example.com", body=plain)
        submitted.add_alternative(html, subtype="html")
        submitted.make_mixed()
        image = EmailMessage()
        image.set_content(
            png.getvalue(), maintype="image", subtype="png", disposition="inline",
            filename="resume-qr.png", cid="<resume-qr@agora>",
        )
        submitted.attach(image)

        graph = FakeGraph()
        controller, config = start_relay(MailboxClient(GRAPH, http=graph))
        self.addCleanup(controller.stop)
        client = smtplib.SMTP(config.host, config.port, timeout=10, local_hostname="client.test")
        self.addCleanup(client.close)
        client.login("agora", CREDENTIALS["agora"])
        client.send_message(submitted, to_addrs=["ada@example.com"])

        (request,) = graph.sendmail_requests
        self.assertEqual(request["headers"]["Content-Type"], "text/plain")
        self.assertIsNone(request["json"])
        delivered = BytesParser(policy=policy.default).parsebytes(base64.b64decode(request["data"]))
        self.assertEqual(delivered["From"], GRAPH.user_id)
        self.assertEqual(delivered["Bcc"], "ada@example.com")
        self.assertEqual(delivered.get_content_type(), "multipart/related")
        self.assertEqual(delivered.get_body(("plain",)).get_content().replace("\r\n", "\n").strip(), plain)
        self.assertIn(f'href="{url}"', delivered.get_body(("html",)).get_content())
        self.assertIn('src="cid:resume-qr@agora"', delivered.get_body(("html",)).get_content())
        [qr] = [part for part in delivered.walk() if part.get_content_type() == "image/png"]
        self.assertEqual(str(qr["Content-ID"]), "<resume-qr@agora>")
        self.assertEqual(qr.get_content_disposition(), "inline")
        self.assertEqual(qr.get_content(), png.getvalue())
