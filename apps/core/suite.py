"""The suite registry and the icon bar (standard filed on jstem-devops #53; ported from stemcell-moab apps/shell/suite.py, #131).

One source feeds both consumers. The deployment's registry is the document served at `/.well-known/stemcell-suite.json` (stemcell-browser-plugin
docs/contract.md, v1, section 3), and the app's icon bar reads adoption state from that same list: an app is "adopted" when the registry has an
entry for its id. Agora serves its own registry, so Agora is always in it.

Configuration is env only: `STEMCELL_SUITE_DEPLOYMENT` (the display name) and `STEMCELL_SUITE_APPS` (a JSON list of `{"id", "name"?, "origin"?, "path"?}`).
Invalid entries are skipped, as the contract says the extension does with its own, and the skip is logged; a bad value never takes the page down.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings

log = logging.getLogger(__name__)

SCHEMA = 1
SELF_ID = "agora"  # this app: always adopted, and the current tile
PRODUCT_PAGE = "https://junglestem.com/{id}/"  # the not-adopted tile's destination: the product page, slug = app id


@dataclass(frozen=True)
class Tile:
    """One of the four fixed icon-bar slots. `icon` is a static path; `on_dark` marks a mark drawn in cream for a dark menu (the live Solutions menu),
    which shell.css re-inks on the light theme."""
    id: str
    name: str
    icon: str
    on_dark: bool = False


# Fixed order in every suite app, never changes (muscle memory): Agora, Moab, Canopy, Bazaar. PRISM is not in the bar. Marks are the live junglestem.com
# Solutions-menu icons (Moab's is its favicon.svg, the mesa; the same four files ship in Moab's static dir).
BAR = (
    Tile("agora", "Agora", "core/img/suite-agora.png", on_dark=True),
    Tile("moab", "Moab", "core/img/suite-moab.svg"),
    Tile("canopy", "Canopy", "core/img/suite-canopy.svg"),
    Tile("bazaar", "Bazaar", "core/img/suite-bazaar.png", on_dark=True),
)


# Entries are validated the way the extension validates them (stemcell-browser-plugin extension/src/lib/registry.js, match.js, origins.js), so the bar and the
# extension agree on which entries are launchable: an entry the extension would drop is dropped here, and two entries that name the same (origin, path) after
# canonicalising are one app (the first wins; the extension skips the later one as a duplicate).
APP_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SCHEME_RE = re.compile(r"[a-z][a-z0-9+.-]*://", re.I)
HOST_RE = re.compile(r"[a-z0-9.-]+")
LOCAL_HOSTS = {"localhost", "127.0.0.1"}  # the only hosts that may be plain http, as the extension's normalizeDeploymentOrigin allows
PATH_ENCODE = re.compile(r'[\x00-\x20"<>`{}\x7f-\U0010ffff]')  # the URL path percent-encode set (what `new URL(path).pathname` does to a path)


def _wellformed(text: str) -> bool:
    """False for a string holding a lone surrogate (a JSON `\\ud800` escape, or a stray byte in the environment): it cannot be UTF-8 encoded, so it must never
    reach a response. Such a value is rejected (path, origin) or cleaned (name) at the entry parser."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean(text: str) -> str:
    return text.encode("utf-8", "ignore").decode("utf-8")


