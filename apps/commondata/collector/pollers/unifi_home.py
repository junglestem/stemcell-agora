"""Read-only UniFi Home poll. Each configured credential is used. An API key does not suppress login.

Every site the credential can list is staged. A successful empty site list is
controller-scoped evidence and does not fan out into per-site reads.
``target_scope`` is not an intake filter: the live
binding ``{"site": ["default"]}`` is the classic site name, and the integration API identifies that
same site by a UUID (``internalReference`` holds the classic name, ``name`` is the display label).
Matching the label and then stamping the UUID dropped client and device rows before they became
endpoints. The record's site is the identity this call put in the path.

Device statistics are requested for every device the list returns, including a device
whose state is offline, updating, or absent. A non-success response is a failed
``device_statistics`` row, and a success response is staged. Integration API lists
follow ``totalCount`` through the last page. The page size is 200. An empty page
ends the list. A page that repeats the previous page's ids fails that list.
Account, hotspot, RADIUS, settings, and the signed-in account are requested
with the other classic reads.
Secret-named fields on those payloads are redacted when the fact is written. Three
routes stay in ``CONTROLLER_EXCLUSIONS`` and are not requested: this controller returns
400 to a bare ``stat/session`` and ``list/extension``, and 403 to ``/api/stat/admin``
for the deployment's view-only login. A failure of one dataset does not drop the other
reads from that cycle. Session cookies are kept for the persistence guard and are not
staged.

``stat/dpi`` and ``stat/sitedpi`` are typed POSTs ``{"type": "by_app"}``. That is the
read in this controller family whose rows carry ``cat``, ``app``, ``tx_bytes``, and
``rx_bytes`` (``list_dpi_stats_filtered`` on ``stat/sitedpi``; the same body on
``stat/dpi``). A ``by_app`` table is flattened to those rows. The twelve
access-point, gateway, and site reports are typed POSTs to
``/stat/report/<interval>.<scope>`` with ``attrs``, ``start``, and ``end``. The
attrs are ``time``, ``bytes``, ``tx_bytes``, and ``rx_bytes``. Client reports and
every other classic read stay a bare GET.
"""
from apps.commondata.collector.budget import note_secrets
from apps.commondata.collector.errors import BudgetExhausted, NotConfigured, PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.scope import scope_allows
from apps.commondata.collector.stage import Outcome, Record, empty_dataset

from .common import base_url, require_setting, segment, source_id, tls_verify

