"""The platform theme registry.

One list, in code. Every tenant is offered every theme. jungleSTEM is the fallback: it is not removable.
The logo entry is not its own theme. It is the jungleSTEM theme with the accent family taken from
the tenant's uploaded logo. With no logo, that entry is not offered, and a stored logo choice
resolves to jungleSTEM.

A pack sets color tokens and shape roles. Shape roles take a named step (radius, elevation,
spacing, or font). The logo entry keeps the jungleSTEM shapes.
"""

class ThemeError(ValueError):
    """The owner asked for a theme this tenant is not offered."""


FALLBACK = "junglestem"
LOGO = "logo"

# id → label, in picker order. The logo label is the tenant's, filled in by the caller.
# This is the registry. The company picker offers every id in it.
CATALOG = {
    FALLBACK: "jungleSTEM",
    LOGO: "",
    "signal": "Signal",
    "elevation": "Elevation",
    "kind": "Kind",
}

# Picker order is the registry order. Logo is omitted for a tenant that has no saved logo.
FULL = tuple(CATALOG)

# Brand, surface, and accent tokens a pack may set. Status and E8c pairs are not in this list.
COLOR_TOKENS = frozenset({
    "bg", "panel", "bubble", "line", "field-line", "elevation-0", "text", "muted",
    "accent", "accent-hover", "sel-bg", "accent-fill", "accent-fill-hover", "on-accent", "focus-ring",
    "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7",
})
# Shape roles a pack may set. A pack assigns a role to a step below. It does not write a length,
# a shadow formula, or a font stack of its own. The steps live once, in base.css.
RADIUS_ROLES = frozenset({
    "radius-button", "radius-field", "radius-card", "radius-menu", "radius-row", "radius-track",
    "radius-chip", "radius-tile", "radius-mark", "radius-round", "radius-switch",
})
ELEVATION_ROLES = frozenset({
    "shadow-card", "shadow-button", "shadow-overlay", "shadow-pop", "shadow-drawer",
    "shadow-raise", "shadow-board", "shadow-ask", "shadow-dialog", "shadow-tooltip",
    "shadow-badge", "shadow-switch", "shadow-switch-on",
})
DENSITY_ROLES = frozenset({
    "pad-button-y", "pad-button-x", "pad-compact-y", "pad-compact-x", "pad-field-y", "pad-field-x",
    "pad-card-y", "pad-card-x", "pad-panel", "pad-toolbar-y", "pad-toolbar-x", "pad-cell-y", "pad-cell-x",
    "pad-stat-top", "pad-stat-x", "pad-stat-bottom", "pad-stat-cell", "gap-section", "gap-board",
    "pad-board-cell-y", "pad-board-cell-x",
})
FONT_ROLES = frozenset({"font-ui"})
SHAPE_TOKENS = RADIUS_ROLES | ELEVATION_ROLES | DENSITY_ROLES | FONT_ROLES
THEME_TOKENS = COLOR_TOKENS | SHAPE_TOKENS
RADIUS_STEPS = frozenset({
    "r-0", "r-2", "r-4", "r-6", "r-8", "r-9", "r-10", "r-12", "r-16", "r-pill", "r-round", "r-track",
})
ELEVATION_STEPS = frozenset({
    "elev-0", "elev-1", "elev-2", "elev-3", "elev-4", "elev-button", "elev-raise", "elev-ask",
    "elev-m1", "elev-m2", "elev-m3", "elev-dialog", "elev-tooltip", "elev-badge",
    "elev-switch", "elev-switch-on",
})
SPACE_STEPS = frozenset({
    "space-2", "space-4", "space-6", "space-8", "space-10", "space-12", "space-16", "space-20",
    "space-24", "space-32", "space-2rem", "space-3rem", "space-4rem", "space-5rem", "space-6rem",
    "space-75rem", "space-1rem", "space-125rem", "space-15rem",
})
FONT_STEPS = frozenset({"font-inter", "font-system", "font-console"})
SEMANTIC_TOKENS = frozenset({
    "ok", "danger", "warn", "success-surface", "danger-surface", "warning-surface", "info-text", "info-surface",
})


def offer_ids(slug, *, logo_available):
    """Every registry theme this tenant's owner may pick, in picker order.

    `slug` names the tenant being asked. It does not narrow the list: the company page and the
    logo refresh both render this function, and a second, shorter list is how a pack disappears.
    The logo entry is omitted only when that tenant has no saved logo palette.
    """
    del slug
    chosen = []
    for theme_id in FULL:
        if theme_id not in CATALOG:
            continue
        if theme_id == LOGO and not logo_available:
            continue
        chosen.append(theme_id)
    if FALLBACK not in chosen:
        chosen.insert(0, FALLBACK)
    return tuple(chosen)


def resolve(stored, *, slug, logo_available):
    """The theme id to render. An unknown, withdrawn, or logo-without-a-logo choice is jungleSTEM."""
    if stored in offer_ids(slug, logo_available=logo_available):
        return stored
    return FALLBACK


def present(choice):
    """`(data-palette, logo overlay)`. Logo renders as jungleSTEM plus the generated accent family."""
    if choice == LOGO:
        return FALLBACK, True
    return choice, False
