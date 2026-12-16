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
"""
import re

from apps.commondata.collector.errors import PollError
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


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None):
    require_credentials(credentials, "CPANEL_TOKEN")
    host = _host(require_setting(settings, "CPANEL_HOST"))
    user = require_setting(settings, "CPANEL_USER")
    if not isinstance(user, str) or not user.strip() or any(char.isspace() for char in user):
        raise PollError("invalid_settings")
    headers = {"Authorization": f"cpanel {user.strip()}:{credentials['CPANEL_TOKEN'].strip()}", "Accept": "application/json"}
    base = f"https://{host}:{PORT}"
    domains = _domains(_required(http, base, headers, "DomainInfo/list_domains"))
    records = [Record("domain", row["name"].lower(), row) for row in domains]
    records.extend(_details(http, base, headers))
    for row in domains:
        if row["kind"] == "subdomain":
            continue
        records.extend(_zone(http, base, headers, row["name"].lower()))
    records.extend(_objects(http, base, headers, "SSL/list_certs", "ssl_cert", "id"))
    records.extend(_objects(http, base, headers, "ResourceUsage/get_usages", "account_usage", "id"))
    return Outcome(records)


def _host(value):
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
        raise PollError(f"HTTP_{response.status_code}")
    if response.status_code != 200:
        raise PollError(f"HTTP_{response.status_code}")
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


def _details(http, base, headers):
    try:
        data = _call(http, base, headers, "DomainInfo/domains_data", {"format": "list"})
    except PollError as exc:
        if exc.error_class in ("HTTP_401", "HTTP_403"):
            raise
        return [Record("domain_detail", "domains_data", state="failed", error_class=exc.error_class)]
    if data is None:
        return [Record("domain_detail", "domains_data", state="failed", error_class="invalid_response")]
    entries = _entries(data)
    if entries is None:
        return [Record("domain_detail", "domains_data", state="failed", error_class="invalid_response")]
    records = []
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            records.append(Record("domain_detail", str(index), state="failed", error_class="invalid_response"))
            continue
        name = item.get("domain")
        source = f"{name.lower()}:{index}" if isinstance(name, str) and name.strip() else str(index)
        records.append(Record("domain_detail", source, item))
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


def _zone(http, base, headers, zone):
    try:
        data = _call(http, base, headers, "DNS/parse_zone", {"zone": zone})
    except PollError as exc:
        if exc.error_class in ("HTTP_401", "HTTP_403"):
            raise
        return [Record("dns_zone", zone, state="failed", error_class=exc.error_class)]
    if not isinstance(data, list):
        return [Record("dns_zone", zone, state="failed", error_class="invalid_response")]
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            return [Record("dns_zone", zone, state="failed", error_class="invalid_response")]
        records.append(Record("dns_record", f"{zone}:{index}", item))
    return records


def _objects(http, base, headers, function, dataset, identity):
    data = _required(http, base, headers, function)
    if not isinstance(data, list):
        raise PollError("invalid_response")
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            records.append(Record(dataset, str(index), state="failed", error_class="invalid_response"))
            continue
        source = item.get(identity)
        records.append(Record(dataset, source if source not in (None, "") else index, item))
    return records
