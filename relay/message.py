"""One submitted RFC 5322 message -> one Graph `message` object, plus the checks that make relaying safe.

The relay sends as the deployment's notifications mailbox only, so the submitted From/Sender/Return-Path are never
forwarded (Canopy's Django backend forwards them; that is the one behavioral difference, and it is the brief's rule).
Recipients come from the SMTP envelope, the authority on who receives mail (a Bcc exists only there); the To and Cc headers
only decide which Graph bucket an envelope recipient goes in.
"""
from __future__ import annotations

import base64
import email
import re
from email import policy
from email.message import EmailMessage, MIMEPart
from email.utils import getaddresses
from typing import Any, Dict, Iterable, List, Optional, Sequence

SUBJECT_MAX = 255  # Graph's own subject limit
ADDRESS_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class Rejected(Exception):
    """The submission is refused for a reason the sender can fix; `reason` is safe to log and to send back."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def clean_subject(raw: Optional[str]) -> str:
    """A subject safe to log on one line and to hand to Graph: control characters become spaces, length capped."""
    return CONTROL_RE.sub(" ", raw or "").strip()[:SUBJECT_MAX]


def check_recipients(recipients: Sequence[str], *, max_recipients: int, allowlist: Optional[frozenset[str]]) -> List[str]:
    """Normalize and validate the envelope recipients; raise Rejected on anything a relay should not pass on."""
    if not recipients:
        raise Rejected("no recipients")
    if len(recipients) > max_recipients:
        raise Rejected(f"too many recipients (max {max_recipients})")
    checked: List[str] = []
    for address in recipients:
        if not ADDRESS_RE.fullmatch(address):
            raise Rejected("a recipient is not a plain address")
        if allowlist is not None and address.casefold() not in allowlist:
            raise Rejected("a recipient is not on the relay's allowlist")
        if address.casefold() not in {a.casefold() for a in checked}:
            checked.append(address)
    return checked


def parse(raw: bytes) -> EmailMessage:
    try:
        message = email.message_from_bytes(raw, policy=policy.default)
    except Exception as exc:  # the parser is lenient, but never let a malformed message crash a handler
        raise Rejected("message could not be parsed") from exc
    if not isinstance(message, EmailMessage):
        raise Rejected("message could not be parsed")
    return message


def _entries(addresses: Iterable[str]) -> List[Dict[str, Dict[str, str]]]:
    return [{"emailAddress": {"address": a}} for a in addresses]


def _header_addresses(message: EmailMessage, name: str) -> set[str]:
    return {address.casefold() for _name, address in getaddresses([str(v) for v in message.get_all(name, [])]) if address}


def build_graph_message(message: EmailMessage, recipients: Sequence[str]) -> Dict[str, Any]:
    """Graph's `message` resource for `recipients` (already checked). HTML wins over plain text when both are present
    (Canopy's rule); attachments become fileAttachments."""
    to_header, cc_header = _header_addresses(message, "To"), _header_addresses(message, "Cc")
    to = [a for a in recipients if a.casefold() in to_header]
    cc = [a for a in recipients if a.casefold() in cc_header and a.casefold() not in to_header]
    bcc = [a for a in recipients if a not in to and a not in cc]

    body = message.get_body(preferencelist=("html", "plain"))
    try:
        content = body.get_content() if body is not None else ""
    except (LookupError, ValueError, UnicodeError) as exc:
        raise Rejected("message body could not be decoded") from exc
    graph: Dict[str, Any] = {
        "subject": clean_subject(str(message.get("Subject", ""))),
        "body": {"contentType": "HTML" if body is not None and body.get_content_subtype() == "html" else "Text", "content": content},
    }
    if to:
        graph["toRecipients"] = _entries(to)
    if cc:
        graph["ccRecipients"] = _entries(cc)
    if bcc:
        graph["bccRecipients"] = _entries(bcc)
    reply_to = [a for _name, a in getaddresses([str(v) for v in message.get_all("Reply-To", [])]) if ADDRESS_RE.fullmatch(a or "")]
    if reply_to:
        graph["replyTo"] = _entries(reply_to)

    attachments = []
    for part in message.iter_attachments():
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        item: Dict[str, Any] = {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": part.get_filename() or "attachment",
            "contentType": part.get_content_type() or "application/octet-stream",
            "contentBytes": base64.b64encode(payload).decode("ascii"),
        }
        content_id = part.get("Content-ID")
        if content_id:
            item["contentId"] = str(content_id).strip("<> ")
            item["isInline"] = part.get_content_disposition() == "inline"
        attachments.append(item)
    if attachments:
        graph["attachments"] = attachments
    return graph


def _text_alternative(part: EmailMessage) -> Optional[List[EmailMessage]]:
    """The plain part then the HTML part, or None when `part` is not exactly that alternative."""
    if part.get_content_type() != "multipart/alternative":
        return None
    parts = list(part.iter_parts())
    if [item.get_content_type() for item in parts] != ["text/plain", "text/html"]:
        return None
    return parts


def _inline_image(part: EmailMessage) -> bool:
    """An image a mail client shows via `cid:`, not a file the reader downloads."""
    content_id = str(part.get("Content-ID") or "").strip("<> ")
    return part.get_content_maintype() == "image" and part.get_content_disposition() == "inline" and bool(content_id)


def build_mime_alternative(message: EmailMessage, graph: Dict[str, Any], sender: str) -> Optional[str]:
    """Rebuild a plain/HTML submission using only the checked envelope recipients and approved headers.

    A top-level multipart/alternative of exactly those two text parts is rebuilt as that alternative. A top-level
    multipart/mixed or multipart/related whose first part is that alternative, and whose other parts are inline images
    with Content-IDs, is rebuilt as multipart/related so the plain part and the images are submitted together. Graph's
    JSON message has one body (HTML wins), so it cannot carry both. Every other shape, including ordinary file
    attachments, stays on that JSON path.
    """
    images: List[EmailMessage] = []
    if message.get_content_type() == "multipart/alternative":
        texts = _text_alternative(message)
    elif message.get_content_type() in {"multipart/mixed", "multipart/related"}:
        parts = list(message.iter_parts())
        texts = _text_alternative(parts[0]) if parts else None
        images = parts[1:] if texts is not None else []
        if texts is None or not images or any(not _inline_image(part) for part in images):
            return None
    else:
        return None
    if texts is None:
        return None

    outbound = EmailMessage(policy=policy.SMTP)
    outbound["From"] = sender
    outbound["Subject"] = graph["subject"]
    for header, key in (("To", "toRecipients"), ("Cc", "ccRecipients"), ("Bcc", "bccRecipients"),
                        ("Reply-To", "replyTo")):
        if key in graph:
            outbound[header] = ", ".join(entry["emailAddress"]["address"] for entry in graph[key])
    try:
        plain, html = texts[0].get_content(), texts[1].get_content()
        if images:
            alternative = MIMEPart(policy=policy.SMTP)
            alternative.set_content(plain, cte="quoted-printable")
            alternative.add_alternative(html, subtype="html", cte="quoted-printable")
            outbound.make_related()
            outbound.attach(alternative)
            for part in images:
                payload = part.get_content()
                if not isinstance(payload, (bytes, bytearray)):
                    raise Rejected("message body could not be decoded")
                outbound.add_related(
                    bytes(payload), maintype="image", subtype=part.get_content_subtype(), cte="base64",
                    disposition="inline", filename=part.get_filename(), cid=str(part["Content-ID"]),
                )
            if "MIME-Version" not in outbound:
                outbound["MIME-Version"] = "1.0"
        else:
            outbound.set_content(plain, cte="quoted-printable")
            outbound.add_alternative(html, subtype="html", cte="quoted-printable")
    except (LookupError, ValueError, UnicodeError) as exc:
        raise Rejected("message body could not be decoded") from exc
    return base64.b64encode(outbound.as_bytes()).decode("ascii")
