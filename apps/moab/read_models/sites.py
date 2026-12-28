"""Display names for the collector's website slugs.

The seed names are the original six. A deployment that has stored a watched list uses that
list, so a site added in Configure is the name the board shows.
"""
import json
from dataclasses import dataclass

from django.conf import settings

CADENCE_SECONDS = 300
LEVELS = ("dns", "tls", "http", "app")


@dataclass(frozen=True)
class Site:
    slug: str
    name: str


def _as_sites(rows):
    return tuple(Site(slug=row["slug"], name=row["name"]) for row in rows)


def seed_sites():
    from apps.commondata.collector.website_sites import seed_rows

    return _as_sites(seed_rows())


SITES = seed_sites()


def watched_sites():
    """The board's list: the stored sites, or the seed when the integration has not stored one."""
    from django.db import connections

    from apps.commondata.collector.website_sites import rows_from_document

    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT settings FROM public.collector_integration WHERE integration_key = 'websites'",
        )
        row = cursor.fetchone()
    if row is None:
        return SITES
    document = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    if not isinstance(document, dict) or "sites" not in document:
        return SITES
    return _as_sites(rows_from_document(document))
