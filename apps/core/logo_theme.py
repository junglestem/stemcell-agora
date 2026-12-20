"""The one generated theme for the deployment's tenant: derived tokens plus the picked primary."""
from apps.tenancy import services as tenancy

from .logo_color import GRAY_MESSAGE, LOGO_MESSAGE, derive, extract_primary
from .models import LogoTheme


def theme_label(tenant):
    return f"{tenant.name} Logo"


def deployment_style():
    """CSS and the Settings label for the deployment tenant, or empty when it has no generated theme."""
    tenant = tenancy.deployment_tenant()
    row = LogoTheme.objects.filter(tenant=tenant).first() if tenant is not None else None
    if row is None:
        return "", ""
    return _css(row), theme_label(tenant)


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


def _css(row):
    from .logo_color import theme_css
    return theme_css(row.light, row.dark)
