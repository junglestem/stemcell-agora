"""The kernel tier's seam. Other local apps import only this module of any app (enforced by `lint-imports`).

Scaffold: placeholder for the kernel tier (central identity / RBAC / SSO, the CRM location registry, the
notification substrate; design record jstem-devops #53 and #25). Nothing of those exists yet.
Imports no other local app.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone


def utcnow() -> datetime:
    """The current instant, timezone-aware UTC. Times are stored and computed in UTC."""
    return timezone.now()


def zone_of(name: str | None) -> ZoneInfo:
    """The viewer's IANA time zone, or UTC when none was given or the name is not one: no deployment zone is assumed.
    A zone only decides how an instant is displayed (suite standard, Dec 5, 2026: UTC stored, local per viewer)."""
    try:
        if name and isinstance(name, str) and len(name) <= 64:
            return ZoneInfo(name)
    except (ValueError, OSError, KeyError):  # ZoneInfoNotFoundError is a KeyError; a malformed key is a ValueError
        pass
    return ZoneInfo("UTC")
