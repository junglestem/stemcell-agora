"""QuickBooks refresh-ahead and encrypted pair storage."""
import json
import logging
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from django.db import DatabaseError, transaction
from django.utils.dateparse import parse_datetime

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error

INTEGRATION_KEYS = frozenset({"quickbooks", "quickbooks_demo"})
KEY_ENV = "COLLECTOR_VAULT_KEY"
CLIENT_ENV = ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET")
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REFRESH_MARGIN = timedelta(minutes=10)
LOGGER = logging.getLogger("collector.quickbooks")


def log_response(response, operation):
    intuit_tid = next(
        (value for name, value in response.headers.items() if name.lower() == "intuit_tid"),
        None,
    )
    if intuit_tid:
        LOGGER.info(
            "quickbooks response operation=%s status=%s intuit_tid=%r",
            operation, response.status_code, intuit_tid,
        )


def cipher(key):
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        raise PollError("qbo_token_key_invalid") from None


def expires_at(pair, field):
    value = pair[field]
    if value is None:
        return None
    expiry = parse_datetime(value)
    if expiry is None or expiry.utcoffset() is None:
        raise ValueError
    return expiry


def validate(pair):
    if not isinstance(pair["access_token"], str):
        raise ValueError
    if not isinstance(pair["refresh_token"], str) or not pair["refresh_token"].strip():
        raise ValueError
    expires_at(pair, "access_expires_at")
    expires_at(pair, "refresh_expires_at")


def _refresh(http, client, pair, now):
    try:
        response = http.request(
            "POST", TOKEN_URL, auth=client, headers={"Accept": "application/json"},
            data={"grant_type": "refresh_token", "refresh_token": pair["refresh_token"]},
        )
    except PollError as exc:
        propagate_throttle(exc)
        raise PollError("qbo_refresh_network") from None
    log_response(response, "token_refresh")
    if response.status_code != 200:
        try:
            error = response.json().get("error")
        except (PollError, AttributeError):
            error = None
        if error in ("invalid_grant", "invalid_client", "invalid_request"):
            raise PollError(f"qbo_refresh_{error}")
        raise status_error(response, error_class=f"qbo_refresh_http_{response.status_code}")
    try:
        payload = response.json()
        access = payload["access_token"]
        refresh = payload["refresh_token"]
        access_seconds = payload["expires_in"]
        refresh_seconds = payload["x_refresh_token_expires_in"]
        if any(not isinstance(token, str) or not token.strip() for token in (access, refresh)):
            raise ValueError
        if any(type(seconds) is not int or seconds <= 0 for seconds in (access_seconds, refresh_seconds)):
            raise ValueError
        return {
            "system": pair["system"],
            "access_token": access,
            "refresh_token": refresh,
            "access_expires_at": (now + timedelta(seconds=access_seconds)).isoformat(),
            "refresh_expires_at": (now + timedelta(seconds=refresh_seconds)).isoformat(),
        }
    except (PollError, ValueError, TypeError, KeyError, OverflowError):
        raise PollError("qbo_refresh_invalid_response") from None


def access_pair(connection, credentials, realm, now, http, *, environment, integration_key="quickbooks"):
    if connection is None:
        raise PollError("qbo_token_store_unavailable")
    encryption = cipher(credentials.get(KEY_ENV, ""))
    # Commit the rotated pair before touching the data API or staging facts. Lock the
    # row while refreshing so overlapping cycles cannot spend the same refresh token.
    try:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute("""
                SELECT ciphertext FROM collector_secret.oauth_token
                WHERE integration_key = %s FOR UPDATE
            """, (integration_key,))
            row = cursor.fetchone()
            if row is None:
                raise PollError("qbo_token_unseeded")
            try:
                pair = json.loads(encryption.decrypt(bytes(row[0])))
                validate(pair)
            except (InvalidToken, KeyError, TypeError, ValueError):
                raise PollError("qbo_token_unreadable") from None
            if pair.get("system") != f"{environment}-{realm}":
                raise PollError("qbo_token_realm_mismatch")
            access_expiry = expires_at(pair, "access_expires_at")
            if pair["access_token"] and access_expiry and access_expiry - now > REFRESH_MARGIN:
                return pair
            refresh_expiry = expires_at(pair, "refresh_expires_at")
            if refresh_expiry and refresh_expiry <= now:
                raise PollError("qbo_refresh_expired")
            client = tuple(credentials.get(name, "") for name in CLIENT_ENV)
            if not all(client):
                raise PollError("qbo_refresh_client_unconfigured")
            pair = _refresh(http, client, pair, now)
            cursor.execute("""
                UPDATE collector_secret.oauth_token SET ciphertext = %s, updated_at = now()
                WHERE integration_key = %s
            """, (encryption.encrypt(json.dumps(pair).encode()), integration_key))
            return pair
    except DatabaseError:
        raise PollError("qbo_token_store_failed") from None
