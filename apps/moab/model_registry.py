"""The one composer-model registry (#345, #394).

The stored list is what a tune may try and what a badge may paint. Colors are
assigned from ``PALETTE`` when the owner adds a model, and the seed rows keep
the two measured pairs. Nothing else maps a model to a color.

A running app reads ``public.composer_model``. The seed constants below are the
fallback when that table cannot be read (a test that forbids database access)
and the rows migration 0023 inserts. ``BY_ID`` is that seed index only.
"""
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

# Measured Dec 22, 2026. These are the initial tuned selections, not a
# request-time map. Migration 0019 writes them once onto rows that already
# existed. The recurring collector seed does not.
INITIAL_TUNED = {
    "anthropic/claude-sonnet-4.6": (
        "github", "godaddy", "plaid", "grafana", "proxmox", "quickbooks", "unifi_home", "websites",
    ),
    "meta/muse-wonder": ("homeassistant", "porkbun", "render"),
}

# Indigo and violet, then further pairs. All sit outside the health hues
# (red ~25, amber ~85, green ~150). Each light and dark pair clears 4.5:1 for
# the ink on the fill, for the fill against the signed-in label text
# (#181819 light, #f8f6f0 dark), and for the fill against the badge value ink
# (--muted). JungleSTEM dark muted #BCBAB0 is the tightest of those neighbors.
# The rendered check measures the painted badge.
SONNET_LIGHT = ("#E8EAF6", "#1A237E")
SONNET_DARK = ("#1A237E", "#E8EAF6")
MUSE_LIGHT = ("#F3E5F5", "#4A148C")
MUSE_DARK = ("#4A148C", "#F3E5F5")
NEUTRAL_LIGHT = ("#EEEEEE", "#424242")
NEUTRAL_DARK = ("#424242", "#EEEEEE")

# Light fill, light ink, dark fill, dark ink. The first two pairs are the seed.
PALETTE = (
    (*SONNET_LIGHT, *SONNET_DARK),
    (*MUSE_LIGHT, *MUSE_DARK),
    ("#E3F2FD", "#08439D", "#08439D", "#E3F2FD"),
    ("#E0F7FA", "#005054", "#005054", "#E0F7FA"),
    ("#E0F2F1", "#004D40", "#004D40", "#E0F2F1"),
    ("#DFF3FF", "#084A78", "#084A78", "#DFF3FF"),
    ("#E0F2FE", "#0C4A6E", "#0C4A6E", "#E0F2FE"),
    ("#E0F7F4", "#0A4A52", "#0A4A52", "#E0F7F4"),
    ("#E4F0F4", "#0F3A4A", "#0F3A4A", "#E4F0F4"),
    ("#E7F0FF", "#123A8A", "#123A8A", "#E7F0FF"),
    ("#E6E9FF", "#1E1B6B", "#1E1B6B", "#E6E9FF"),
    ("#EDE7F6", "#311B92", "#311B92", "#EDE7F6"),
    ("#EEE8FF", "#3B1D7A", "#3B1D7A", "#EEE8FF"),
    ("#FCE4EC", "#880E4F", "#880E4F", "#FCE4EC"),
    ("#FDE7F3", "#8E1458", "#8E1458", "#FDE7F3"),
    ("#F8E8F4", "#6B1E4A", "#6B1E4A", "#F8E8F4"),
    ("#F8E8EE", "#6D1238", "#6D1238", "#F8E8EE"),
    ("#E3F4F4", "#0B3D3D", "#0B3D3D", "#E3F4F4"),
)

CATALOG_UNAVAILABLE = (
    "The model catalog is unavailable. Registered models and auto-tune keep working. "
    "Adding a model is unavailable until the catalog answers."
)
LABEL_TEXT = ("#181819", "#f8f6f0")
# Signed-in badge value ink (--muted), light then dark, for each palette.
# The model segment sits against this text on an integration badge.
BADGE_MUTED = (
    ("#55554C", "#BCBAB0"),
    ("#5E5146", "#C8B8A6"),
    ("#5C6570", "#B7C0CC"),
    ("#5C5C56", "#C2C2BA"),
)


