import base64
import unittest
from email.message import EmailMessage

from relay.message import Rejected, build_graph_message, check_recipients, clean_subject, parse


def raw(subject="Hi", to="a@example.com", cc=None, html=None, attach=None, extra=None):
    m = EmailMessage()
    m["From"] = "someone@elsewhere.example"
    m["To"] = to
    if cc:
        m["Cc"] = cc
    m["Subject"] = subject
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content("plain body")
    if html:
        m.add_alternative(html, subtype="html")
    if attach:
        m.add_attachment(attach, maintype="application", subtype="pdf", filename="r.pdf")
    return m.as_bytes()


class BuildTests(unittest.TestCase):
    def test_recipients_come_from_the_envelope_and_split_into_to_cc_bcc(self):
        message = build_graph_message(parse(raw(to="a@example.com", cc="b@example.com")), ["a@example.com", "b@example.com", "hidden@example.com"])
        self.assertEqual(message["toRecipients"], [{"emailAddress": {"address": "a@example.com"}}])
        self.assertEqual(message["ccRecipients"], [{"emailAddress": {"address": "b@example.com"}}])
        self.assertEqual(message["bccRecipients"], [{"emailAddress": {"address": "hidden@example.com"}}])

    def test_the_submitted_from_is_never_forwarded(self):
        message = build_graph_message(parse(raw(extra={"Sender": "x@y.example", "Return-Path": "<z@y.example>"})), ["a@example.com"])
        for key in ("from", "sender", "internetMessageHeaders"):
            self.assertNotIn(key, message)

    def test_html_wins_over_plain_and_plain_is_text(self):
        html = build_graph_message(parse(raw(html="<p>hi</p>")), ["a@example.com"])
        self.assertEqual(html["body"]["contentType"], "HTML")
        self.assertIn("<p>hi</p>", html["body"]["content"])
        plain = build_graph_message(parse(raw()), ["a@example.com"])
        self.assertEqual((plain["body"]["contentType"], plain["body"]["content"].strip()), ("Text", "plain body"))

    def test_attachments_become_file_attachments(self):
        message = build_graph_message(parse(raw(attach=b"%PDF-1.4 data")), ["a@example.com"])
        (attachment,) = message["attachments"]
        self.assertEqual(attachment["@odata.type"], "#microsoft.graph.fileAttachment")
        self.assertEqual((attachment["name"], attachment["contentType"]), ("r.pdf", "application/pdf"))
        self.assertEqual(base64.b64decode(attachment["contentBytes"]), b"%PDF-1.4 data")

    def test_subject_is_decoded_cleaned_and_capped(self):
        self.assertEqual(build_graph_message(parse(raw(subject="=?utf-8?q?Caf=C3=A9?=")), ["a@example.com"])["subject"], "Café")
        self.assertEqual(clean_subject("a\r\nBcc: x@y.example"), "a  Bcc: x@y.example")
        self.assertEqual(len(clean_subject("x" * 1000)), 255)


class RecipientTests(unittest.TestCase):
    def test_valid_recipients_pass_and_duplicates_collapse(self):
        self.assertEqual(check_recipients(["a@example.com", "A@example.com"], max_recipients=5, allowlist=None), ["a@example.com"])

    def test_refusals(self):
        for bad in (["not-an-address"], ["a@b"], ["a b@example.com"], ["<a@example.com>"], ["a@example.com\r\nBcc: x@y.example"], []):
            with self.assertRaises(Rejected, msg=bad):
                check_recipients(bad, max_recipients=5, allowlist=None)
        with self.assertRaisesRegex(Rejected, "too many"):
            check_recipients([f"u{i}@example.com" for i in range(6)], max_recipients=5, allowlist=None)

    def test_allowlist_is_enforced_case_insensitively(self):
        allow = frozenset({"ok@example.com"})
        self.assertEqual(check_recipients(["OK@example.com"], max_recipients=5, allowlist=allow), ["OK@example.com"])
        with self.assertRaisesRegex(Rejected, "allowlist"):
            check_recipients(["ok@example.com", "other@example.com"], max_recipients=5, allowlist=allow)
