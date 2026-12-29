"""The relay's whole configuration surface, read from its own environment and nowhere else.

    GRAPH_EMAIL_TENANT_ID, GRAPH_EMAIL_CLIENT_ID, GRAPH_EMAIL_CLIENT_SECRET, GRAPH_EMAIL_USER_ID   required (the Entra app and
        the notifications mailbox); declared on the relay service only
    GRAPH_EMAIL_SAVE_TO_SENT          optional, default off (Canopy's name for the same switch)
    RELAY_CREDENTIAL_<IDENTITY>       one per submitting service (agora, canopy, later moab); the identity is the SMTP
                                      user name, the value is that identity's own generated password. Unset or empty = the
                                      identity is disabled. At least one is required.
    PORT                              listener port (Render's convention; default 10000)
    RELAY_BIND_HOST                   default 0.0.0.0 (a Render private service is reachable on the private network only)
    RELAY_TLS_CERT_FILE, RELAY_TLS_KEY_FILE   optional; when both are set STARTTLS is offered and AUTH requires it
    RELAY_MAX_MESSAGE_BYTES           default 3 MiB (Graph's sendMail JSON request limit is about 4 MB)
    RELAY_MAX_RECIPIENTS              default 50
    RELAY_EMAIL_ALLOWLIST             optional comma-separated addresses; when set, only these may receive mail (a staging guard)

Nothing here has a default for a secret, and nothing in this module logs a value.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

CREDENTIAL_PREFIX = "RELAY_CREDENTIAL_"
MIN_CREDENTIAL_LENGTH = 24  # generated credentials are far longer; a short one is a typo or a human-made password
IDENTITY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class ConfigError(Exception):
    """The environment cannot start a safe relay. The message names variables, never values."""


@dataclass(frozen=True)
class GraphConfig:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)
    user_id: str
    save_to_sent: bool = False

    @property
    def is_configured(self) -> bool:
        return bool(self.tenant_id and self.client_id and self.client_secret and self.user_id)


@dataclass(frozen=True)
class RelayConfig:
    graph: GraphConfig
    credentials: Mapping[str, str] = field(repr=False)  # identity -> password
    host: str = "0.0.0.0"
    port: int = 10000
    tls_cert_file: str = ""
    tls_key_file: str = ""
    max_message_bytes: int = 3 * 1024 * 1024
    max_recipients: int = 50
    allowlist: frozenset[str] | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "RelayConfig":
        env = os.environ if env is None else env

        def get(name: str) -> str:
            return (env.get(name) or "").strip()

        graph = GraphConfig(
            tenant_id=get("GRAPH_EMAIL_TENANT_ID"),
            client_id=get("GRAPH_EMAIL_CLIENT_ID"),
            client_secret=get("GRAPH_EMAIL_CLIENT_SECRET"),
            user_id=get("GRAPH_EMAIL_USER_ID"),
            save_to_sent=get("GRAPH_EMAIL_SAVE_TO_SENT").lower() in {"1", "true", "yes", "on"},
        )
        missing = [
            name
            for name, value in (
                ("GRAPH_EMAIL_TENANT_ID", graph.tenant_id),
                ("GRAPH_EMAIL_CLIENT_ID", graph.client_id),
                ("GRAPH_EMAIL_CLIENT_SECRET", graph.client_secret),
                ("GRAPH_EMAIL_USER_ID", graph.user_id),
            )
            if not value
        ]
        if missing:
            raise ConfigError("Graph configuration is incomplete; set " + ", ".join(missing))

        credentials: dict[str, str] = {}
        for name in sorted(env):
            if not name.startswith(CREDENTIAL_PREFIX):
                continue
            secret = get(name)
            if not secret:
                continue  # unset or empty: the identity is disabled
            identity = name[len(CREDENTIAL_PREFIX):].lower()
            if identity == "grafana":
                continue  # Ignore stale environments during retirement.
            if not IDENTITY_RE.fullmatch(identity):
                raise ConfigError(f"{name}: the identity must be letters, digits, '_' or '-' (max 32)")
            if len(secret) < MIN_CREDENTIAL_LENGTH:
                raise ConfigError(f"{name} is shorter than {MIN_CREDENTIAL_LENGTH} characters; credentials are generated, not chosen")
            credentials[identity] = secret
        if not credentials:
            raise ConfigError(f"No submission identity is enabled; set at least one {CREDENTIAL_PREFIX}<IDENTITY>")
        if len(set(credentials.values())) != len(credentials):
            raise ConfigError("Two identities share one credential; each service must hold its own")

        cert, key = get("RELAY_TLS_CERT_FILE"), get("RELAY_TLS_KEY_FILE")
        if bool(cert) != bool(key):
            raise ConfigError("RELAY_TLS_CERT_FILE and RELAY_TLS_KEY_FILE must be set together")

        allowlist = None
        if get("RELAY_EMAIL_ALLOWLIST"):
            allowlist = frozenset(a.strip().casefold() for a in get("RELAY_EMAIL_ALLOWLIST").split(",") if a.strip())

        try:
            port = int(get("PORT") or 10000)
            max_bytes = int(get("RELAY_MAX_MESSAGE_BYTES") or 3 * 1024 * 1024)
            max_rcpt = int(get("RELAY_MAX_RECIPIENTS") or 50)
        except ValueError as exc:
            raise ConfigError("PORT, RELAY_MAX_MESSAGE_BYTES and RELAY_MAX_RECIPIENTS must be integers") from exc

        return cls(
            graph=graph,
            credentials=credentials,
            host=get("RELAY_BIND_HOST") or "0.0.0.0",
            port=port,
            tls_cert_file=cert,
            tls_key_file=key,
            max_message_bytes=max_bytes,
            max_recipients=max_rcpt,
            allowlist=allowlist,
        )
