import base64
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from relay.message import Rejected, build_graph_message, build_mime_alternative, check_recipients, clean_subject, parse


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


SENDER = "notifications@acme.jstem.io"
GRAPH = {"subject": "Welcome", "toRecipients": [{"emailAddress": {"address": "a@example.com"}}]}


def _alternative(plain="plain body", html="<p>hi</p>"):
    message = EmailMessage()
    message["From"] = "someone@elsewhere.example"
    message["To"] = "a@example.com"
    message["Subject"] = "Welcome"
    message.set_content(plain)
    message.add_alternative(html, subtype="html")
    return message


def _with_inline_images(message, images, *, related=False):
    """The shape Django emits for an alternative plus inline images: mixed, alternative first, then each image."""
    if related:
        outer = EmailMessage()
        outer["From"] = message["From"]
        outer["To"] = message["To"]
        outer["Subject"] = message["Subject"]
        outer.make_related()
        outer.attach(message)
    else:
        message.make_mixed()
        outer = message
    for payload, content_id, disposition in images:
        image = EmailMessage()
        kwargs = {"maintype": "image", "subtype": "png", "disposition": disposition, "filename": "resume-qr.png"}
        if content_id:
            kwargs["cid"] = content_id
        image.set_content(payload, **kwargs)
        outer.attach(image)
    return outer


class MimeAlternativeTests(unittest.TestCase):
    def decoded(self, payload):
        self.assertIsNotNone(payload)
        return BytesParser(policy=policy.default).parsebytes(base64.b64decode(payload))

    def test_a_plain_and_html_alternative_is_rebuilt_without_the_submitted_from(self):
        delivered = self.decoded(build_mime_alternative(_alternative(), GRAPH, SENDER))
        self.assertEqual(delivered.get_content_type(), "multipart/alternative")
        self.assertEqual(delivered["From"], SENDER)
        self.assertEqual(delivered.get_body(("plain",)).get_content().strip(), "plain body")
        self.assertEqual(delivered.get_body(("html",)).get_content().strip(), "<p>hi</p>")

    def test_inline_images_ride_with_both_text_parts_and_keep_their_content_ids(self):
        url = "http://localhost:8000/client-intake/r/example-token-for-ada/"
        plain = f"Open your client intake:\n{url}"
        html = f'<p><a href="{url}">{url}</a></p><img src="cid:resume-qr@agora"><img src="cid:second@agora">'
        message = _with_inline_images(_alternative(plain, html), [
            (b"png-one", "<resume-qr@agora>", "inline"),
            (b"png-two", "<second@agora>", "inline"),
        ])
        delivered = self.decoded(build_mime_alternative(message, GRAPH, SENDER))
        self.assertEqual(delivered.get_content_type(), "multipart/related")
        self.assertEqual(delivered["From"], SENDER)
        self.assertEqual(delivered.get_body(("plain",)).get_content().replace("\r\n", "\n").strip(), plain)
        self.assertIn('src="cid:resume-qr@agora"', delivered.get_body(("html",)).get_content())
        images = [part for part in delivered.iter_attachments()]
        self.assertEqual([str(part["Content-ID"]) for part in images], ["<resume-qr@agora>", "<second@agora>"])
        self.assertEqual([part.get_content() for part in images], [b"png-one", b"png-two"])
        self.assertTrue(all(part.get_content_disposition() == "inline" for part in images))

    def test_a_related_wrapper_of_the_same_shape_is_rebuilt(self):
        message = _with_inline_images(_alternative(), [(b"png", "<resume-qr@agora>", "inline")], related=True)
        delivered = self.decoded(build_mime_alternative(message, GRAPH, SENDER))
        self.assertEqual(delivered.get_content_type(), "multipart/related")
        self.assertEqual(delivered.get_body(("plain",)).get_content().strip(), "plain body")

    def test_anything_else_stays_on_the_json_path(self):
        pdf = _alternative()
        pdf.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="r.pdf")
        no_cid = _with_inline_images(_alternative(), [(b"png", None, "inline")])
        attached_image = _with_inline_images(_alternative(), [(b"png", "<resume-qr@agora>", "attachment")])
        image_and_file = _with_inline_images(_alternative(), [(b"png", "<resume-qr@agora>", "inline")])
        image_and_file.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="r.pdf")
        for message in (pdf, no_cid, attached_image, image_and_file, parse(raw())):
            self.assertIsNone(build_mime_alternative(message, GRAPH, SENDER))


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
