"""The kernel tier's seam. Other local apps import only this module of any app (enforced by `lint-imports`).

Scaffold: placeholder for the kernel tier (central identity / RBAC / SSO, the CRM location registry, the
notification substrate; design record jstem-devops #53 and #25). Nothing of those exists yet.
Imports no other local app.

Logo color math and the per-tenant logo rows live here. Which tenant is the deployment's is a console decision.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.core.logo_color import (
    GRAY_MESSAGE,
    LOGO_MESSAGE,
    MAX_BYTES,
    LogoImageError,
    NoUsableColor,
    derive,
    extract_primary,
    theme_css,
    theme_label,
)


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


def logo_theme_for(tenant):
    """The tenant's generated accent family, or None. Does not choose the deployment tenant."""
    if tenant is None:
        return None
    from apps.core.models import LogoTheme

    row = LogoTheme.objects.filter(tenant=tenant).first()
    if row is None:
        return None
    return {"primary": row.primary, "light": row.light, "dark": row.dark}


def tenant_logo_stamp(tenant):
    """When this tenant's saved PNG last changed, or None when the company record has no logo."""
    if tenant is None:
        return None
    from apps.core.models import TenantLogo

    row = TenantLogo.objects.filter(tenant=tenant).only("updated_at").first()
    if row is None:
        return None
    return row.updated_at


def tenant_logo_bytes(tenant):
    """This tenant's saved PNG, or None."""
    if tenant is None:
        return None
    from apps.core.models import TenantLogo

    row = TenantLogo.objects.filter(tenant=tenant).first()
    if row is None:
        return None
    content = bytes(row.content)
    return content or None


def save_generated_logo(tenant, primary, light, dark, png=None):
    """Replace the tenant's generated theme. A PNG, when given, is stored with that theme.

    A primary-only update changes the theme of a logo that is already saved. It does not create a theme
    for a company that has no logo row.
    """
    from django.conf import settings
    from django.db import transaction

    from apps.core.models import LogoTheme, TenantLogo

    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        if png is None and TenantLogo.objects.select_for_update().filter(tenant=tenant).first() is None:
            raise LogoImageError("Upload a logo before saving its theme.")
        LogoTheme.objects.update_or_create(
            tenant=tenant,
            defaults={"primary": primary, "light": light, "dark": dark},
        )
        if png is not None:
            TenantLogo.objects.update_or_create(tenant=tenant, defaults={"content": bytes(png)})


def remove_generated_logo(tenant):
    """Drop the generated theme and the stored logo. Neither row is an identity record."""
    from django.conf import settings
    from django.db import transaction

    from apps.core.models import LogoTheme, TenantLogo

    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        LogoTheme.objects.filter(tenant=tenant).delete()
        TenantLogo.objects.filter(tenant=tenant).delete()
