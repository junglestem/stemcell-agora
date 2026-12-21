"""Read-only cPanel UAPI poll for one hosting account.

The API token can write. cPanel has no read-only scope for it, so this poller requests only
``READ_FUNCTIONS``, and only with GET. Anything else is refused before a request is built.

Moab staged a projection: five DNS types, installed certificates, and disk and bandwidth.
This poll stages the read surface of those five calls. Every parsed zone line is kept, including
SOA, NS, and comments. Every certificate is kept, including one that is stored and not installed.
Every usage resource is kept, including email and databases. A subdomain has no zone of its own,
so its zone is not requested. A zone the account does not serve becomes a failed ``dns_zone``
record and the rest of the account is still staged. Temporary domains are not hidden.

``CPANEL_TOKEN`` is the credential. ``CPANEL_HOST`` and ``CPANEL_USER`` are settings: the account
name appears in document roots, so it is not treated as a secret value.

Every record declares ``CPANEL_USER@<host>`` as its account. The host is the normalized hostname
this poll called, without a scheme or port. ``target_scope.account`` is that same identity.
Changing the user or the host declares a different account, so the previous binding does not
publish the new one. A payload ``user`` that names a different account is rejected.
"""
import re

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials, require_setting

PORT = 2083
READ_FUNCTIONS = (
    "DomainInfo/list_domains",
    "DomainInfo/domains_data",
    "DNS/parse_zone",
    "SSL/list_certs",
    "ResourceUsage/get_usages",
)
DOMAIN_KEYS = (
    ("main", "main_domain"),
    ("addon", "addon_domains"),
    ("subdomain", "sub_domains"),
    ("parked", "parked_domains"),
)
HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")

DOMAIN_DATASET = "domain"
DOMAIN_DETAIL_DATASET = "domain_detail"
DNS_RECORD_DATASET = "dns_record"
SSL_CERT_DATASET = "ssl_cert"
ACCOUNT_USAGE_DATASET = "account_usage"

DATASETS = (
    DOMAIN_DATASET,
    DOMAIN_DETAIL_DATASET,
    DNS_RECORD_DATASET,
    SSL_CERT_DATASET,
    ACCOUNT_USAGE_DATASET,
)
DNS_ZONE_FAILURE = "dns_zone"
FAILURE_MARKERS = {DNS_RECORD_DATASET: DNS_ZONE_FAILURE}


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "CPANEL_TOKEN")
    host = normalize_host(require_setting(settings, "CPANEL_HOST"))
    user = require_setting(settings, "CPANEL_USER")
    if not isinstance(user, str) or not user.strip() or any(char.isspace() for char in user):
        raise PollError("invalid_settings")
    user = user.strip()
    identity = f"{user}@{host}"
    scope = {"account": identity}
    headers = {"Authorization": f"cpanel {user}:{credentials['CPANEL_TOKEN'].strip()}", "Accept": "application/json"}
    base = f"https://{host}:{PORT}"
    domains = _domains(_required(http, base, headers, "DomainInfo/list_domains"))
    records = [_scoped(DOMAIN_DATASET, row["name"].lower(), row, scope, user) for row in domains]
    records.extend(_details(http, base, headers, scope, user))
    for row in domains:
        if row["kind"] == "subdomain":
            continue
        records.extend(_zone(http, base, headers, row["name"].lower(), scope, user))
    records.extend(_objects(http, base, headers, "SSL/list_certs", SSL_CERT_DATASET, "id", scope, user))
    records.extend(_objects(http, base, headers, "ResourceUsage/get_usages", ACCOUNT_USAGE_DATASET, "id", scope, user))
    return Outcome(records)


def _scoped(dataset, source, payload, scope, user, *, state="settled", error_class=None):
    """Bind one observation to the account this poll authenticated as."""
    if state == "settled" and isinstance(payload, dict):
        found = payload.get("user")
        if found not in (None, "") and str(found) != user:
            raise PollError("conflicting_scope")
    return Record(dataset, source, payload, state=state, error_class=error_class, scope=scope)


