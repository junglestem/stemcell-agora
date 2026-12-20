"""The one generated theme for the deployment's tenant.

Color math and the stored rows are reached through apps.core.services. This module stays outside the kernel
because it is the one that reads the deployment tenant.
"""
from apps.core import services as core
from apps.tenancy import services as tenancy

MAX_BYTES = core.MAX_BYTES
LogoImageError = core.LogoImageError
NoUsableColor = core.NoUsableColor


def theme_label(tenant):
    return core.theme_label(tenant.name)


def deployment_style():
    """CSS and the Settings label for the deployment tenant, or empty when it has no generated theme."""
    tenant = tenancy.deployment_tenant()
    row = core.logo_theme_for(tenant)
    if row is None:
        return "", ""
    return core.theme_css(row["light"], row["dark"]), theme_label(tenant)


def deployment_has_logo_theme():
    tenant = tenancy.deployment_tenant()
    return core.logo_theme_for(tenant) is not None


def preview_file(data):
    """Tokens for an upload. Nothing is written."""
    return core.derive(core.extract_primary(data), empty_message=core.LOGO_MESSAGE)


def preview_primary(primary):
    """Re-derive from an adjusted primary. Nothing is written."""
    return core.derive(primary, empty_message=core.GRAY_MESSAGE)


def save_primary(tenant, primary, png=None):
    """Replace the tenant's one generated theme. When `png` is the accepted logo, store that file with it."""
    if png is not None:
        core.extract_primary(png)
    derived = core.derive(primary, empty_message=core.GRAY_MESSAGE)
    core.save_generated_logo(tenant, derived["primary_hex"], derived["light"], derived["dark"], png)
    return derived


def remove(tenant):
    core.remove_generated_logo(tenant)


def set_theme(tenant, theme_id):
    """The company-record choice. The registry decides what this tenant is offered."""
    return core.set_tenant_theme(tenant, theme_id)


def choices(tenant):
    return core.theme_choices(tenant)


def saved(tenant):
    return core.logo_theme_for(tenant)


def stored_file(tenant):
    """This tenant's saved PNG, or None. Preview does not reach this row."""
    return core.tenant_logo_bytes(tenant)
