"""The one generated theme for the deployment's tenant: derived tokens plus the picked primary.

The color math stays in apps.core. This module is outside the kernel because it reads the deployment tenant.
"""
from apps.core.logo_color import GRAY_MESSAGE, LOGO_MESSAGE, derive, extract_primary, theme_css, theme_label as label_for
from apps.core.models import LogoTheme
from apps.tenancy import services as tenancy


def theme_label(tenant):
    return label_for(tenant.name)


def deployment_style():
    """CSS and the Settings label for the deployment tenant, or empty when it has no generated theme."""
    tenant = tenancy.deployment_tenant()
    row = LogoTheme.objects.filter(tenant=tenant).first() if tenant is not None else None
    if row is None:
        return "", ""
    return theme_css(row.light, row.dark), theme_label(tenant)


def deployment_has_logo_theme():
    tenant = tenancy.deployment_tenant()
    return tenant is not None and LogoTheme.objects.filter(tenant=tenant).exists()


def preview_file(data):
    """Tokens for an upload. Nothing is written."""
    return derive(extract_primary(data), empty_message=LOGO_MESSAGE)


def preview_primary(primary):
    """Re-derive from an adjusted primary. Nothing is written."""
    return derive(primary, empty_message=GRAY_MESSAGE)


def save_primary(tenant, primary):
    """Replace the tenant's one generated theme with a fresh derivation of `primary`."""
    derived = derive(primary, empty_message=GRAY_MESSAGE)
    LogoTheme.objects.update_or_create(
        tenant=tenant,
        defaults={"primary": derived["primary_hex"], "light": derived["light"], "dark": derived["dark"]},
    )
    return derived


def remove(tenant):
    LogoTheme.objects.filter(tenant=tenant).delete()


def saved(tenant):
    return LogoTheme.objects.filter(tenant=tenant).first()
