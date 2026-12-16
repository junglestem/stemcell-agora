"""Credential primitives lifted from stemcell-canopy apps/registry/credentials.py.

MQTT passwords are stored only as a Mosquitto ``$7$`` hash. Webhook tokens are stored
only as a SHA-256 digest. The password and the token are returned once and never written.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets

MQTT_HASH_ITERATIONS = 101  # fixed by the $7$ format Mosquitto reads
MQTT_SALT_BYTES = 12
MQTT_PASSWORD_BYTES = 24
WEBHOOK_TOKEN_BYTES = 32


def new_mqtt_password() -> str:
    return secrets.token_urlsafe(MQTT_PASSWORD_BYTES)


def hash_mqtt_password(password: str, *, salt: bytes | None = None, iterations: int = MQTT_HASH_ITERATIONS) -> str:
    salt = salt if salt is not None else secrets.token_bytes(MQTT_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations)
    return "$7$%d$%s$%s" % (
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def _parse_mqtt_hash(stored: str):
    parts = stored.split("$")
    if len(parts) != 5 or parts[0] != "" or parts[1] != "7":
        return None
    try:
        return int(parts[2]), base64.b64decode(parts[3], validate=True), base64.b64decode(parts[4], validate=True)
    except (ValueError, binascii.Error):
        return None


_DUMMY_MQTT_HASH = hash_mqtt_password(secrets.token_urlsafe(16))


def verify_mqtt_password(password: str, stored: str | None) -> bool:
    parsed = _parse_mqtt_hash(stored) if stored else None
    known = parsed is not None
    iterations, salt, expected = parsed or _parse_mqtt_hash(_DUMMY_MQTT_HASH)
    actual = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected) and known


def mqtt_username(identifier: str, generation: int) -> str:
    """The broker username frozen Canopy issues: ``<identifier>~<generation>``."""
    return f"{identifier}~{generation}"


def new_webhook_token() -> str:
    return secrets.token_urlsafe(WEBHOOK_TOKEN_BYTES)


def hash_webhook_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_webhook_token(token: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_webhook_token(token), stored_hash or "")