def _origin(value, *, any_http: bool = False) -> str | None:
    """A deployment origin as the extension normalises it (`normalizeDeploymentOrigin`): `https://host[:port]` (http only for localhost and 127.0.0.1), a bare
    `host` meaning https, any path or query dropped; None for credentials, wildcards, other schemes or anything that does not parse (never raises). `any_http`
    lifts the localhost-only rule on plain http: it is for this deployment's own request origin, which is whatever the server was reached at, never for config."""
    if not isinstance(value, str) or not _wellformed(value):
        return None
    text = value.strip()
    if not text or "*" in text or "\\" in text:
        return None
    if not SCHEME_RE.match(text):
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port  # raises ValueError for a non-numeric or out-of-range port
        host = parts.hostname
    except ValueError:  # includes "Invalid IPv6 URL" from an unbalanced bracket
        return None
    if parts.username is not None or parts.password is not None or not host:
        return None
    try:
        host = host.encode("idna").decode("ascii") if not host.isascii() else host
    except UnicodeError:
        return None
    ipv6 = ":" in host
    if not ipv6 and not HOST_RE.fullmatch(host):
        return None
    if ipv6:
        try:
            host = ipaddress.IPv6Address(host).compressed
        except ValueError:
            return None
        host = f"[{host}]"
    if parts.scheme == "http" and host not in LOCAL_HOSTS and not any_http:
        return None
    if parts.scheme not in {"http", "https"}:
        return None
    default = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + (f":{port}" if port not in (None, default) else "")


def _path(value) -> str | None:
    """An app path as the extension normalises it (`normalizeAppPath`): root-relative, no `//` start, no `?`, `#` or backslash, dot segments resolved, always
    ending in a slash. None otherwise."""
    if not isinstance(value, str) or not _wellformed(value) or not value.startswith("/") or value.startswith("//") or re.search(r"[?#\\]", value):
        return None
    out = []
    segments = value.split("/")[1:]
    for i, seg in enumerate(segments):
        dots = seg.lower().replace("%2e", ".")
        if dots == ".":
            continue
        if dots == "..":
            if out:
                out.pop()
            continue
        out.append(PATH_ENCODE.sub(lambda m: "".join(f"%{b:02X}" for b in m.group().encode()), seg))
    path = "/" + "/".join(out)
    path = path if path.endswith("/") else path + "/"
    # Dot-segment removal can leave an empty first segment ("/.//x" resolves to "//x"). That is protocol-relative, not root-relative: the extension's own
    # check refuses a leading "//", and as a board href it would leave this origin. Refuse it too.
    return None if path.startswith("//") else path


def _entry(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    app_id = raw.get("id")
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id):
        return None
    path = _path(raw.get("path", "/"))
    if path is None:
        return None
    name = raw.get("name", app_id)  # a name with a lone surrogate is cleaned, not fatal
    name = _clean(name).strip()[:64] if isinstance(name, str) else ""
    entry = {"id": app_id, "name": name or app_id}
    if "origin" in raw:
        origin = _origin(raw["origin"])
        if origin is None:
            return None
        entry["origin"] = origin
    entry["path"] = path
    return entry


