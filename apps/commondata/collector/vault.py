"""Encrypted values for the credential names listed on a collector integration."""
from cryptography.fernet import Fernet, InvalidToken

KEY_ENV = "COLLECTOR_VAULT_KEY"
ANALYTICS_KEY = "GOOGLE_APPLICATION_CREDENTIALS"
VAULT_ONLY = frozenset({"META_SYSTEM_USER_TOKEN"})


class VaultError(ValueError):
    pass


def cipher(environ):
    try:
        return Fernet(environ.get(KEY_ENV, ""))
    except (TypeError, ValueError):
        raise VaultError("Collector vault key is unavailable or invalid.") from None


def decrypt(environ, ciphertext):
    try:
        return cipher(environ).decrypt(bytes(ciphertext)).decode()
    except (InvalidToken, UnicodeError):
        raise VaultError("Collector credential cannot be opened.") from None


def stored_credentials(cursor, key, names):
    cursor.execute("""
        SELECT name, ciphertext FROM public.collector_credential
        WHERE integration_key = %s AND name = ANY(%s)
    """, (key, list(names)))
    return dict(cursor.fetchall())


def credential_names(names):
    # Collector bootstrap material stays in the collector environment.
    return tuple(dict.fromkeys(name for name in names or () if name != KEY_ENV))


def environment_value(name, environ):
    raw = environ.get(name, "")
    return raw.strip("\r\n") if "PASSWORD" in name else raw.strip()


def legacy_value(name, environ):
    if name in VAULT_ONLY:
        return ""
    value = environment_value(name, environ)
    if name == ANALYTICS_KEY and value:
        try:
            with open(value, encoding="utf-8") as handle:
                return handle.read()
        except (OSError, UnicodeError, ValueError):
            raise VaultError("Collector Analytics credential file is unavailable.") from None
    return value


def resolve(connection, key, names, environ):
    with connection.cursor() as cursor:
        stored = stored_credentials(cursor, key, credential_names(names))
    return {
        name: decrypt(environ, stored[name]) if name in stored else legacy_value(name, environ)
        for name in names
    }
