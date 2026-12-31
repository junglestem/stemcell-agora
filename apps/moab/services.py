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


def deployment_dictionary_catalog():
    """Return declared schemas for every registered external integration."""
    from .integrations import INTEGRATION, catalog

    return [integration for integration in catalog() if integration.kind == INTEGRATION]


def staged_projection_paths(shapes):
    """Staged inputs of shipped query projections, including read-time alternatives."""
    from .read_models.staged import SURFACES, _fields
    from .read_models.websites import DATASET_OF, LEVELS, SCHEMA, STAGED_KEYS

    from apps.commondata.services import wrapped_projection_paths

    result = {}
    for key, entities in SURFACES.items():
        for entity, (dataset, spec) in entities.items():
            fields = shapes.get(key, {}).get(dataset, {}).get("fields", {})
            paths = {}
            for field, path in _fields(spec):
                if field.name == "aging_bucket" and key in {"quickbooks", "quickbooks_demo"}:
                    # The derived bucket depends on two fields that are already measured.
                    continue
                if dataset == "recurringtransaction" and key in {"quickbooks", "quickbooks_demo"}:
                    alternatives = wrapped_projection_paths(fields, path)
                    paths[field.name] = (path, *[p for p in alternatives if p != path])
                elif key == "unifi_home" and dataset in {"site", "device", "device_detail", "client"} and path == "id":
                    paths[field.name] = ("id", "_id")
                elif key == "grafana" and dataset in {"grafana_history", "grafana_states", "grafana_rules"}:
                    # The projection declares logical row fields for these envelope readers.
                    paths[field.name] = _grafana_staged_paths(dataset, path, fields)
                else:
                    paths[field.name] = (path,)
            result[key, dataset] = {name: options for name, options in paths.items() if options}
    for entity, dataset in DATASET_OF.items():
        paths = result.setdefault(("websites", dataset), {})
        rename = {field: path for path, field in STAGED_KEYS.get(entity, {}).items() if field}
        for field in SCHEMA.entity(entity).fields:
            if field.name in {"site", "observed_at"}:
                continue
            path = rename.get(field.name, field.name)
            if entity == "verdict" and field.name in {f"{level}_state" for level in LEVELS}:
                path = f"levels.{field.name.removesuffix('_state')}"
            if entity in {"http_latency", "http_latency_history"} and field.name == "latency_ms":
                path = "number"
            paths[f"{entity}.{field.name}"] = (path,)
    return result


def _grafana_staged_paths(dataset, path, fields):
    if dataset == "grafana_rules":
        if path == "airport":
            return ()  # The envelope reader can synthesize the airport from the folder name.
        suffix = f"[].rules[].grafana_alert.{path}"
        return (path, f"[].{path}", *sorted(p for p in fields if p.endswith(suffix)))
    if dataset == "grafana_states":
        prefix = "data.groups[]"
        if path == "group":
            return (path, f"{prefix}.name")
        if path == "folder_uid":
            return (path, f"{prefix}.folderUid", f"{prefix}.rules[].folderUid")
        if path == "airport":
            return ()  # The envelope reader can synthesize the airport from group metadata.
        return (path, f"{prefix}.rules[].{path}")
    if path in {"uid", "airport"}:
        return ()  # These can come from bookkeeping and rule lookups.
    if path == "timestamp_ms":
        return (path, "data.values[][]")
    return (path, f"data.values[][].{path}")