API_ROOT = "/proxy/network/integration"
LOGIN_PATH = "/api/login"
LOGOUT_PATH = "/logout"
PAGE_LIMIT = 200
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
SITE_REF = r"[A-Za-z0-9_-]{1,64}"
SITE, DEVICE, CLIENT = "site", "device", "client"
DEVICE_DETAIL, DEVICE_STATISTICS = "device_detail", "device_statistics"
API_KEY = "UNIFI_HOME_API_KEY"
API_ENDPOINTS = (
    "/v1/sites",
    "/v1/sites/{site}/devices",
    "/v1/sites/{site}/devices/{device}",
    "/v1/sites/{site}/devices/{device}/statistics/latest",
    "/v1/sites/{site}/clients",
)
CLASSIC_BASE = (
    "/api/self/sites",
    "/api/s/{site}/stat/device",
    "/api/s/{site}/stat/sta",
)
CLASSIC_SURFACE = (
    "/api/s/{site}/rest/networkconf",
    "/api/s/{site}/rest/wlanconf",
    "/api/s/{site}/list/portconf",
    "/api/s/{site}/stat/health",
    "/api/s/{site}/stat/sysinfo",
    *(f"/api/s/{{site}}/stat/report/{period}.{scope}"
      for period in ("hourly", "daily") for scope in ("site", "ap", "user", "gw")),
)
CLASSIC_READS = (
    "/api/stat/sites",
    "/api/s/{site}/stat/device-basic", "/api/s/{site}/stat/alluser", "/api/s/{site}/stat/guest", "/api/s/{site}/list/user",
    "/api/s/{site}/stat/authorization", "/api/s/{site}/stat/event", "/api/s/{site}/list/alarm",
    "/api/s/{site}/cnt/alarm", "/api/s/{site}/stat/ips/event",
    "/api/s/{site}/stat/rogueap", "/api/s/{site}/rest/rogueknown", "/api/s/{site}/stat/current-channel", "/api/s/{site}/stat/ccode",
    "/api/s/{site}/stat/dpi", "/api/s/{site}/stat/sitedpi", "/api/s/{site}/stat/dashboard",
    "/api/s/{site}/stat/report/5minutes.site", "/api/s/{site}/stat/report/5minutes.ap",
    "/api/s/{site}/stat/report/5minutes.user", "/api/s/{site}/stat/report/5minutes.gw",
    "/api/s/{site}/stat/report/monthly.site", "/api/s/{site}/stat/report/monthly.ap",
    "/api/s/{site}/stat/report/monthly.user", "/api/s/{site}/stat/report/monthly.gw",
    "/api/s/{site}/stat/report/archive.speedtest",
    "/api/s/{site}/rest/firewallrule", "/api/s/{site}/rest/firewallgroup", "/api/s/{site}/rest/routing",
    "/api/s/{site}/rest/portforward", "/api/s/{site}/list/portforward", "/api/s/{site}/stat/portforward",
    "/api/s/{site}/rest/dynamicdns",
    "/api/s/{site}/rest/tag", "/api/s/{site}/list/usergroup", "/api/s/{site}/list/wlangroup",
    "/api/s/{site}/rest/usergroup",
    "/api/s/{site}/stat/voucher", "/api/s/{site}/stat/payment",
    "/api/s/{site}/stat/fwupdate/latest-version",
    "/api/s/{site}/rest/account", "/api/s/{site}/rest/hotspotop", "/api/s/{site}/rest/radiusprofile",
    "/api/s/{site}/get/setting", "/api/s/{site}/self",
)
CLASSIC_ENDPOINTS = CLASSIC_BASE + CLASSIC_SURFACE + CLASSIC_READS
# Routes this controller confirmed, and this deployment's credential does not settle.
# The bare request is the GET ``_classic_get`` sends, with no query and no body.
# Evidence: agora-collector job job-dclo61m1egvs73cn1d5g, posted on PR #367.
# https://github.com/junglestem/stemcell-agora/pull/367#issuecomment-7985179071
# Typed reads. Everything else in CLASSIC_ENDPOINTS stays the bare GET.
DPI_READS = (
    "/api/s/{site}/stat/dpi",
    "/api/s/{site}/stat/sitedpi",
)
# by_app rows carry both cat and app. by_cat rows do not, so one declaration cannot
# promise app for that body. The site and client tables use the same type.
DPI_BODY = {"type": "by_app"}
# Access-point, gateway, and site. Client (.user) and the speed-test archive stay GET.
REPORT_SERIES_SCOPES = frozenset({"ap", "gw", "site"})
REPORT_ATTRS = ("time", "bytes", "tx_bytes", "rx_bytes")
# Windows the Art-of-WiFi stat_*_site / stat_*_aps / stat_*_gateway reads send.
# Daily and monthly end on the hour, the same way those methods do.
_HOUR_MS = 3600 * 1000
REPORT_SPAN_MS = {
    "5minutes": 12 * _HOUR_MS,
    "hourly": 7 * 24 * _HOUR_MS,
    "daily": 52 * 7 * 24 * _HOUR_MS,
    "monthly": 52 * 7 * 24 * _HOUR_MS,
}
REPORT_HOUR_ALIGNED = frozenset({"daily", "monthly"})


CONTROLLER_EXCLUSIONS = {
    "/api/s/{site}/stat/session": (
        "Controller returns 400 to the bare request. Parameter rejection, not a missing route. "
        "job job-dclo61m1egvs73cn1d5g."
    ),
    "/api/s/{site}/list/extension": (
        "Controller returns 400 to the bare request. Parameter rejection, not a missing route. "
        "job job-dclo61m1egvs73cn1d5g."
    ),
    "/api/stat/admin": (
        "Controller returns 403 for the deployment's view-only login. The route exists; "
        "the credential lacks the privilege. job job-dclo61m1egvs73cn1d5g."
    ),
}


def expected_datasets(settings, credentials):
    del settings
    classic = (SITE, *EMPTY_MARKERS)
    integration = (SITE, DEVICE, CLIENT, DEVICE_DETAIL, DEVICE_STATISTICS)
    if has_api_key(credentials) and _has_login(credentials):
        return tuple(dict.fromkeys((*integration, *classic)))
    if has_api_key(credentials):
        return integration
    return classic


def has_api_key(credentials):
    return bool(str((credentials or {}).get(API_KEY) or "").strip())


