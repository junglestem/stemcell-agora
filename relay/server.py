"""The SMTP submission listener and the submission log.

Every submission is authenticated as exactly one identity (agora, canopy, grafana, ...), validated, handed to the Graph
engine, and logged once: who (identity), to whom, which subject, what happened. Credentials, tokens and message bodies are
never logged. Graph calls are blocking, so they run in a worker thread and never stall the SMTP event loop.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import signal
import ssl
import threading
import warnings
from typing import Callable, Mapping, Optional

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

from .config import ConfigError, RelayConfig
from .mailbox import MailboxClient, MailboxError
from .message import Rejected, build_graph_message, build_mime_alternative, check_recipients, clean_subject, parse

# aiosmtpd's own AUTH path sets Session.login_data, which it deprecates; nothing here reads it.
warnings.filterwarnings("ignore", message="Session.login_data is deprecated", category=DeprecationWarning)
SUBMISSIONS = logging.getLogger("relay.submissions")
LOGGER = logging.getLogger("relay")
_UNKNOWN = b"\x00" * 32  # compared against when the identity is unknown, so a miss costs what a hit costs


def log_submission(identity: str, recipients: list[str], subject: str, outcome: str, detail: str = "") -> None:
    """One JSON object per line (so a hostile subject cannot forge a second entry). Never a credential, token or body."""
    SUBMISSIONS.info(
        json.dumps(
            {"event": "submission", "identity": identity, "recipients": recipients, "subject": subject, "outcome": outcome, "detail": detail[:200]},
            ensure_ascii=True,
        )
    )


def _safe_name(raw: bytes) -> str:
    return re.sub(r"[^a-z0-9_.@-]", "?", raw.decode("utf-8", "replace").lower())[:64]


def make_authenticator(credentials: Mapping[str, str]) -> Callable:
    """Strict per-identity AUTH: the user name picks one identity and only that identity's own credential opens it."""
    encoded = {identity: secret.encode() for identity, secret in credentials.items()}

    def authenticator(server, session, envelope, mechanism, auth_data):
        if mechanism not in {"LOGIN", "PLAIN"} or not isinstance(auth_data, LoginPassword):
            return AuthResult(success=False, handled=False)
        identity = auth_data.login.decode("utf-8", "replace")
        expected = encoded.get(identity)
        given = bytes(auth_data.password)
        matched = hmac.compare_digest(given, expected if expected is not None else _UNKNOWN)
        if expected is not None and matched:
            return AuthResult(success=True, handled=False, auth_data=identity)
        reason = f"unknown identity {_safe_name(auth_data.login)!r}" if expected is None else "wrong credential"
        log_submission("-", [], "", "auth-failed", reason)  # who they claimed to be goes in the detail; never the password
        return AuthResult(success=False, handled=False)

    return authenticator


class RelayHandler:
    def __init__(self, config: RelayConfig, mailbox: MailboxClient) -> None:
        self.config = config
        self.mailbox = mailbox

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if len(envelope.rcpt_tos) >= self.config.max_recipients:
            return "452 4.5.3 Too many recipients"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        identity: str = session.auth_data  # set by the authenticator; auth_required guarantees it
        recipients = list(envelope.rcpt_tos)
        subject = ""
        try:
            message = parse(envelope.content)
            subject = clean_subject(str(message.get("Subject", "")))
            checked = check_recipients(recipients, max_recipients=self.config.max_recipients, allowlist=self.config.allowlist)
            graph_message = build_graph_message(message, checked)
            mime = build_mime_alternative(message, graph_message, self.config.graph.user_id)
        except Rejected as exc:
            log_submission(identity, recipients, subject, "rejected", exc.reason)
            return f"554 5.6.0 Message refused: {exc.reason}"
        try:
            await asyncio.to_thread(self.mailbox.send_message, graph_message, mime=mime)
        except MailboxError as exc:
            log_submission(identity, checked, subject, "failed", str(exc))
            if exc.transient:
                return "451 4.4.1 Delivery failed, try again later"
            return "554 5.3.0 Delivery refused by the mail service"
        except Exception as exc:  # never let one bad message take the listener down
            log_submission(identity, checked, subject, "failed", f"{type(exc).__name__}")
            return "451 4.3.0 Internal error, try again later"
        log_submission(identity, checked, subject, "sent")
        return "250 2.0.0 Message accepted"


class _Controller(Controller):
    def factory(self):
        with warnings.catch_warnings():
            # aiosmtpd warns when AUTH is required without TLS. That is the deliberate private-network posture when no certificate
            # is configured (docs/mail-relay.md); aiosmtpd also logs it once at startup, which is the reminder that matters.
            warnings.simplefilter("ignore", UserWarning)
            return super().factory()


def build_controller(config: RelayConfig, mailbox: MailboxClient) -> Controller:
    tls_context: Optional[ssl.SSLContext] = None
    if config.tls_cert_file:
        tls_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls_context.load_cert_chain(config.tls_cert_file, config.tls_key_file)
    return _Controller(
        RelayHandler(config, mailbox),
        hostname=config.host,
        port=config.port,
        server_hostname="agora-relay",
        auth_required=True,
        auth_require_tls=tls_context is not None,  # plaintext AUTH only where there is no TLS to require: the private network
        authenticator=make_authenticator(config.credentials),
        tls_context=tls_context,
        data_size_limit=config.max_message_bytes,
        decode_data=False,
        enable_SMTPUTF8=True,
    )


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # aiosmtpd logs every client command line at INFO on `mail.log`, which includes `AUTH PLAIN <base64 credential>`. Never at INFO.
    logging.getLogger("mail.log").setLevel(logging.WARNING)
    # MSAL and urllib3 can echo request details at DEBUG; keep them quiet whatever the root level is.
    for name in ("msal", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main() -> None:
    configure_logging()
    try:
        config = RelayConfig.from_env()
    except ConfigError as exc:
        raise SystemExit(f"relay: refusing to start: {exc}")  # names variables, never values
    controller = build_controller(config, MailboxClient(config.graph))
    controller.start()
    LOGGER.info(
        "relay listening on %s:%s identities=%s tls=%s", config.host, config.port, ",".join(sorted(config.credentials)), bool(config.tls_cert_file)
    )
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    controller.stop()