def _valid_entries() -> list[dict]:
    """The valid entries of STEMCELL_SUITE_APPS, in order (not yet de-duplicated). Garbage in the setting yields an empty list and a log line."""
    raw = (getattr(settings, "SUITE_APPS", "") or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("STEMCELL_SUITE_APPS is not valid JSON; no suite apps configured")
        return []
    if not isinstance(data, list):
        log.warning("STEMCELL_SUITE_APPS must be a JSON list; no suite apps configured")
        return []
    apps = []
    for item in data:
        entry = _entry(item)
        if entry is None:
            log.warning("STEMCELL_SUITE_APPS: skipping an invalid entry")
        else:
            apps.append(entry)
    return apps


def current_app(request) -> str:
    return "canopy" if getattr(request, "urlconf", None) == "apps.canopy.door" else SELF_ID


def door_id(request) -> str:
    """The door this request is being served on: agora, moab, or canopy.

    The suite bar's current tile uses `current_app` (Agora stays current on its own door). The tab icon uses this,
    because a Canopy or Moab page that shares the Agora layout must not wear Agora's favicon."""
    urlconf = getattr(request, "urlconf", None)
    if urlconf == "apps.canopy.door":
        return "canopy"
    if urlconf == "apps.moab.door":
        return "moab"
    return SELF_ID


# Tab icons, one per door, the same marks as the suite switcher (`BAR`). Agora's file is the 32px temple on the dark
# surface: the switcher asset is a white temple on transparency (`on_dark`) and disappears on a light browser tab.
# Canopy's is the tree SVG itself. Moab's shell does not use this layout; it links `shell/img/favicon.svg`, which is
# the same bytes as `suite-moab.svg`. A Moab request that does render this layout still gets the mesa, not the temple.
TAB_ICONS = {
    "agora": {"href": "core/img/favicon-32.png", "type": "image/png", "sizes": "32x32", "apple": "core/img/apple-touch-icon.png"},
    "moab": {"href": "core/img/suite-moab.svg", "type": "image/svg+xml", "sizes": "", "apple": ""},
    "canopy": {"href": "core/img/suite-canopy.svg", "type": "image/svg+xml", "sizes": "", "apple": ""},
}


def tab_icon(app_id: str) -> dict:
    return TAB_ICONS.get(app_id, TAB_ICONS[SELF_ID])


def own_origin(request) -> str:
    """This deployment's origin as the extension sees it, canonicalised exactly as a configured origin is (case, default port, trailing slash), so a registry entry
    that names the deployment's own origin compares equal to an entry that names none. "" if the request's host does not parse."""
    return _origin(f"{request.scheme}://{request.get_host()}", any_http=True) or ""


def _unique(entries: list[dict], deployment_origin: str) -> list[dict]:
    """Each (origin, path) once, the first entry winning (the extension skips a later duplicate). An entry with no origin is at `deployment_origin` (this
    deployment's own, from the request), so an explicit origin equal to it is the same app."""
    apps, seen = [], set()
    for entry in entries:
        key = (entry.get("origin", deployment_origin), entry["path"])
        if key in seen:
            log.warning("STEMCELL_SUITE_APPS: skipping a duplicate (origin, path)")
            continue
        seen.add(key)
        apps.append(entry)
    return apps


def registry(deployment_origin: str = "", *, anchor_agora: bool = False, current: str = SELF_ID) -> dict:
    """The document served at /.well-known/stemcell-suite.json (contract v1): the deployment's adopted apps. Agora is present whether or not it is configured.
    The synthesised Agora root goes first and takes part in the de-duplication like any entry, so a configured sibling at the same origin and path (this app's own
    place) is dropped rather than listed beside it."""
    entries = _valid_entries()
    if not any(a["id"] == SELF_ID for a in entries):
        agora = {"id": SELF_ID, "name": "Agora", "path": "/"}
        issuer_origin = _origin(settings.AGORA_ISSUER, any_http=True)
        if anchor_agora and deployment_origin and issuer_origin and deployment_origin != issuer_origin:
            agora["origin"] = issuer_origin
        entries.insert(0, agora)
    if current == "canopy":
        issuer_origin = _origin(settings.AGORA_ISSUER, any_http=True)
        for app in entries:
            if app["id"] == SELF_ID and issuer_origin:
                app.setdefault("origin", issuer_origin)
        entries = [{"id": current, "name": "Canopy", "path": "/"}] + [
            app for app in entries if app["id"] != current
        ]
    deployment = _clean((getattr(settings, "SUITE_DEPLOYMENT", "") or "").strip())[:64].strip() or "Agora"
    return {"schema": SCHEMA, "deployment": deployment, "apps": _unique(entries, deployment_origin)}


def icon_bar(deployment_origin: str = "", *, current: str = SELF_ID) -> list[dict]:
    """The bar's four tiles in their fixed order, each with its adoption state from the registry and its destination: an adopted app's registry URL, or a
    not-adopted app's page on junglestem.com. The first registry entry for an id wins (an id may be listed once per origin)."""
    adopted = {}
    for app in registry(deployment_origin, anchor_agora=True, current=current)["apps"]:
        adopted.setdefault(app["id"], app)
    tiles = []
    for tile in BAR:
        app = adopted.get(tile.id)
        tiles.append({
            "id": tile.id, "name": tile.name, "icon": tile.icon, "on_dark": tile.on_dark,
            "adopted": app is not None, "current": tile.id == current,
            "href": (app.get("origin", "") + app["path"]) if app else PRODUCT_PAGE.format(id=tile.id),
        })
    return tiles