def _has_login(credentials):
    username = str((credentials or {}).get("UNIFI_HOME_USERNAME") or "").strip()
    password = str((credentials or {}).get("UNIFI_HOME_PASSWORD") or "")
    return bool(username and password.strip())


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, target_scope=None):
    """Read every site the configured credentials can reach.

    ``target_scope`` is the scheduler's site label. It is not applied. Filtering on it
    compared the classic name ``default`` with the integration API's site UUID and
    produced no client or device endpoint.
    """
    del target_scope
    if not has_api_key(credentials) and not _has_login(credentials):
        raise NotConfigured()
    root = base_url(require_setting(settings, "UNIFI_HOME_URL"))
    verify = tls_verify(settings, "UNIFI_HOME_CA_FILE", "UNIFI_HOME_VERIFY_TLS")
    records = []
    secrets = []
    api_error = None
    if has_api_key(credentials):
        try:
            records.extend(_api_key(http, root, credentials[API_KEY].strip(), verify))
        except PollError as exc:
            propagate_throttle(exc)
            api_error = exc
    if _has_login(credentials):
        username = str(credentials.get("UNIFI_HOME_USERNAME") or "").strip()
        password = str(credentials.get("UNIFI_HOME_PASSWORD") or "")
        try:
            classic_records, classic_secrets = _classic(http, root, username, password, verify, now)
        except PollError as exc:
            propagate_throttle(exc)
            if not records:
                raise api_error or exc
            api_error = exc
        else:
            records.extend(classic_records)
            secrets.extend(classic_secrets)
    elif api_error is not None:
        raise api_error
    error = api_error.error_class if api_error else next(
        (record.error_class for record in records if record.state == "failed"), None,
    )
    return Outcome(records, secrets=secrets, failed=error is not None, error_class=error)


def _api_key(http, root, api_key, verify):
    headers = {"X-API-Key": api_key, "Accept": "application/json"}
    base = root + API_ROOT
    records = []
    for site in _pages(http, base, headers, verify, "/v1/sites"):
        site_id = segment(site.get("id"), UUID)
        scope = {"site": site_id}
        records.append(Record(SITE, site_id, site, scope=scope, snapshot=True))
        try:
            devices = _pages(http, base, headers, verify, "/v1/sites/{site}/devices", site=site_id)
        except PollError as exc:
            propagate_throttle(exc)
            records.append(Record(DEVICE, site_id, state="failed", error_class=exc.error_class, scope=scope))
            devices = []
        for device in devices:
            device_id = segment(device.get("id"), UUID)
            records.append(Record(DEVICE, f"{site_id}:{device_id}", device, scope=scope, snapshot=True))
            try:
                detail = _api_get(
                    http, base, headers, verify, "/v1/sites/{site}/devices/{device}", site=site_id, device=device_id,
                )
            except PollError as exc:
                propagate_throttle(exc)
                records.append(Record(
                    DEVICE_DETAIL, f"{site_id}:{device_id}", state="failed", error_class=exc.error_class, scope=scope,
                ))
            else:
                records.append(Record(DEVICE_DETAIL, f"{site_id}:{device_id}", detail, scope=scope, snapshot=True))
            try:
                latest = _api_get(
                    http, base, headers, verify, "/v1/sites/{site}/devices/{device}/statistics/latest",
                    site=site_id, device=device_id,
                )
            except PollError as exc:
                propagate_throttle(exc)
                records.append(Record(
                    DEVICE_STATISTICS, f"{site_id}:{device_id}", state="failed", error_class=exc.error_class, scope=scope,
                ))
            else:
                records.append(Record(DEVICE_STATISTICS, f"{site_id}:{device_id}", latest, scope=scope, snapshot=True))
        try:
            clients = _pages(http, base, headers, verify, "/v1/sites/{site}/clients", site=site_id)
        except PollError as exc:
            propagate_throttle(exc)
            records.append(Record(CLIENT, site_id, state="failed", error_class=exc.error_class, scope=scope))
            continue
        for index, client in enumerate(clients):
            records.append(Record(CLIENT, f"{site_id}:{source_id(client, index, 'id', 'mac')}", client, scope=scope, snapshot=True))
    return records


def _cookie_secrets(cookies):
    """Cookie values issued by the login. The names are not secrets."""
    if not hasattr(cookies, "items"):
        return []
    secrets = []
    for value in dict(cookies.items()).values():
        text = str(value or "").strip()
        if text:
            secrets.append(text)
    return secrets


