"""The Websites watched list.

The live list is the ``sites`` array on that integration's ``collector_integration.settings``
document, one row per integration. This file is only the seed: the six sites the repo used
to probe, so a deployment that has not stored a list yet keeps those six. The names stay in
JSON. The issuer check scans application Python for a hosted name, and these targets are data.
"""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

_SEED = json.loads(Path(__file__).with_name("website_sites.json").read_text())
_HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
MAX_SITES = 200


class SiteError(ValueError):
    pass


def seed_rows():
    """The six sites, in probe order. Each row is a new dict."""
    return [dict(row) for row in _SEED]


def seed_targets():
    """``(slug, host, url)`` for the seed, which is what the poller used to load from hosts.json."""
    return tuple((row["slug"], row["host"], row["url"]) for row in _SEED)


def rows_from_document(document):
    """The stored list, or the seed when this integration has not stored one yet."""
    if not isinstance(document, dict) or "sites" not in document:
        return seed_rows()
    return _rows(document["sites"])


def probe_targets(settings):
    """What this cycle probes. A stored list, including an empty one, is the whole answer."""
    if isinstance(settings, dict) and "sites" in settings:
        return tuple((row["slug"], row["host"], row["url"]) for row in _rows(settings["sites"]))
    return seed_targets()


def add_site(rows, *, name, host, url):
    name = _name(name)
    host = _host(host)
    url = _url(url, host)
    slug = _slug(host)
    if any(row["host"] == host or row["slug"] == slug for row in rows):
        raise SiteError("That host is already watched.")
    if len(rows) >= MAX_SITES:
        raise SiteError("The watched list is full.")
    return [*rows, {"slug": slug, "name": name, "host": host, "url": url}]


def remove_site(rows, slug):
    kept = [row for row in rows if row["slug"] != slug]
    if len(kept) == len(rows):
        raise SiteError("That site is not on the watched list.")
    return kept


def restore_site(rows, site, position):
    if any(row["host"] == site["host"] or row["slug"] == site["slug"] for row in rows):
        raise SiteError("That host is already watched.")
    if len(rows) >= MAX_SITES:
        raise SiteError("The watched list is full.")
    return [*rows[:position], site, *rows[position:]]


def _rows(raw):
    if not isinstance(raw, list):
        raise SiteError("Watched sites are not a list.")
    rows = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise SiteError("A watched site is incomplete.")
        slug, name, host, url = (item.get(key) for key in ("slug", "name", "host", "url"))
        if not all(isinstance(value, str) and value.strip() for value in (slug, name, host, url)):
            raise SiteError("A watched site is incomplete.")
        if slug in seen or host in seen:
            raise SiteError("A watched site is duplicated.")
        seen.add(slug)
        seen.add(host)
        rows.append({"slug": slug, "name": name, "host": host, "url": url})
    return rows


def _name(value):
    name = " ".join(str(value or "").split())
    if not name or len(name) > 120:
        raise SiteError("Enter a display name.")
    return name


def _host(value):
    host = str(value or "").strip().lower().rstrip(".")
    if not _HOST.fullmatch(host):
        raise SiteError("Enter a public hostname.")
    return host


def _url(value, host):
    parts = urlsplit(str(value or "").strip())
    if (
        parts.scheme != "https" or not parts.hostname or parts.username or parts.password
        or parts.fragment or parts.hostname.lower().rstrip(".") != host
    ):
        raise SiteError("Enter an https URL for that host.")
    path = parts.path or ""
    query = f"?{parts.query}" if parts.query else ""
    return f"https://{host}{path}{query}"


def _slug(host):
    bare = host[4:] if host.startswith("www.") else host
    return bare.replace(".", "-")
