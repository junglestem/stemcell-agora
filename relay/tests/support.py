"""Test doubles shared by the relay tests: a fake Graph (token endpoint + sendMail) and a loopback relay."""
from __future__ import annotations

import json
import socket
from typing import Any, Callable, Dict, List, Optional

from aiosmtpd.controller import Controller

from relay.config import GraphConfig, RelayConfig
from relay.server import build_controller

CREDENTIALS = {
    "agora": "agora-credential-0123456789abcdef",
    "canopy": "canopy-credential-0123456789abcdef",
    "grafana": "grafana-credential-0123456789abcdef",
}
GRAPH = GraphConfig(tenant_id="tenant-1", client_id="client-1", client_secret="graph-secret-do-not-log", user_id="notifications@acme.jstem.io")
TOKEN = "graph-access-token-do-not-log"


class FakeResponse:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code, self._body, self.text, self.headers = status_code, body, json.dumps(body), {}

    def json(self) -> Any:
        return self._body


class FakeGraph:
    """Stands in for login.microsoftonline.com and graph.microsoft.com. MSAL calls get/post on it exactly as it would on a
    requests session, and the engine's sendMail call lands in `sendmail_requests` with the real URL, headers and body."""

    def __init__(self, sendmail_status: int = 202, sendmail_body: Optional[dict] = None, token_ok: bool = True) -> None:
        self.sendmail_status, self.sendmail_body, self.token_ok = sendmail_status, sendmail_body or {}, token_ok
        self.discovery_requests: List[str] = []
        self.token_requests: List[Dict[str, Any]] = []
        self.sendmail_requests: List[Dict[str, Any]] = []

    @property
    def deliveries(self) -> List[Dict[str, Any]]:
        """The posts the relay made. Agora's own tests use this name so they do not spell the Graph call."""
        return self.sendmail_requests

    def get(self, url, params=None, headers=None, **kwargs):
        self.discovery_requests.append(url)
        if "discovery/instance" in url:
            return FakeResponse(200, {"tenant_discovery_endpoint": "x", "metadata": [{"preferred_network": "login.microsoftonline.com", "preferred_cache": "login.windows.net", "aliases": ["login.microsoftonline.com", "login.windows.net"]}]})
        base = "https://login.microsoftonline.com/" + GRAPH.tenant_id
        return FakeResponse(200, {"authorization_endpoint": base + "/oauth2/v2.0/authorize", "token_endpoint": base + "/oauth2/v2.0/token", "issuer": base + "/v2.0"})

    def post(self, url, params=None, data=None, headers=None, json=None, timeout=None, **kwargs):
        if url.endswith("/oauth2/v2.0/token"):
            self.token_requests.append({"url": url, "data": dict(data or {})})
            if not self.token_ok:
                return FakeResponse(401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided."})
            return FakeResponse(200, {"access_token": TOKEN, "expires_in": 3600, "token_type": "Bearer"})
        self.sendmail_requests.append({"url": url, "headers": dict(headers or {}), "json": json, "data": data, "timeout": timeout})
        return FakeResponse(self.sendmail_status, self.sendmail_body)

    def close(self) -> None:
        pass


class RecordingMailbox:
    """A mailbox that records what it is asked to send (or raises what it is told to)."""

    def __init__(self, error: Optional[Exception] = None) -> None:
        self.sent: List[dict] = []
        self.error = error

    def send_message(self, message: dict, **kwargs) -> None:
        if self.error:
            raise self.error
        self.sent.append(message)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def relay_config(**overrides) -> RelayConfig:
    values: Dict[str, Any] = dict(graph=GRAPH, credentials=dict(CREDENTIALS), host="127.0.0.1", port=free_port())
    values.update(overrides)
    return RelayConfig(**values)


def start_relay(mailbox, **overrides) -> tuple[Controller, RelayConfig]:
    config = relay_config(**overrides)
    controller = build_controller(config, mailbox)
    controller.start()
    return controller, config
