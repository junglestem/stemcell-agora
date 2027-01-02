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
    analyze_logo,
    analyze_plate,
    derive,
    derive_logo,
    derive_supplied_logo,
    extract_primary,
    plate_choice,
    plate_css,
    PLATES,
    sidebar_contrast,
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


def uses_default_theme(request):
    """Sign-in, password setup and recovery, and public intake use the default theme."""
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", "") or ""
    app = getattr(match, "app_name", "")
    if app == "accounts":
        return name in {"login", "reset_request", "set_password"}
    return app == "intake" and not name.startswith("admin")


def resolve_tenant_theme(tenant):
    """The stored theme this tenant actually renders, after the registry and the logo fallback.

    The same answer for the main UI and for Analytics. `logo` means the jungleSTEM theme with the
    generated accent family; `present_theme` turns that into the attributes on `<html>`.
    """
    from apps.core import themes

    if tenant is None:
        return themes.FALLBACK
    return themes.resolve(getattr(tenant, "theme", ""), slug=tenant.slug, logo_available=logo_theme_for(tenant) is not None)


def present_theme(choice):
    """`(data-palette value, whether the logo accent overlay is on)`."""
    from apps.core import themes

    return themes.present(choice)


def set_tenant_theme(tenant, theme_id):
    """Store a theme the registry offers this tenant. jungleSTEM is always one of them."""
    from apps.core import themes

    offered = themes.offer_ids(tenant.slug, logo_available=logo_theme_for(tenant) is not None)
    if theme_id not in offered:
        raise themes.ThemeError("That theme is not offered.")
    if tenant.theme != theme_id:
        tenant.theme = theme_id
        tenant.save(update_fields=["theme"])
    return theme_id


def theme_choices(tenant):
    """The owner's picker: id, label, and which one is selected. Labels only."""
    from apps.core import themes

    if tenant is None:
        return [{"id": themes.FALLBACK, "label": themes.CATALOG[themes.FALLBACK], "selected": True}]
    logo = logo_theme_for(tenant) is not None
    selected = resolve_tenant_theme(tenant)
    labels = {themes.LOGO: theme_label(tenant.name)}
    return [
        {
            "id": theme_id,
            "label": labels.get(theme_id) or themes.CATALOG[theme_id],
            "selected": theme_id == selected,
        }
        for theme_id in themes.offer_ids(tenant.slug, logo_available=logo)
    ]


def tenant_logo_stamp(tenant):
    """When this tenant's saved PNG last changed, or None when the company record has no logo."""
    if tenant is None:
        return None
    from apps.core.models import TenantLogo

    row = TenantLogo.objects.filter(tenant=tenant).only("updated_at").first()
    if row is None:
        return None
    return row.updated_at


def tenant_logo_bytes(tenant, mode=None):
    """This tenant's saved PNG, or None."""
    if tenant is None:
        return None
    from apps.core.models import TenantLogo

    row = TenantLogo.objects.filter(tenant=tenant).first()
    if row is None:
        return None
    content = {"light": row.content, "dark": row.dark_content}.get(mode, row.content or row.dark_content)
    return bytes(content) or None


def save_generated_logo(tenant, primary, light, dark, png=None):
    """Store a palette that `derive_logo` already produced, and the PNG when one is given.

    A call without a PNG updates the theme of a logo that is already saved. It does not create a theme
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

    from apps.core import themes

    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        LogoTheme.objects.filter(tenant=tenant).delete()
        TenantLogo.objects.filter(tenant=tenant).delete()
        # The logo entry is a palette of jungleSTEM. Without the file, that choice is the stock palette.
        if getattr(tenant, "theme", "") == themes.LOGO:
            tenant.theme = themes.FALLBACK
            tenant.save(update_fields=["theme"])


def tenant_logo_slots(tenant):
    """Version and occupied slots without loading the uploaded PNGs into the shell."""
    from django.db.models import BooleanField, Case, Value, When

    from apps.core.models import TenantLogo

    row = TenantLogo.objects.filter(tenant=tenant).annotate(
        has_light=Case(When(content=b"", then=Value(False)), default=Value(True), output_field=BooleanField()),
        has_dark=Case(When(dark_content=b"", then=Value(False)), default=Value(True), output_field=BooleanField()),
    ).values_list("updated_at", "has_light", "has_dark").first()
    if row is None:
        return {}
    stamp, light, dark = row
    return {mode: stamp for mode, present in (("light", light), ("dark", dark)) if present}


def _slot_bytes(value):
    return bytes(value or b"")


def save_logo_slots(tenant, changes):
    """Write the provided slots together and derive the palette from those files."""
    from django.conf import settings
    from django.db import transaction

    from apps.core.models import LogoTheme, TenantLogo

    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        # Lock the parent so concurrent writes also serialize when no logo row exists yet.
        type(tenant).objects.select_for_update().get(pk=tenant.pk)
        row, _ = TenantLogo.objects.get_or_create(tenant=tenant)
        for mode, data in changes.items():
            setattr(row, "content" if mode == "light" else "dark_content", data)
        light, dark = _slot_bytes(row.content), _slot_bytes(row.dark_content)
        occupied = {mode for mode, data in (("light", light), ("dark", dark)) if data}
        if not occupied:
            remove_generated_logo(tenant)
        else:
            row.save(update_fields=["content", "dark_content", "updated_at"])
            existing = LogoTheme.objects.filter(tenant=tenant).first()
            plate = plate_choice(existing.light) if existing is not None else None
            try:
                derived = derive_supplied_logo(light, dark, plate)
            except NoUsableColor:
                # Neutral artwork can stay. It does not keep a hand-tuned or stale palette.
                if existing is not None:
                    existing.delete()
            else:
                LogoTheme.objects.update_or_create(tenant=tenant, defaults={
                    "primary": derived["primary_hex"], "light": derived["light"], "dark": derived["dark"],
                })
    return occupied