def _classic(http, root, username, password, verify, now):
    response = http.request(
        "POST", root + LOGIN_PATH, json={"username": username, "password": password},
        headers={"Accept": "application/json"}, verify=verify,
    )
    if response.status_code != 200:
        raise status_error(response)
    if not response.cookies:
        raise PollError("invalid_response")
    cookies = response.cookies
    secrets = _cookie_secrets(cookies)
    note_secrets(*secrets)
    headers = {"Accept": "application/json"}
    try:
        records = []
        discovered = []
        # Discovery is the first shared controller read. Per-site routes run only
        # for sites the catalog names.
        for template, dataset in CLASSIC_CONTROLLER_READS:
            if (template, dataset) == DISCOVERY_READ:
                batch = _discovery_records(http, root, headers, cookies, verify)
                records.extend(batch)
                discovered = [
                    record.scope["site"]
                    for record in batch
                    if record.state == "settled" and not record.empty and record.scope
                ]
                continue
            records.extend(_classic_records(http, root, headers, cookies, verify, template, dataset, now=now))
        for ref in discovered:
            for template, dataset in CLASSIC_SITE_READS:
                records.extend(_classic_records(
                    http, root, headers, cookies, verify, template, dataset, site=ref, now=now,
                ))
        return records, secrets
    finally:
        try:
            http.request("POST", root + LOGOUT_PATH, cookies=cookies, verify=verify, timeout=(5, 10))
        except (PollError, BudgetExhausted):
            pass


def _discovery_records(http, root, headers, cookies, verify):
    """Read the site catalog. An empty success is ``_empty.site`` at controller scope.

    The path key is ``name``. ``_id`` on this route is not the segment later reads use.
    A discovery failure still aborts the classic poll: later reads need the catalog.
    """
    template, dataset = DISCOVERY_READ
    data = _classic_data(_classic_get(http, root, headers, cookies, verify, template))
    if not data:
        return _empty_observation(dataset, site=None)
    records = []
    for site in data:
        try:
            ref = segment(site.get("name"), SITE_REF)
        except PollError as exc:
            propagate_throttle(exc)
            records.append(Record(dataset, "controller", state="failed", error_class=exc.error_class))
            continue
        records.append(Record(dataset, ref, site, scope={"site": ref}, snapshot=True))
    return records


def _classic_records(http, root, headers, cookies, verify, template, dataset, *, site=None, now=None):
    scope = {"site": site} if site else None
    source = site or "controller"
    try:
        parts = {"site": site} if site else {}
        body = _typed_body(template, now)
        data = _classic_data(_classic_get(http, root, headers, cookies, verify, template, body=body, **parts))
    except PollError as exc:
        propagate_throttle(exc)
        return [Record(dataset, source, state="failed", error_class=exc.error_class, scope=scope)]
    if template in DPI_READS:
        data = _detail_rows(data)
    elif body is not None:
        data = [row for row in data if row != {}]
    if not data:
        return _empty_observation(dataset, site=site)

    records = []
    for index, item in enumerate(data):
        if site:
            keys = ("_id", "mac", "name") if dataset in (DEVICE, CLIENT) else ("_id", "id", "name")
            identity = f"{site}:{source_id(item, index, *keys)}"
            item_scope = scope
        else:
            identity = source_id(item, index, "_id", "id", "name")
            ref = _site_name(item)
            item_scope = {"site": ref} if ref else None
        if scope_allows(item_scope or {}, item_scope, payload=item):
            # Event logs, portal payments and archived speed tests are occurrence history.
            records.append(Record(
                dataset, identity, item, scope=item_scope,
                snapshot=dataset not in {
                    "stat_event", "stat_ips_event", "stat_payment", "stat_report_archive.speedtest",
                },
            ))
        else:
            records.append(Record(dataset, identity, state="failed", error_class="invalid_response", scope=item_scope))
    return records


def _pages(http, base, headers, verify, template, **parts):
    """Read every page ``totalCount`` names.

    An empty page ends the list. A page whose ids repeat the previous page is a
    stuck walk, and that list fails instead of spinning.
    """
    items, offset, previous = [], 0, None
    while True:
        page = _api_get(http, base, headers, verify, template, params={"offset": offset, "limit": PAGE_LIMIT}, **parts)
        data, total = page.get("data") if isinstance(page, dict) else None, page.get("totalCount") if isinstance(page, dict) else None
        if not isinstance(data, list) or isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise PollError("invalid_response")
        if any(not isinstance(item, dict) for item in data):
            raise PollError("invalid_response")
        identities = tuple(item.get("id") for item in data)
        if data and identities == previous:
            raise PollError("invalid_response")
        previous = identities
        items.extend(data)
        offset += len(data)
        if not data or offset >= total:
            return items


