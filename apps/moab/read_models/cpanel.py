"""Project raw cPanel UAPI facts into Moab DNS and certificate rows."""
from base64 import b64decode
from binascii import Error
from datetime import UTC, datetime


def _decode(value):
    if isinstance(value, str):
        try:
            return b64decode(value, validate=True).decode()
        except (Error, ValueError):
            pass
    return None


def dns_rows(record, payload):
    kind = payload.get("record_type")
    if payload.get("type") != "record" or not isinstance(kind, str):
        return
    zone = record.rpartition(":")[0]
    name = _decode(payload.get("dname_b64"))
    if name is not None:
        name = name.lower().rstrip(".")
        name = "@" if name == zone else name.removesuffix("." + zone)
    encoded = payload.get("data_b64")
    parts = [_decode(part) for part in encoded] if isinstance(encoded, list) else []
    priority = value = None
    if parts and None not in parts:
        if kind == "MX" and len(parts) >= 2:
            priority, value = parts[0], parts[1].rstrip(".")
        elif kind == "TXT":
            value = "".join(parts)
        else:
            value = " ".join(parts)
            if kind in ("CNAME", "NS"):
                value = value.rstrip(".")
    yield {"domain": zone, "type": kind, "name": name, "value": value,
           "ttl": payload.get("ttl"), "priority": priority}


def cert_rows(payload, today):
    domains = payload.get("domains")
    if payload.get("domain_is_configured", 1) != 1 or not isinstance(domains, list):
        return
    issuer = payload.get("issuer")
    issuer = (issuer.get("organizationName") or issuer.get("commonName")) if isinstance(issuer, dict) else None
    try:
        expires = datetime.fromtimestamp(int(payload.get("not_after")), UTC).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return
    days = (expires - today).days
    window = next(label for limit, label in (
        (-1, "expired"), (30, "within_30"), (60, "31_60"), (90, "61_90"), (float("inf"), "beyond_90"),
    ) if days <= limit)
    for domain in domains:
        if isinstance(domain, str) and domain:
            yield {"domain": domain.lower(), "issuer": issuer, "expires": expires.isoformat(),
                   "days_to_expiry": days, "expiry_window": window}
