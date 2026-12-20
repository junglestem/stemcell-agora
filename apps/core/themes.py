"""The platform theme registry.

One list, in code. The jungleSTEM tenant is offered every theme. Every other tenant is offered the
curated subset. jungleSTEM itself is on every list and is the fallback: it is not removable.
The logo entry is not its own theme. It is the jungleSTEM theme with the accent family taken from
the tenant's uploaded logo. With no logo, that entry is not offered, and a stored logo choice
resolves to jungleSTEM.
"""

class ThemeError(ValueError):
    """The owner asked for a theme this tenant is not offered."""


FALLBACK = "junglestem"
LOGO = "logo"
JUNGLESTEM_SLUG = "junglestem"

# id → label. The logo label is the tenant's, filled in by the caller.
CATALOG = {
    FALLBACK: "jungleSTEM",
    LOGO: "",
    "signal": "Signal",
    "elevation": "Elevation",
    "kind": "Kind",
}

# Launch set, in picker order. Logo is omitted for a tenant that has no saved logo.
FULL = (FALLBACK, LOGO, "signal", "elevation", "kind")
# Curated subset for every tenant that is not the jungleSTEM tenant.
CLIENT = (FALLBACK, LOGO, "elevation")

# Brand, surface, and accent tokens a pack may set. Status and E8c pairs are not in this list.
THEME_TOKENS = frozenset({
    "bg", "panel", "bubble", "line", "field-line", "elevation-0", "text", "muted",
    "accent", "accent-hover", "sel-bg", "accent-fill", "accent-fill-hover", "on-accent", "focus-ring",
    "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7",
})
SEMANTIC_TOKENS = frozenset({
    "ok", "danger", "warn", "success-surface", "danger-surface", "warning-surface", "info-text", "info-surface",
})


def offer_ids(slug, *, logo_available):
    """Theme ids this tenant's owner may pick, jungleSTEM first among them when the list is rebuilt."""
    raw = FULL if slug == JUNGLESTEM_SLUG else CLIENT
    chosen = []
    for theme_id in raw:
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