class ModelRegistryError(ValueError):
    pass


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    light_fill: str
    light_ink: str
    dark_fill: str
    dark_ink: str

    def paint(self, sizers=None):
        if sizers is None:
            sizers = model_label_sizers()
        return {
            "id": self.id or "neutral",
            "label": self.label,
            "light_fill": self.light_fill,
            "light_ink": self.light_ink,
            "dark_fill": self.dark_fill,
            "dark_ink": self.dark_ink,
            "neutral": not self.id,
            # Every registered name, so the model segment is one width everywhere.
            "sizers": tuple(sizers),
        }

    def pair(self):
        return (self.light_fill, self.light_ink, self.dark_fill, self.dark_ink)


CANDIDATES = (
    ModelSpec("anthropic/claude-sonnet-4.6", "Claude Sonnet 4.6", *SONNET_LIGHT, *SONNET_DARK),
    ModelSpec("meta/muse-wonder", "Muse Wonder", *MUSE_LIGHT, *MUSE_DARK),
)

NEUTRAL = ModelSpec("", "—", *NEUTRAL_LIGHT, *NEUTRAL_DARK)
# Seed index. A running app reads registered_specs().
BY_ID = {spec.id: spec for spec in CANDIDATES}

TUNE_LABELS = {"never": "Never tuned", "tuning": "Tuning", "tuned": "Tuned"}


def model_label_sizers():
    """Every model name the badge can show."""
    return tuple(spec.label for spec in registered_specs())


def registered_specs():
    """The stored registry, or the seed when that table cannot be read."""
    loaded = _stored_specs()
    return CANDIDATES if loaded is None else loaded


def _stored_specs():
    from django.conf import settings
    from django.db import connections

    alias = getattr(settings, "AGORA_DB_ALIAS", None)
    if not alias or alias not in connections:
        return None
    try:
        with connections[alias].cursor() as cursor:
            cursor.execute("""
                SELECT model_id, label, light_fill, light_ink, dark_fill, dark_ink
                FROM public.composer_model
                ORDER BY added_at, model_id
            """)
            rows = cursor.fetchall()
    except Exception as exc:
        if exc.__class__.__name__ != "DatabaseOperationForbidden":
            raise
        return None
    return tuple(ModelSpec(*row) for row in rows)


def resolve_model(override, tuned, default):
    """Manual override, then the tuned winner, then the global default.

    An empty string is unset. This is the stored choice, not a chain of
    models tried while answering one question.
    """
    for value in (override, tuned):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default if isinstance(default, str) else ""


def appearance(model_id, specs=None):
    """The registry paint for one resolved model, or the neutral half."""
    specs = tuple(specs) if specs is not None else registered_specs()
    sizers = tuple(spec.label for spec in specs)
    found = None
    if model_id:
        for spec in specs:
            if spec.id == model_id:
                found = spec
                break
    return (found or NEUTRAL).paint(sizers)


def selection_appearance(override, tuned, default, specs=None):
    """Paint for the model an integration is actually using."""
    return appearance(resolve_model(override, tuned, default), specs)


def choices(default, specs=None):
    """Registered models, plus the global default when it is not already one of them."""
    specs = tuple(specs) if specs is not None else registered_specs()
    by_id = {spec.id: spec for spec in specs}
    rows = []
    for spec in specs:
        label = spec.label
        if spec.id == default:
            label = f"{spec.label} (global default)"
        rows.append({"id": spec.id, "label": label})
    if isinstance(default, str) and default.strip() and default not in by_id:
        rows.append({"id": default.strip(), "label": "Global default"})
    return rows


