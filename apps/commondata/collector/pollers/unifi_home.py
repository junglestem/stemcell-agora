"""Read-only UniFi Home poll. An API key uses the integration API; otherwise a local admin signs in.

The classic surface includes the reads Moab allowed but did not stage. Account and secret paths in
``WITHHELD`` are never requested. A failure of one extra classic dataset does not drop the base reads.
Wi-Fi passphrases and similar keys are redacted when the fact is staged. Session cookies are kept
for the persistence guard and are not staged.
"""
from apps.commondata.collector.errors import NotConfigured, PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.stage import Outcome, Record

from apps.commondata.collector.scope import scope_values

from .common import base_url, require_setting, segment, source_id, tls_verify

API_ROOT = "/proxy/network/integration"
LOGIN_PATH = "/api/login"
LOGOUT_PATH = "/logout"
PAGE_LIMIT = 200
MAX_PAGES = 50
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
UNSTAGED_READS = (
    "/api/stat/sites",
    "/api/s/{site}/stat/device-basic", "/api/s/{site}/stat/alluser", "/api/s/{site}/stat/guest", "/api/s/{site}/list/user",
    "/api/s/{site}/stat/session", "/api/s/{site}/stat/authorization", "/api/s/{site}/stat/event", "/api/s/{site}/list/alarm",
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
    "/api/s/{site}/list/extension", "/api/s/{site}/rest/usergroup",
    "/api/s/{site}/stat/voucher", "/api/s/{site}/stat/payment",
    "/api/s/{site}/stat/fwupdate/latest-version",
)
WITHHELD = {
    "/api/s/{site}/rest/account": "RADIUS user accounts, with their passwords",
    "/api/s/{site}/rest/hotspotop": "hotspot operator accounts, with their passwords",
    "/api/s/{site}/rest/radiusprofile": "RADIUS server profiles, with their shared secrets",
    "/api/s/{site}/get/setting": "every site setting, which includes the management, VPN and Wi-Fi secrets",
    "/api/stat/admin": "the controller's administrator accounts and their email addresses",
    "/api/s/{site}/self": "the signed-in administrator's own account",
}
CLASSIC_ENDPOINTS = CLASSIC_BASE + CLASSIC_SURFACE + UNSTAGED_READS


def expected_datasets(settings, credentials):
    if has_api_key(credentials):
        return (SITE, DEVICE, CLIENT, DEVICE_DETAIL, DEVICE_STATISTICS)
    return (SITE, DEVICE, CLIENT, *map(_dataset, CLASSIC_SURFACE + UNSTAGED_READS))


def has_api_key(credentials):
    return bool(str((credentials or {}).get(API_KEY) or "").strip())


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, target_scope=None):
    sites = scope_values(target_scope, "site")
    if not sites:
        raise NotConfigured()
    root = base_url(require_setting(settings, "UNIFI_HOME_URL"))
    verify = tls_verify(settings, "UNIFI_HOME_CA_FILE", "UNIFI_HOME_VERIFY_TLS")
    username = str((credentials or {}).get("UNIFI_HOME_USERNAME") or "").strip()
    password = str((credentials or {}).get("UNIFI_HOME_PASSWORD") or "")
    if has_api_key(credentials):
        return _api_key(http, root, credentials[API_KEY].strip(), verify, sites)
    if not username or not password.strip():
        raise NotConfigured()
    return _classic(http, root, username, password, verify, sites)


def _api_key(http, root, api_key, verify, sites):
    headers = {"X-API-Key": api_key, "Accept": "application/json"}
    base = root + API_ROOT
    records = []
    for site in _pages(http, base, headers, verify, "/v1/sites"):
        site_id = segment(site.get("id"), UUID)
        if site_id not in sites and str(site.get("name") or "") not in sites:
            continue
        scope = {"site": site_id}
        records.append(Record(SITE, site_id, site, scope=scope))
        for device in _pages(http, base, headers, verify, "/v1/sites/{site}/devices", site=site_id):
            device_id = segment(device.get("id"), UUID)
            records.append(Record(DEVICE, f"{site_id}:{device_id}", device, scope=scope))
            detail = _api_get(http, base, headers, verify, "/v1/sites/{site}/devices/{device}", site=site_id, device=device_id)
            records.append(Record(DEVICE_DETAIL, f"{site_id}:{device_id}", detail, scope=scope))
            if str(device.get("state") or "").lower() == "online":
                latest = _api_get(
                    http, base, headers, verify, "/v1/sites/{site}/devices/{device}/statistics/latest", site=site_id, device=device_id,
                )
                records.append(Record(DEVICE_STATISTICS, f"{site_id}:{device_id}", latest, scope=scope))
        for index, client in enumerate(_pages(http, base, headers, verify, "/v1/sites/{site}/clients", site=site_id)):
            records.append(Record(CLIENT, f"{site_id}:{source_id(client, index, 'id', 'mac')}", client, scope=scope))
    return Outcome(records)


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


