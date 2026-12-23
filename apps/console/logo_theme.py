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
    return core.derive_logo(data)


def save_logo(tenant, png=None, plate=None):
    """Store the palette the derivation algorithm produces for this tenant's logo.

    A posted color is not an input. A new file is derived before it is stored, so a file with no
    usable color leaves the saved logo and palette untouched.
    """
    if png is not None:
        derived = core.derive_logo(png, plate)
        core.save_generated_logo(tenant, derived["primary_hex"], derived["light"], derived["dark"], png)
    else:
        light = core.tenant_logo_bytes(tenant, "light")
        dark = core.tenant_logo_bytes(tenant, "dark")
        if light is None and dark is None:
            raise LogoImageError("Upload a logo before saving its theme.")
        if plate is None:
            row = saved(tenant)
            plate = core.plate_choice(row["light"]) if row else None
        derived = core.derive_supplied_logo(light or b"", dark or b"", plate)
        core.save_generated_logo(tenant, derived["primary_hex"], derived["light"], derived["dark"], None)
    return {**derived, "plate_css": core.plate_css(derived["light"], derived["dark"])}


def saved_contrast(tenant):
    png = stored_file(tenant)
    if png:
        try:
            return core.analyze_plate(png)
        except LogoImageError:
            return None
    return None


def saved_plate(row):
    return core.plate_choice(row["light"]) if row else "dark"


def remove(tenant):
    core.remove_generated_logo(tenant)


def set_theme(tenant, theme_id):
    """The company-record choice. The registry decides what this tenant is offered."""
    return core.set_tenant_theme(tenant, theme_id)


def choices(tenant):
    return core.theme_choices(tenant)


def saved(tenant):
    return core.logo_theme_for(tenant)


def stored_file(tenant, mode=None):
    """This tenant's saved PNG, or None. Preview does not reach this row."""
    return core.tenant_logo_bytes(tenant, mode)


# The signed-in sidebar uses the active palette's --panel token (base.css and shell.css).
SIDEBAR_SURFACES = {
    "junglestem": {"light": "#f8f6f0", "dark": "#181819"},
    "signal": {"light": "#fffaf5", "dark": "#1c1814"},
    "elevation": {"light": "#ffffff", "dark": "#1a1e26"},
    "kind": {"light": "#ffffff", "dark": "#1e1e1c"},
}


def update_variants(tenant, changes):
    """Validate uploads, keep the original bytes, and report low contrast in the modes used."""
    palette, _ = core.present_theme(core.resolve_tenant_theme(tenant))
    reports = {}
    for mode, data in changes.items():
        if data:
            reports[mode] = core.sidebar_contrast(data, SIDEBAR_SURFACES[palette])
    occupied = core.save_logo_slots(tenant, changes)
    if len(occupied) == 1 and reports:
        report = next(iter(reports.values()))
        return [mode for mode, fails in report.items() if fails]
    return [mode for mode, report in reports.items() if report[mode]]