def pair_contrasts(pair):
    """Ink on fill, and fill against the label text and the badge value ink."""
    from apps.core.logo_color import MIN_RATIO, _parse_hex, contrast

    light_fill, light_ink, dark_fill, dark_ink = pair
    checks = (
        contrast(_parse_hex(light_ink), _parse_hex(light_fill)),
        contrast(_parse_hex(dark_ink), _parse_hex(dark_fill)),
        contrast(_parse_hex(LABEL_TEXT[0]), _parse_hex(light_fill)),
        contrast(_parse_hex(LABEL_TEXT[1]), _parse_hex(dark_fill)),
    )
    checks += tuple(
        contrast(_parse_hex(muted), _parse_hex(fill))
        for light_muted, dark_muted in BADGE_MUTED
        for muted, fill in ((light_muted, light_fill), (dark_muted, dark_fill))
    )
    return all(ratio >= MIN_RATIO for ratio in checks)


def assign_pair(used):
    """The first palette pair not already stored. None when none remain."""
    taken = {tuple(part.upper() for part in pair) for pair in used}
    for pair in PALETTE:
        normalized = tuple(part.upper() for part in pair)
        if normalized in taken or not pair_contrasts(normalized):
            continue
        return normalized
    return None


def _owner(actor, node):
    from apps.access import services as access

    if not (actor.is_authenticated and actor.is_active and node.is_active and node.tenant.is_active
            and access.is_owner(actor, node.tenant)):
        raise PermissionDenied


def _selected_phrase(count):
    if count == 0:
        return "Unused"
    if count == 1:
        return "1 integration"
    return f"{count} integrations"


def _selection_counts(cursor, default):
    """How many integrations resolve to each model, including the global fallback."""
    fallback = default.strip() if isinstance(default, str) else ""
    cursor.execute("""
        SELECT selected, count(*)
        FROM (
            SELECT CASE
                WHEN model_override IS NOT NULL AND btrim(model_override) <> '' THEN btrim(model_override)
                WHEN tuned_model IS NOT NULL AND btrim(tuned_model) <> '' THEN btrim(tuned_model)
                ELSE %s
            END AS selected
            FROM public.collector_integration
        ) AS choice
        WHERE selected <> ''
        GROUP BY selected
    """, (fallback,))
    return {model_id: count for model_id, count in cursor.fetchall()}


def model_surface(*, actor, node):
    """Registered models, how many integrations select each, and the add list."""
    from django.conf import settings
    from django.db import connections

    from apps.moab.composer_client import list_models

    _owner(actor, node)
    specs = registered_specs()
    sizers = tuple(spec.label for spec in specs)
    catalog = list_models()
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        counts = _selection_counts(cursor, settings.COMPOSER_MODEL)
    registered = {spec.id for spec in specs}
    available = () if catalog is None else tuple(
        {"id": item["id"], "option": f"{item['label']} ({item['id']})"}
        for item in catalog if item["id"] not in registered
    )
    return {
        "models": [
            {
                "id": spec.id,
                "label": spec.label,
                "paint": spec.paint(sizers),
                "selected_by": _selected_phrase(counts.get(spec.id, 0)),
                "removable": counts.get(spec.id, 0) == 0,
            }
            for spec in specs
        ],
        "available": available,
        "catalog_error": "" if catalog is not None else CATALOG_UNAVAILABLE,
        "nothing_to_add": catalog is not None and not available,
    }


