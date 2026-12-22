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
    primary, analysis = core.analyze_logo(data)
    return {
        **core.derive(primary, empty_message=core.LOGO_MESSAGE, plate=analysis["recommended"]),
        "plate": analysis["recommended"], "contrast": analysis,
    }


def preview_primary(primary):
    """Re-derive from an adjusted primary. Nothing is written."""
    return core.derive(primary, empty_message=core.GRAY_MESSAGE)


def save_primary(tenant, primary, png=None, plate=None):
    """Replace the tenant's one generated theme. When `png` is the accepted logo, store that file with it."""
    if png is not None:
        _, analysis = core.analyze_logo(png)
    else:
        analysis = saved_contrast(tenant)
    if plate is None:
        row = saved(tenant) if png is None else None
        plate = core.plate_choice(row["light"]) if row else (analysis or {}).get("recommended", "dark")
    if not isinstance(plate, str) or plate not in core.PLATES:
        raise LogoImageError("Choose a light or dark logo plate.")
    derived = core.derive(primary, empty_message=core.GRAY_MESSAGE, plate=plate)
    core.save_generated_logo(tenant, derived["primary_hex"], derived["light"], derived["dark"], png)
    return {
        **derived, "plate": plate, "contrast": analysis,
        "plate_css": core.plate_css(derived["light"], derived["dark"]),
    }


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
    primary = None
    for mode, data in changes.items():
        if data:
            reports[mode] = core.sidebar_contrast(data, SIDEBAR_SURFACES[palette])
            if primary is None:
                try:
                    primary = core.derive(core.extract_primary(data))["primary_hex"]
                except NoUsableColor:
                    pass
    occupied = core.save_logo_slots(tenant, changes, primary)
    if len(occupied) == 1 and reports:
        report = next(iter(reports.values()))
        return [mode for mode, fails in report.items() if fails]
    return [mode for mode, report in reports.items() if report[mode]]
