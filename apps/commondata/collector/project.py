"""Persistence guard for collector credentials.

Field-name redaction is not enough: a Node-RED flow, a header pair, or a URL can carry a
credential under a name that is not a secret, and the credential can be the key itself.
Staging runs every payload, identifier, and cursor through this guard. A short credential is
removed even when it sits inside a longer value. A JSON number is removed when it is the
numeric value of a credential, and other numbers stay. A Decimal is compared before it is
formatted, so a match is removed whole and any other decimal keeps its fixed-point text.
Flow nodes use a separate allowlist because the rest of a node is free-form text. Runtime
tokens and session cookies join the same list.
"""
import re
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

from apps.commondata.collector.redact import is_secret_key, redact

# Header names that carry a credential even when the pair's key is not a secret word.
_HEADER_NAMES = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
_FLOW_FIELDS = ("id", "type", "z", "name", "x", "y", "wires", "disabled")
# A digit string, optional sign, optional fraction. Exponents are not a numeric form: "1e2" is text.
_NUMBER_TEXT = re.compile(r"[+-]?\d+(?:\.\d+)?\Z")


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
    """A JSON-ready copy with collector credential values removed from keys and values."""
    return _guard(redact(value, keep_decimals=True), _secrets(secrets))


def guard_text(value, secrets):
    if value is None:
        return None
    cleaned = _scrub_string(str(value), _secrets(secrets))
    return cleaned or None


def _secrets(secrets):
    """Non-empty secrets, longest first, so a shorter one cannot split a longer one apart."""
    found = []
    for secret in secrets or []:
        if isinstance(secret, str) and secret.strip():
            found.append(secret.strip())
    return sorted(set(found), key=len, reverse=True)


def _guard(value, secrets):
    if isinstance(value, Decimal):
        # Compare before format(). "0123456" equals 123456.0, and "123456" must not turn 123456.50 into ".50".
        return "" if _number_is_secret(value, secrets) else format(value, "f")
    if isinstance(value, str):
        return _scrub_string(value, secrets)
    # bool is an int. A flag must not be treated as the number 0 or 1.
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return "" if _number_is_secret(value, secrets) else value
    if isinstance(value, dict):
        if _header_pair(value):
            value = _redact_header(value)
        cleaned = {}
        for key, item in value.items():
            name = _scrub_string(str(key), secrets) or "redacted"
            cleaned[name] = _guard(item, secrets)
        return cleaned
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


def _number_is_secret(value, secrets):
    """True when this number is a credential, not merely a number that shares some of its digits."""
    try:
        numeric = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ArithmeticError, ValueError):
        return False
    if not numeric.is_finite():
        return False
    for secret in secrets:
        if _NUMBER_TEXT.fullmatch(secret) is None:
            continue
        try:
            if Decimal(secret) == numeric:
                return True
        except (ArithmeticError, ValueError):
            continue
    return False


def _scrub_string(text, secrets):
    """Remove every credential, including one shorter than eight characters embedded in other text."""
    cleaned = _strip_userinfo(text)
    for secret in secrets:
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