def _in_scope(item, allowed):
    if not isinstance(item, dict):
        return False
    return any(str(item.get(key) or "") in allowed for key in ("name", "desc", "_id", "id"))


def _classic(http, root, username, password, verify, allowed):
    response = http.request(
        "POST", root + LOGIN_PATH, json={"username": username, "password": password},
        headers={"Accept": "application/json"}, verify=verify,
    )
    if response.status_code != 200:
        raise status_error(response)
    if not response.cookies:
        raise PollError("invalid_response")
    cookies = response.cookies
    headers = {"Accept": "application/json"}
    try:
        listed = _classic_data(_classic_get(http, root, headers, cookies, verify, "/api/self/sites"))
        records = []
        for template in UNSTAGED_READS:
            if "{site}" in template:
                continue
            dataset = _dataset(template)
            try:
                payload = _classic_get(http, root, headers, cookies, verify, template)
                for index, item in enumerate(_classic_data(payload)):
                    if not _in_scope(item, allowed):
                        continue
                    ref = str(item.get("name") or item.get("desc") or "")
                    records.append(Record(
                        dataset, source_id(item, index, "_id", "id", "name"), item, scope={"site": ref or allowed[0]},
                    ))
            except PollError as exc:
                propagate_throttle(exc)
                records.append(Record(dataset, "controller", state="failed", error_class=exc.error_class, scope={"site": allowed[0]}))
        for site in listed:
            if not isinstance(site, dict):
                raise PollError("invalid_response")
            ref = segment(site.get("name"), SITE_REF)
            if ref not in allowed and str(site.get("desc") or "") not in allowed:
                continue
            scope = {"site": ref}
            records.append(Record(SITE, ref, site, scope=scope))
            devices = _classic_data(_classic_get(http, root, headers, cookies, verify, "/api/s/{site}/stat/device", site=ref))
            clients = _classic_data(_classic_get(http, root, headers, cookies, verify, "/api/s/{site}/stat/sta", site=ref))
            for index, item in enumerate(devices):
                records.append(Record(DEVICE, f"{ref}:{source_id(item, index, '_id', 'mac', 'name')}", item, scope=scope))
            for index, item in enumerate(clients):
                records.append(Record(CLIENT, f"{ref}:{source_id(item, index, '_id', 'mac', 'name')}", item, scope=scope))
            for template in CLASSIC_SURFACE + tuple(path for path in UNSTAGED_READS if "{site}" in path):
                dataset = _dataset(template)
                try:
                    payload = _classic_get(http, root, headers, cookies, verify, template, site=ref)
                    for index, item in enumerate(_classic_data(payload)):
                        records.append(Record(dataset, f"{ref}:{source_id(item, index, '_id', 'id', 'name')}", item, scope=scope))
                except PollError as exc:
                    propagate_throttle(exc)
                    records.append(Record(dataset, ref, state="failed", error_class=exc.error_class, scope=scope))
        return Outcome(records, secrets=_cookie_secrets(cookies))
    finally:
        try:
            http.request("POST", root + LOGOUT_PATH, cookies=cookies, verify=verify, timeout=(5, 10))
        except PollError:
            pass


def _pages(http, base, headers, verify, template, **parts):
    items, offset = [], 0
    for _ in range(MAX_PAGES):
        page = _api_get(http, base, headers, verify, template, params={"offset": offset, "limit": PAGE_LIMIT}, **parts)
        data, total = page.get("data") if isinstance(page, dict) else None, page.get("totalCount") if isinstance(page, dict) else None
        if not isinstance(data, list) or isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise PollError("invalid_response")
        if any(not isinstance(item, dict) for item in data):
            raise PollError("invalid_response")
        items.extend(data)
        offset += len(data)
        if not data or offset >= total:
            return items
    raise PollError("invalid_response")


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


def _classic_get(http, root, headers, cookies, verify, template, **parts):
    if template in WITHHELD or template not in CLASSIC_ENDPOINTS:
        raise PollError("refused_path")
    path = template.format(**{key: segment(value, SITE_REF) for key, value in parts.items()})
    response = http.request("GET", root + path, headers=headers, cookies=cookies, verify=verify)
    if response.status_code != 200:
        raise status_error(response)
    body = response.json()
    if not isinstance(body, dict):
        raise PollError("invalid_response")
    return body


def _classic_data(payload):
    meta, data = payload.get("meta"), payload.get("data")
    if not isinstance(meta, dict) or meta.get("rc") != "ok":
        raise PollError("invalid_response")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    raise PollError("invalid_response")


def _dataset(template):
    return template.replace("/api/s/{site}/", "").replace("/api/", "").replace("/", "_")


DATASETS = frozenset(
    {_dataset(path) for path in CLASSIC_SURFACE + UNSTAGED_READS}
    | {"site", "device", "client", "device_detail", "device_statistics"}
)
