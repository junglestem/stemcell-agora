from apps.access import services as access
from apps.accounts import services as accounts
from apps.commondata.services import collector_datasets, integration_labels
from apps.tenancy import services as tenancy

from . import integrations
from .document_views import scope_for
from .documents.services import (
    MAX_FILE_BYTES as DOCUMENT_MAX_FILE_BYTES,
    MAX_USER_BYTES as DOCUMENT_MAX_TOTAL_BYTES,
    UploadError as DocumentUploadError,
    accept_attribute as document_accept_attribute,
    validate_upload as validate_document_upload,
)
from .model_registry import (
    CANDIDATES,
    TUNE_LABELS,
    ModelRegistryError,
    add_model,
    backfill_initial_tunes,
    choices,
    model_surface,
    registered_specs,
    remove_model,
    restore_model,
    resolve_model,
    selection_appearance,
)


_DISPLAY_NAMES = {
    "analytics": "Google Analytics", "github": "GitHub", "godaddy": "GoDaddy",
    "homeassistant": "Home Assistant", "grafana": "Grafana", "quickbooks": "QuickBooks",
    "quickbooks_demo": "QuickBooks",
    "plaid_demo": "Plaid", "unifi_home": "UniFi",
}
INTEGRATION_NAMES = {key: _DISPLAY_NAMES.get(key, key.title()) for key in collector_datasets()}


ICON_NAMES = {"godaddy": "domains", "porkbun": "registrar", "unifi_home": "unifi", "plaid_demo": "plaid",
              "quickbooks_demo": "quickbooks"}
ON_DARK_ICONS = {"square", "github", "render", "godaddy", "plaid", "plaid_demo", "proxmox"}


def intake_catalog():
    """The public client-intake projection of `apps.moab.integrations.catalog`.

    Key and display name only. Registered integrations a client may ask to enable
    (`kind` integration, not a demo, `self_serve`). No tenant scope, connection
    labels, credentials, schemas, staged rows, or reader. The intake form renders
    this list and validates submissions against the same list.
    """
    return [
        {"key": item.key, "display_name": item.display_name}
        for item in integrations.catalog(None, dynamic=False)
        if item.kind == integrations.INTEGRATION and not item.demo and item.self_serve
    ]


def integration_names(keys, *, names=None):
    if names is None:
        names = INTEGRATION_NAMES
    return integration_labels({key: names.get(key, key) for key in keys})


def integration_mark(key, *, label=None):
    name = ICON_NAMES.get(key, key)
    return {
        "key": key,
        "name": label if label is not None else INTEGRATION_NAMES[key],
        "icon": f"shell/img/integrations/{name}.svg",
        "on_dark": key in ON_DARK_ICONS,
        "hue": 7,
    }


def entitled(user):
    tenant = tenancy.deployment_tenant()
    if not tenant or not tenant.is_active or not user.is_authenticated or not user.is_active:
        return False
    if not accounts.has_active_membership(user, tenant):
        return False
    if access.account_side(user, tenant) == access.cat.CLIENT_SIDE:
        return False
    if access.integration_department_claims(user, tenant):
        return True
    _, rights = access.access_resolver().access_for(user.pk)
    return bool(rights.get("view"))


def dataset_badges():
    """E8c badges for Integration health, counted from facts that are stored."""
    from apps.commondata.services import staged_dataset_names
    from .read_models.exposure import dataset_badges as build

    return build(staged_dataset_names())


def source_links(user):
    keys = scope_for(user).integration_keys & {item.key for item in integrations.catalog()}
    return list(integration_names(key for key in INTEGRATION_NAMES if key in keys).items())


def reason_text(code):
    """The sidecar sentence for a bakeoff that did not apply a winner."""
    from .model_bakeoff import reason_text as bakeoff_reason

    return bakeoff_reason(code)


def run_queued(connection, log=None):
    """One due integration bakeoff. The model-bakeoff cron is the caller."""
    from .model_bakeoff import run_queued as bakeoff_run

    return bakeoff_run(connection, log=log)


def deployment_dictionary_catalog(actor=None):
    """Declared schemas for enabled integrations, independent of data readers."""
    from apps.commondata.services import enabled_deployment_integration_keys

    from .integrations import MetadataScope, catalog

    if actor is None:
        keys = enabled_deployment_integration_keys()
    else:
        from .document_views import scope_for

        keys = scope_for(actor, enabled_integrations_only=True).integration_keys
    return catalog(MetadataScope(keys))
