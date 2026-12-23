"""The one composer-model registry (#345).

Candidate models, their colors, and the Dec 22 tuned selections live here.
The integration record stores the choice. Resolution reads that record and
then the global ``COMPOSER_MODEL``. Nothing else maps a model to a color,
and nothing else lists the models a tune may try.
"""
from dataclasses import dataclass

# Measured Dec 22, 2026. These are the initial tuned selections, not a
# request-time map. Migration 0019 writes them once onto rows that already
# existed. The recurring collector seed does not.
INITIAL_TUNED = {
    "anthropic/claude-sonnet-4.6": (
        "github", "godaddy", "plaid", "prism", "proxmox", "quickbooks", "unifi_home", "websites",
    ),
    "meta/muse-wonder": ("homeassistant", "porkbun", "render"),
}

# Indigo and violet. Both sit outside the health hues (red ~25, amber ~85, green ~150).
# Light and dark pairs each clear 4.5:1 for the ink on the fill and for the fill
# against the signed-in label text of that theme.
SONNET_LIGHT = ("#E8EAF6", "#1A237E")
SONNET_DARK = ("#1A237E", "#E8EAF6")
MUSE_LIGHT = ("#F3E5F5", "#4A148C")
MUSE_DARK = ("#4A148C", "#F3E5F5")
NEUTRAL_LIGHT = ("#EEEEEE", "#424242")
NEUTRAL_DARK = ("#424242", "#EEEEEE")


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    light_fill: str
    light_ink: str
    dark_fill: str
    dark_ink: str

    def paint(self):
        return {
            "id": self.id or "neutral",
            "label": self.label,
            "light_fill": self.light_fill,
            "light_ink": self.light_ink,
            "dark_fill": self.dark_fill,
            "dark_ink": self.dark_ink,
            "neutral": not self.id,
            # Every registered name, so the model segment is one width everywhere.
            "sizers": model_label_sizers(),
        }


CANDIDATES = (
    ModelSpec("anthropic/claude-sonnet-4.6", "Claude Sonnet 4.6", *SONNET_LIGHT, *SONNET_DARK),
    ModelSpec("meta/muse-wonder", "Muse Wonder", *MUSE_LIGHT, *MUSE_DARK),
)


def model_label_sizers():
    """Every model name the badge can show."""
    return tuple(spec.label for spec in CANDIDATES)


NEUTRAL = ModelSpec("", "—", *NEUTRAL_LIGHT, *NEUTRAL_DARK)
BY_ID = {spec.id: spec for spec in CANDIDATES}

TUNE_LABELS = {"never": "Never tuned", "tuning": "Tuning", "tuned": "Tuned"}


def resolve_model(override, tuned, default):
    """Manual override, then the tuned winner, then the global default.

    An empty string is unset. This is the stored choice, not a chain of
    models tried while answering one question.
    """
    for value in (override, tuned):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default if isinstance(default, str) else ""


def appearance(model_id):
    """The registry paint for one resolved model, or the neutral half."""
    spec = BY_ID.get(model_id) if model_id else None
    return (spec or NEUTRAL).paint()


def selection_appearance(override, tuned, default):
    """Paint for the model an integration is actually using."""
    return appearance(resolve_model(override, tuned, default))


def choices(default):
    """Candidate registry, plus the global default when it is not already one of them."""
    rows = []
    for spec in CANDIDATES:
        label = spec.label
        if spec.id == default:
            label = f"{spec.label} (global default)"
        rows.append({"id": spec.id, "label": label})
    if isinstance(default, str) and default.strip() and default not in BY_ID:
        rows.append({"id": default.strip(), "label": "Global default"})
    return rows


def legend():
    """The Integrations legend: one chip per registered model."""
    return [spec.paint() for spec in CANDIDATES]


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
