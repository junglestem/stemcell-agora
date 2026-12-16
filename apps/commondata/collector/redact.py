"""Drop token secrets from a staged payload and keep the fact that one was present."""
import re
from datetime import date, datetime
from decimal import Decimal

# Token secrets only. Account numbers, DNS TXT values, and other read-surface fields stay:
# visibility is decided when the fact is read, not when it is staged.
_SECRET = re.compile(
    r"(token|secret|password|passwd|passphrase|api[_-]?key|credential|private[_-]?key|authorization|psk)",
    re.IGNORECASE,
)


def is_secret_key(key):
    return bool(_SECRET.search(str(key).replace("-", "_")))


def redact(value, *, keep_decimals=False):
    """Return a JSON-ready copy. A non-empty secret becomes ``{"present": true}``.

    ``keep_decimals`` leaves a Decimal unchanged. The persistence guard compares that number
    before ``format(value, "f")``. Other callers still receive the fixed-point text.
    """
    if isinstance(value, Decimal):
        return value if keep_decimals else format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if is_secret_key(key):
                out[str(key)] = {"present": True} if item not in (None, "", [], {}) else None
            else:
                out[str(key)] = redact(item, keep_decimals=keep_decimals)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item, keep_decimals=keep_decimals) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
