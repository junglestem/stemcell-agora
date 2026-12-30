"""Display labels based on the stored collector connection environment."""
import json

from .collector.pollers.common import setting


# Collector settings use provider-specific names for the same connection property.
ENVIRONMENT_SETTINGS = {
    "meta": ("META_ENVIRONMENT", None),
    "plaid": ("PLAID_ENVIRONMENT", None),
    "plaid_demo": ("PLAID_ENVIRONMENT", None),
    "quickbooks": ("QBO_ENVIRONMENT", "sandbox"),
    "quickbooks_demo": ("QBO_ENVIRONMENT", "sandbox"),
    "square": ("SQUARE_ENVIRONMENT", None),
}


def connection_label(key, name, document):
    if key not in ENVIRONMENT_SETTINGS or document is None:
        return name
    if isinstance(document, str):
        document = json.loads(document)
    field, default = ENVIRONMENT_SETTINGS[key]
    if str(setting(document, field, default)).casefold() in {"sandbox", "demo"}:
        return f"{name} Demo"
    return name