def _api_get(http, base, headers, verify, template, params=None, **parts):
    if template not in API_ENDPOINTS:
        raise PollError("refused_path")
    path = template.format(**{key: segment(value, UUID) for key, value in parts.items()})
    response = http.request("GET", base + path, headers=headers, params=params, verify=verify)
    if response.status_code != 200:
        raise status_error(response)
    body = response.json()
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    return body


def _typed_body(template, now):
    """JSON body for a typed read, or None when the route stays a bare GET."""
    if template in DPI_READS:
        return dict(DPI_BODY)
    marker = "/stat/report/"
    if marker not in template or template.endswith(".speedtest"):
        return None
    period, _, scope = template.rsplit("/", 1)[-1].partition(".")
    span = REPORT_SPAN_MS.get(period)
    if scope not in REPORT_SERIES_SCOPES or span is None or now is None:
        return None
    end = int(now.timestamp() * 1000)
    if period in REPORT_HOUR_ALIGNED:
        end -= end % _HOUR_MS
    return {"attrs": list(REPORT_ATTRS), "start": end - span, "end": end}


def _detail_rows(rows):
    """Flatten a DPI table. Flat rows pass through. A ``by_app`` table becomes its rows.

    An empty object is not a detail row. The client table's ``mac`` stays on each
    row so the station identity is not dropped with the wrapper.
    """
    detailed = []
    for item in rows:
        if not isinstance(item, dict) or not item:
            continue
        nested = item.get("by_app")
        if isinstance(nested, list):
            mac = item.get("mac")
            for entry in nested:
                if not isinstance(entry, dict) or not entry:
                    continue
                row = dict(entry)
                if mac not in (None, "") and "mac" not in row:
                    row["mac"] = mac
                detailed.append(row)
            continue
        detailed.append(item)
    return detailed


def _classic_get(http, root, headers, cookies, verify, template, body=None, **parts):
    if template not in CLASSIC_ENDPOINTS:
        raise PollError("refused_path")
    path = template.format(**{key: segment(value, SITE_REF) for key, value in parts.items()})
    kwargs = {"headers": headers, "cookies": cookies, "verify": verify}
    method = "GET"
    if body is not None:
        method = "POST"
        kwargs["json"] = body
    response = http.request(method, root + path, **kwargs)
    if response.status_code != 200:
        raise status_error(response)
    body = response.json()
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    return body


def _empty_observation(dataset, *, site):
    """One settled empty read. Controller scope has no site segment."""
    scope = {"site": site} if site else None
    source = site or "controller"
    return [Record(dataset, source, {"data": []}, scope=scope, empty=True)]


def _classic_data(payload):
    meta, data = payload.get("meta"), payload.get("data")
    if not isinstance(meta, dict) or meta.get("rc") != "ok":
        raise PollError("invalid_response")
    if isinstance(data, list) and all(isinstance(item, dict) for item in data):
        return data
    if isinstance(data, dict):
        return [data]
    raise PollError("invalid_response")


def _site_name(item):
    """Classic site name when the object carries one. Display text that is not a path segment is omitted."""
    if not isinstance(item, dict):
        return None
    try:
        return segment(item.get("name"), SITE_REF)
    except PollError:
        return None


def _dataset(template):
    return template.replace("/api/s/{site}/", "").replace("/api/", "").replace("/", "_")


DISCOVERY_READ = (CLASSIC_BASE[0], SITE)
CLASSIC_SITE_READS = (
    (CLASSIC_BASE[1], DEVICE),
    (CLASSIC_BASE[2], CLIENT),
    *((path, _dataset(path)) for path in CLASSIC_SURFACE + CLASSIC_READS if "{site}" in path),
)
CLASSIC_CONTROLLER_READS = (
    DISCOVERY_READ,
    *tuple((path, _dataset(path)) for path in CLASSIC_READS if "{site}" not in path),
)
EMPTY_MARKERS = {dataset: empty_dataset(dataset) for _, dataset in CLASSIC_SITE_READS + CLASSIC_CONTROLLER_READS}
DATASETS = frozenset({SITE, DEVICE_DETAIL, DEVICE_STATISTICS, *EMPTY_MARKERS})