def add_model(*, actor, node, model_id):
    """Register one catalog model and assign the next free palette pair."""
    from django.conf import settings
    from django.db import IntegrityError, connections, transaction

    from apps.access import services as access
    from apps.moab.composer_client import list_models

    _owner(actor, node)
    model_id = model_id.strip() if isinstance(model_id, str) else ""
    if not model_id or len(model_id) > 200 or any(ord(char) < 32 for char in model_id):
        raise ModelRegistryError("Choose a model from the list.")
    catalog = list_models()
    if catalog is None:
        raise ModelRegistryError(CATALOG_UNAVAILABLE)
    chosen = next((item for item in catalog if item["id"] == model_id), None)
    if chosen is None:
        raise ModelRegistryError("Choose a model from the list.")
    alias = settings.AGORA_DB_ALIAS
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("LOCK TABLE public.composer_model IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("SELECT light_fill, light_ink, dark_fill, dark_ink FROM public.composer_model")
        pair = assign_pair(cursor.fetchall())
        if pair is None:
            raise ModelRegistryError("No badge color is left for another model.")
        try:
            cursor.execute("""
                INSERT INTO public.composer_model
                    (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (chosen["id"], chosen["label"], *pair))
        except IntegrityError as exc:
            raise ModelRegistryError("That model is already registered.") from exc
        access.record_audit(
            "composer_model.add", actor=actor, tenant=node.tenant, node=node,
            after={"model": chosen["id"], "label": chosen["label"]},
        )
    return chosen["id"]


def remove_model(*, actor, node, model_id):
    """Remove a registered model that no integration currently resolves to."""
    from django.conf import settings
    from django.db import connections, transaction

    from apps.access import services as access

    _owner(actor, node)
    model_id = model_id.strip() if isinstance(model_id, str) else ""
    alias = settings.AGORA_DB_ALIAS
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        # EXCLUSIVE blocks SELECT FOR UPDATE. SHARE ROW EXCLUSIVE does not:
        # a manual save takes ROW SHARE, and that lock must wait until this
        # count and delete commit, or it can select a model that just left.
        cursor.execute("LOCK TABLE public.collector_integration IN EXCLUSIVE MODE")
        cursor.execute("""
            SELECT label, light_fill, light_ink, dark_fill, dark_ink FROM public.composer_model WHERE model_id = %s FOR UPDATE
        """, (model_id,))
        row = cursor.fetchone()
        if row is None:
            raise ModelRegistryError("That model is not registered.")
        count = _selection_counts(cursor, settings.COMPOSER_MODEL).get(model_id, 0)
        if count:
            noun = "integration" if count == 1 else "integrations"
            raise ModelRegistryError(f"This model is selected by {count} {noun}.")
        cursor.execute("DELETE FROM public.composer_model WHERE model_id = %s", (model_id,))
        access.record_audit(
            "composer_model.remove", actor=actor, tenant=node.tenant, node=node,
            before={"model": model_id, "label": row[0]},
        )
    return [model_id, *row]


def restore_model(*, actor, node, registration):
    from django.conf import settings
    from django.db import connections, transaction

    from apps.access import services as access

    _owner(actor, node)
    model_id, label, *pair = registration
    alias = settings.AGORA_DB_ALIAS
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("LOCK TABLE public.composer_model IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("SELECT light_fill, light_ink, dark_fill, dark_ink FROM public.composer_model")
        if tuple(pair) in cursor.fetchall():
            raise ModelRegistryError("The removed model’s badge color is now in use.")
        cursor.execute("""
            INSERT INTO public.composer_model
                (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (model_id) DO NOTHING
        """, registration)
        if cursor.rowcount != 1:
            raise ModelRegistryError("That model is already registered.")
        access.record_audit(
            "composer_model.restore", actor=actor, tenant=node.tenant, node=node,
            after={"model": model_id, "label": label},
        )


def backfill_initial_tunes(cursor):
    """Write the Dec 22 selections onto legacy rows that have never been tuned.

    Migration 0019 is the caller, and it runs while the only rows are ones that
    already existed. The recurring seed must not call this: a disabled row it
    just inserted has to stay untuned so the first enable queues a bakeoff.
    A later tune or a manual override is left alone. Square is not in the map,
    so it stays unset.
    """
    for model, keys in INITIAL_TUNED.items():
        cursor.execute("""
            UPDATE public.collector_integration
            SET tuned_model = %s, tune_state = 'tuned', tuned_at = now()
            WHERE integration_key = ANY(%s)
              AND model_override IS NULL
              AND tuned_model IS NULL
              AND tune_state = 'never'
        """, (model, list(keys)))
