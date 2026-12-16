"""Persistence guard for collector credentials.

Field-name redaction is not enough: a Node-RED flow, a header pair, or a URL can carry a
credential under a name that is not a secret. Staging runs every payload, identifier, and
cursor through this guard. Flow nodes use a separate allowlist because the rest of a node is
free-form text.
"""
from urllib.parse import urlsplit, urlunsplit

from apps.commondata.collector.redact import is_secret_key, redact

# Header names that carry a credential even when the pair's key is not a secret word.
_HEADER_NAMES = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
_FLOW_FIELDS = ("id", "type", "z", "name", "x", "y", "wires", "disabled")


def secret_values(credentials):
    values = []
    for value in (credentials or {}).values():
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def project_flow_node(node):
    """The fields of a flow node that describe the flow without its credentials or code."""
    if not isinstance(node, dict):
        return {}
    projected = {}
    for key in _FLOW_FIELDS:
        if key in node:
            projected[key] = node.get(key)
    credentials = node.get("credentials")
    if "credentials" in node:
        projected["credentials"] = {"present": True} if credentials not in (None, "", [], {}) else None
    return projected


def guard(value, secrets):
    """A JSON-ready copy with collector credential values removed."""
    return _guard(redact(value), [secret for secret in secrets or [] if secret])


def guard_text(value, secrets):
    if value is None:
        return None
    cleaned = _scrub_string(str(value), [secret for secret in secrets or [] if secret])
    return cleaned or None


def _guard(value, secrets):
    if isinstance(value, str):
        return _scrub_string(value, secrets)
    if isinstance(value, dict):
        if _header_pair(value):
            value = _redact_header(value)
        return {str(key): _guard(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_guard(item, secrets) for item in value]
    return value


def _header_pair(value):
    if "value" not in value:
        return False
    return "name" in value or "key" in value


def _redact_header(value):
    name = str(value.get("name") if "name" in value else value.get("key") or "")
    if is_secret_key(name) or name.lower() in _HEADER_NAMES:
        redacted = dict(value)
        redacted["value"] = {"present": True} if value.get("value") not in (None, "", [], {}) else None
        return redacted
    return value


def _scrub_string(text, secrets):
    cleaned = _strip_userinfo(text)
    for secret in secrets:
        if len(secret) >= 8 or cleaned == secret:
            cleaned = cleaned.replace(secret, "")
    return cleaned


def _strip_userinfo(text):
    if "://" not in text or "@" not in text:
        return text
    parts = urlsplit(text)
    if not parts.hostname or (not parts.username and not parts.password):
        return text
    host = parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))
