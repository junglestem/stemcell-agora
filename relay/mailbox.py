"""Microsoft Graph outbound engine: a port of Canopy's MailboxClient (stemcell-canopy `apps/notifications/mailbox.py`).

Same behavior: client-credentials token acquisition through MSAL against the deployment's Entra app, a cached token refreshed
a minute before expiry, and one send-only call, `POST /users/{user}/sendMail`, as the deployment's notifications mailbox.
No read, list or delete call exists here. The differences are mechanical: no Django (the relay is not a Django app), a
monotonic clock instead of `timezone.now()`, a lock because the relay sends from threads, and `MailboxError.status_code`
so the SMTP front can tell a retryable failure from a permanent one.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import quote

import msal
import requests

from .config import GraphConfig

LOGGER = logging.getLogger("relay.mailbox")
GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]


class MailboxError(Exception):
    """A token or sendMail failure. `status_code` is Graph's HTTP status when there was one."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code

    @property
    def transient(self) -> bool:
        """Worth retrying: no HTTP answer (network, token endpoint), a rejected cached token (401), throttling, or a Graph 5xx."""
        return self.status_code is None or self.status_code in {401, 429} or self.status_code >= 500


class MailboxClient:
    def __init__(self, config: GraphConfig, *, http: Any = None) -> None:
        """`http` is for tests only: a requests-like object used for the MSAL token calls and for sendMail. In production it is
        None, so MSAL builds its own bounded (30 s) session and sendMail uses `requests.post`, exactly as Canopy does."""
        if not config.is_configured:
            raise ValueError("Graph configuration is incomplete")
        self.config = config
        self._http = http
        self._app = msal.ConfidentialClientApplication(
            client_id=config.client_id,
            client_credential=config.client_secret,
            authority=f"https://login.microsoftonline.com/{config.tenant_id}",
            timeout=30,  # bound the identity-provider token request like the sendMail request
            **({"http_client": http} if http is not None else {}),
        )
        self._lock = threading.Lock()
        self._token: Optional[str] = None
        self._token_expires_at = 0.0
        self._user_path = quote(config.user_id)

    def _access_token(self) -> str:
        with self._lock:
            now = time.monotonic()
            if self._token and now <= self._token_expires_at - 60:
                return self._token
            result = self._app.acquire_token_silent(scopes=GRAPH_SCOPES, account=None)
            if not result:
                result = self._app.acquire_token_for_client(scopes=GRAPH_SCOPES)
            access_token = result.get("access_token") if isinstance(result, dict) else None
            if not access_token:
                description = (result.get("error_description") if isinstance(result, dict) else None) or "unknown"
                raise MailboxError(f"Unable to acquire Microsoft Graph token: {description.splitlines()[0][:200]}")
            self._token = access_token
            self._token_expires_at = now + int(result.get("expires_in") or 300)
            return access_token

    def send_message(self, message: Dict[str, Any], *, timeout: int = 30, mime: Optional[str] = None) -> None:
        """Dispatch one message in Graph's mail schema through sendMail, as the notifications mailbox."""
        if not any(message.get(key) for key in ("toRecipients", "ccRecipients", "bccRecipients")):
            raise MailboxError("Graph message requires at least one recipient")
        url = f"{GRAPH_BASE_URL}/users/{self._user_path}/sendMail"
        if mime is None:
            payload = {"json": {"message": message, "saveToSentItems": self.config.save_to_sent}}
        else:
            payload = {"data": mime}
        headers = {
            "Authorization": f"Bearer {self._access_token()}",
            "Content-Type": "application/json" if mime is None else "text/plain",
            "ConsistencyLevel": "eventual",
        }
        post = (self._http or requests).post
        try:
            response = post(url, headers=headers, timeout=timeout, **payload)
        except requests.RequestException as exc:
            raise MailboxError(f"Graph sendMail request error: {type(exc).__name__}") from exc
        if response.status_code not in {200, 202}:
            if response.status_code == 401:
                with self._lock:
                    self._token = None  # revoked or expired early: acquire a fresh one on the next send
            detail = None
            try:
                data = response.json()
                if isinstance(data, dict):
                    detail = (data.get("error") or {}).get("message")
            except ValueError:
                pass
            raise MailboxError(f"Graph sendMail failed ({response.status_code}): {str(detail or 'unknown error')[:200]}", response.status_code)