def normalize_host(value):
    text = str(value).strip()
    lowered = text.lower()
    if lowered.startswith("http://"):
        raise PollError("insecure_target")
    if lowered.startswith("https://"):
        text = text[8:]
    text = text.rstrip("/")
    if text.endswith(f":{PORT}"):
        text = text[: -(len(str(PORT)) + 1)]
    if not HOSTNAME.fullmatch(text):
        raise PollError("invalid_target")
    return text


def _required(http, base, headers, function, params=None):
    data = _call(http, base, headers, function, params)
    if data is None:
        raise PollError("invalid_response")
    return data


def _call(http, base, headers, function, params=None):
    """One allowlisted GET. ``None`` is a UAPI error page. A refused token raises."""
    if function not in READ_FUNCTIONS:
        raise PollError("refused_path")
    response = http.request("GET", f"{base}/execute/{function}", headers=headers, params=params)
    if response.status_code in (401, 403):
        raise status_error(response)
    if response.status_code != 200:
        raise status_error(response)
    payload = response.json()
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        payload = payload["result"]
    if not isinstance(payload, dict):
        raise PollError("invalid_response")
    status = payload.get("status")
    if isinstance(status, bool) or status != 1:
        return None
    return payload.get("data")


def _domains(data):
    if not isinstance(data, dict):
        raise PollError("invalid_response")
    found = []
    main = data.get("main_domain")
    if main not in (None, ""):
        found.append(("main", main))
    for kind, key in DOMAIN_KEYS[1:]:
        names = data.get(key)
        if not isinstance(names, list):
            raise PollError("invalid_response")
        found.extend((kind, name) for name in names)
    rows, seen = [], set()
    for kind, name in found:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise PollError("invalid_response")
        lowered = name.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        rows.append({"name": name, "kind": kind})
    if not rows:
        raise PollError("invalid_response")
    return rows


def _details(http, base, headers, scope, user):
    try:
        data = _call(http, base, headers, "DomainInfo/domains_data", {"format": "list"})
    except PollError as exc:
        propagate_throttle(exc)
        if exc.error_class in ("HTTP_401", "HTTP_403"):
            raise
        return [_scoped(DOMAIN_DETAIL_DATASET, "domains_data", None, scope, user, state="failed", error_class=exc.error_class)]
    if data is None:
        return [_scoped(DOMAIN_DETAIL_DATASET, "domains_data", None, scope, user, state="failed", error_class="invalid_response")]
    entries = _entries(data)
    if entries is None:
        return [_scoped(DOMAIN_DETAIL_DATASET, "domains_data", None, scope, user, state="failed", error_class="invalid_response")]
    records = []
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            records.append(_scoped(DOMAIN_DETAIL_DATASET, str(index), None, scope, user, state="failed", error_class="invalid_response"))
            continue
        name = item.get("domain")
        source = f"{name.lower()}:{index}" if isinstance(name, str) and name.strip() else str(index)
        records.append(_scoped(DOMAIN_DETAIL_DATASET, source, item, scope, user))
    return records


def _entries(data):
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return None
    found = []
    for group in data.values():
        if isinstance(group, list):
            found.extend(group)
        elif isinstance(group, dict):
            found.append(group)
    return found


def _zone(http, base, headers, zone, scope, user):
    try:
        data = _call(http, base, headers, "DNS/parse_zone", {"zone": zone})
    except PollError as exc:
        propagate_throttle(exc)
        if exc.error_class in ("HTTP_401", "HTTP_403"):
            raise
        return [_scoped(DNS_ZONE_FAILURE, zone, None, scope, user, state="failed", error_class=exc.error_class)]
    if not isinstance(data, list):
        return [_scoped(DNS_ZONE_FAILURE, zone, None, scope, user, state="failed", error_class="invalid_response")]
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            return [_scoped(DNS_ZONE_FAILURE, zone, None, scope, user, state="failed", error_class="invalid_response")]
        records.append(_scoped(DNS_RECORD_DATASET, f"{zone}:{index}", item, scope, user))
    return records


def _objects(http, base, headers, function, dataset, identity, scope, user):
    data = _required(http, base, headers, function)
    if not isinstance(data, list):
        raise PollError("invalid_response")
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            records.append(_scoped(dataset, str(index), None, scope, user, state="failed", error_class="invalid_response"))
            continue
        source = item.get(identity)
        records.append(_scoped(dataset, source if source not in (None, "") else index, item, scope, user))
    return records
