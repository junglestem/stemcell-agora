"""Owner configuration for the collector catalog."""
import json
import os

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from psycopg.types.json import Jsonb

from apps.access import services as access
from apps.commondata.capture_health import backing_off, collector_api_badge, compression_badge
from apps.commondata.collector import vault
from apps.commondata.collector.heartbeat import (
    MAX_AUTO_SECONDS, MAX_SECONDS, beat_badge, effective_cadence, read_beat, read_max_threads,
    require_seconds,
)
from apps.commondata.collector.pollers import DEFAULT_RUN_ORDER, plaid
from apps.commondata.collector.pollers.analytics import parse_service_account
from apps.commondata.collector.pollers.qbo_auth import INTEGRATION_KEYS, expires_at, validate
from apps.commondata.collector.pollers.quickbooks import HOSTS, REALM
from apps.commondata.collector.scope import scope_values
from apps.commondata.collector.website_sites import SiteError, add_site, remove_site, restore_site, rows_from_document
from apps.commondata.integration_labels import connection_label
from apps.commondata.management.commands.seed_collector_config import (
    INTEGRATIONS, SCOPE_SETTINGS, bind_scope, settings_document,
)
from apps.commondata.snapshot_schedule import edited_snapshot_schedule, read_snapshot_schedule
from apps.core.badges import cadence_status_badge
from apps.core.configure_writes import configure_write
from apps.core.services import utcnow
from apps.tenancy import services as tenancy

CATALOG = {
    key: (credentials, (*fields, "UNIFI_HOME_SITE_IDS") if key == "unifi_home" else fields, domain)
    for key, credentials, fields, domain in INTEGRATIONS
}
ONBOARDING_SCOPE_SETTINGS = {
    **SCOPE_SETTINGS, "unifi_home": ("site", "UNIFI_HOME_SITE_IDS"),
    "analytics": ("account", "GA_PROPERTY_IDS"),
}
OPTIONAL_SETTINGS = {"META_ENVIRONMENT"}
NAMES = {"unifi_home": "UniFi", "quickbooks": "QuickBooks", "quickbooks_demo": "QuickBooks",
         "github": "GitHub", "godaddy": "GoDaddy", "grafana": "Grafana",
         "analytics": "Google Analytics", "plaid_demo": "Plaid", "homeassistant": "Home Assistant"}


QBO_TOKENS = (("access_token", "Access token"), ("refresh_token", "Refresh token"))
QBO_EXPIRIES = (("access_expires_at", "Access token expiration"), ("refresh_expires_at", "Refresh token expiration"))
# Legacy env names from the Moab cutover. OAuth pairs live in collector_secret.oauth_token;
# keeping these in credential_env would render a duplicate vault setup card beside the loaded tokens.
QBO_LEGACY_ENV = frozenset({"QBO_ACCESS_TOKEN", "QBO_REFRESH_TOKEN"})


class PartnerError(ValueError):
    pass


def _owner(actor, node):
    if not (actor.is_authenticated and actor.is_active and node.is_active and node.tenant.is_active
            and access.is_owner(actor, node.tenant)):
        raise PermissionDenied


def _rows(cursor, tenant):
    cursor.execute("""
        SELECT i.integration_key, i.enabled, i.department_code, i.credential_env, i.settings,
               i.target_scope, i.cadence_seconds, i.cadence_mode, i.aligned_beat_seconds,
               i.model_override, stat.measured_at, stat.full_writes,
               stat.stored_dittos, stat.skipped_full_writes, i.run_order,
               s.consecutive_failures, s.last_success_at, s.last_error_class,
               i.request_budget, i.failure_backoff, s.backoff_until,
               ARRAY(SELECT c.name FROM public.collector_credential c WHERE c.integration_key = i.integration_key),
               EXISTS(SELECT 1 FROM collector_secret.oauth_token q WHERE q.integration_key = i.integration_key)
        FROM public.collector_integration i
        JOIN public.tenancy_orgnode n ON n.id = i.org_node_id
        LEFT JOIN public.collector_state s ON s.integration_key = i.integration_key
        LEFT JOIN public.collector_capture_stat stat ON stat.integration_key = i.integration_key
        WHERE n.tenant_id = %s AND n.is_active
    """, (tenant.pk,))
    return {row[0]: row[1:] for row in cursor.fetchall()}


def _document(value):
    return json.loads(value) if isinstance(value, str) else value


def _credential_label(key, name):
    if name == vault.ANALYTICS_KEY:
        return "Service-account JSON"
    if name == "RENDER_API_KEY":
        return "Read-only Render API key"
    if name.startswith(f"{plaid.LEGACY_TOKEN}:"):
        return f"Access token ({name.partition(':')[2]})"

    prefix = {"quickbooks": "QBO", "quickbooks_demo": "QBO", "plaid_demo": "PLAID"}.get(key, key.upper())
    words = name.removeprefix(f"{prefix}_").split("_")
    acronyms = {"API", "ID"}
    return " ".join(
        word if word in acronyms else word.capitalize() if index == 0 else word.lower()
        for index, word in enumerate(words)
    )


def partner_catalog(*, actor, node, selected=None):
    _owner(actor, node)
    from apps.moab.services import (
        choices, registered_specs, resolve_model, selection_appearance,
    )
    default_model = settings.COMPOSER_MODEL
    specs = registered_specs()
    model_choices = choices(default_model, specs)
    known_models = {item["id"] for item in model_choices}
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        current = _rows(cursor, node.tenant)
        departments = access.departments(node.tenant, with_state=True)
        beat = read_beat(cursor)
        rows = []
        for key, (credentials, fields, _) in CATALOG.items():
            (
                enabled, department, declared, document, scope, cadence_seconds, cadence_mode, aligned_beat,
                override,
                measured_at, full_writes, stored_dittos, skipped_full_writes, run_order,
                failures, last_success, error_class, request_budget, failure_backoff, backoff_until,
                stored, seeded,
            ) = current.get(key, (
                False, None, credentials, settings_document(fields, {}), {}, beat, "auto", beat,
                None, None, None, None, None, None,
                None, None, None, 60, True, None, [], False,
            ))
            seconds = effective_cadence(cadence_mode, cadence_seconds, aligned_beat, beat)
            waiting = key in current and backing_off(backoff_until)
            resolved = resolve_model(override, default_model)
            api = collector_api_badge(enabled, failures, last_success, backing_off=waiting)
            shown = seconds if key in current else None
            row = {
                "key": key, "name": connection_label(key, NAMES.get(key, key.title()), document if key in current else None),
                "enabled": enabled, "department": department, "run_order": run_order,
                "api": api,
                "failures_n": failures, "last_success_at": last_success, "error_class": error_class,
                "compression": compression_badge(measured_at, full_writes, stored_dittos, skipped_full_writes),
                "cadence_mode": cadence_mode, "cadence_seconds": int(cadence_seconds),
                "request_budget": int(request_budget or 60),
                "failure_backoff": bool(failure_backoff) if failure_backoff is not None else True,
                "backing_off": waiting,
                "backoff_until": backoff_until if waiting else None,
                "cadence_note": _cadence_note(cadence_mode if key in current else "auto", seconds, beat),
                "beat": beat_badge(cadence_mode if key in current else "auto", seconds),
                "refresh_beat": beat,
                "list_badge": cadence_status_badge(api, shown, cadence_mode),
                "model": selection_appearance(override, default_model, specs),
                "model_id": resolved if resolved in known_models else "",
                "model_choices": model_choices,
            }
            if not enabled or key == selected:
                document = _document(document)
                names = _credential_names(key, declared, document)
                field_values = _settings_for_form(key, document, _document(scope))
                form_fields = _configuration_fields(key, fields, document)
                missing_settings = _missing_settings(form_fields, field_values)
                missing_credentials = _missing_credentials(key, names, stored)
                row["configured"] = bool(
                    department and not missing_settings and not missing_credentials
                    and (key not in INTEGRATION_KEYS or seeded)
                )
                if key == selected:
                    setup = not enabled and not row["configured"]
                    row["missing_department"] = setup and not department
                    row["missing_credentials"] = missing_credentials if setup else ""
                    row["credentials"] = [
                        {"name": name, "stored": name in stored, "required": _credential_required(key, name),
                         "multiline": name == vault.ANALYTICS_KEY, "vault_actions": True,
                         "label": _credential_label(key, name)}
                        for name in names
                    ]
                    row["settings"] = [
                        {"name": name, "value": field_values.get(name), "required": name not in OPTIONAL_SETTINGS,
                         "missing": name in missing_settings}
                        for name in form_fields
                    ] if setup else []
                    if key in INTEGRATION_KEYS and (seeded or setup):
                        row["credentials"].extend(
                            {"name": name, "label": label, "stored": seeded, "required": True}
                            for name, label in QBO_TOKENS
                        )
                        if not seeded:
                            row["qbo_expiries"] = QBO_EXPIRIES
            if key == "websites":
                row["sites"] = rows_from_document(_document(document) if key in current else {})
            rows.append(row)
    fallback = {key: index for index, key in enumerate(DEFAULT_RUN_ORDER)}
    rows.sort(key=lambda row: (row["run_order"] or 0, fallback.get(row["key"], len(fallback)), row["key"]))
    return rows, departments


@sensitive_variables("data")
def change_partner(*, actor, node, key, action, data):
    _owner(actor, node)
    if key not in CATALOG:
        raise PartnerError("Unknown integration.")
    credentials, fields, domain = CATALOG[key]
    alias = settings.AGORA_DB_ALIAS

    @sensitive_variables()
    def write(cursor):
        if action in {"save", "configure", "set_department"}:
            department = data.get("department")
            try:
                access.lock_department(node.tenant, department)
            except access.PolicyDenied as exc:
                if exc.code != "unknown_department":
                    raise
                raise PartnerError("Select a department.") from exc
        if action in {"save", "configure", "enable", "disable"}:
            # Enablement changes the set accepted by the run-order editor.
            tenancy.lock_tenant(node.tenant_id)
        if action in {"save", "configure", "set_model", "add_site", "remove_site",
                      "set_cadence", "set_request_budget", "set_failure_backoff"}:
            cursor.execute("""
                INSERT INTO public.collector_integration
                    (integration_key, org_node_id, rbac_domain, credential_env, settings)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (key, node.pk, domain, list(credentials), Jsonb(settings_document(fields, {}))))
        cursor.execute("""
            SELECT i.enabled, i.credential_env, i.settings, i.target_scope, i.department_code,
                   i.cadence_mode
            FROM public.collector_integration i JOIN public.tenancy_orgnode n ON n.id = i.org_node_id
            WHERE i.integration_key = %s AND n.tenant_id = %s AND n.is_active FOR NO KEY UPDATE OF i
        """, (key, node.tenant_id))
        row = cursor.fetchone()
        if row is None:
            raise PartnerError("Integration is unavailable.")
        enabled, declared, current, scope, assigned, cadence_mode = row
        if action in {"save", "configure", "set_department"} and department != assigned:
            if department not in dict(access.departments(node.tenant, active_only=True)):
                raise PartnerError("Select a department.")
        current, scope = _document(current), _document(scope)
        if action in {"add_site", "remove_site", "restore_site"}:
            return _store_sites(cursor, key, action, data, current)
        if action == "set_department":
            if not enabled:
                raise PartnerError("Enable the integration before changing its department.")
            cursor.execute("""
                UPDATE public.collector_integration SET department_tenant_id = %s, department_code = %s
                WHERE integration_key = %s
            """, (node.tenant_id, department, key))
            return
        if action == "disable":
            cursor.execute("UPDATE public.collector_integration SET enabled = false WHERE integration_key = %s", (key,))
            return
        if action == "set_model":
            from apps.moab.services import choices
            model = str(data.get("model") or "").strip()
            allowed = {item["id"] for item in choices(settings.COMPOSER_MODEL)}
            if model not in allowed or len(model) > 200:
                raise PartnerError("Choose a model from the list.")
            cursor.execute("""
                UPDATE public.collector_integration
                SET model_override = %s
                WHERE integration_key = %s
            """, (model, key))
            return
        if action == "set_cadence":
            _store_cadence(cursor, key, _cadence_plan(data, read_beat(cursor), cadence_mode))
            return
        if action == "set_request_budget":
            _store_request_budget(cursor, key, data.get("request_budget"))
            return
        if action == "set_failure_backoff":
            _store_failure_backoff(cursor, key, data.get("failure_backoff"))
            from apps.commondata.collector.schedule import clear_active_backoff

            clear_active_backoff(cursor, key)
            return
        name = data.get("credential_name")
        names = _credential_names(key, declared, current)
        stored = vault.stored_credentials(cursor, key, names)
        if action == "enable":
            if enabled:
                return
            form_fields = _configuration_fields(key, fields, current)
            if (not assigned or _missing_settings(form_fields, _settings_for_form(key, current, scope))
                    or _missing_credentials(key, names, stored)
                    or (key in INTEGRATION_KEYS and not _qbo_seeded(cursor, key))):
                raise PartnerError("Complete the integration configuration before enabling.")
            _store_run_order(cursor, [*_run_order(cursor, node.tenant), key])
            cursor.execute("UPDATE public.collector_integration SET enabled = true WHERE integration_key = %s", (key,))
            _clear_enablement_backoff(cursor, key)
            return
        if action == "reveal" and name in stored:
            return vault.decrypt(os.environ, stored[name])
        if action == "rotate" and (name in stored or (enabled and name in names)):
            value = vault.environment_value(name, data)
            if not value:
                raise PartnerError("Enter the replacement credential.")
            _write_credentials(cursor, key, {name: value})
            return
        if action not in {"save", "configure"}:
            raise PartnerError("Credential is unavailable.")
        cadence_plan = _cadence_plan(data, read_beat(cursor), cadence_mode)
        values = {name: vault.environment_value(name, data) for name in names}
        document = current
        if not enabled and (action == "configure" or not assigned):
            available = set(stored) | {name for name, value in values.items() if value}
            missing_credentials = _missing_credentials(key, names, available)
            if missing_credentials:
                raise PartnerError(missing_credentials)
            field_values = _settings_for_form(key, current, scope)
            form_fields = _configuration_fields(key, fields, current)
            document = {**current, **{
                name: data[name].strip() if name in data else field_values.get(name) or "" for name in form_fields
            }}
            if _missing_settings(form_fields, document):
                raise PartnerError("Enter the required settings.")
            scope = _onboarding_scope(key, document, current, scope)
            if key in INTEGRATION_KEYS:
                _seed_qbo(cursor, key, document, current, data)
        _write_credentials(cursor, key, {name: value for name, value in values.items() if value})
        if not enabled:
            _store_run_order(cursor, [*_run_order(cursor, node.tenant), key])
        cursor.execute("""
            UPDATE public.collector_integration SET enabled = true, department_tenant_id = %s,
                department_code = %s, settings = %s, target_scope = %s
            WHERE integration_key = %s
        """, (node.tenant_id, department, Jsonb(document), Jsonb(scope), key))
        _store_cadence(cursor, key, cadence_plan)
        if cadence_plan is not None:
            from apps.commondata.collector.schedule import clear_active_backoff, rebase_ordinary_deadlines

            rebase_ordinary_deadlines(cursor, only_key=key)
            if cadence_plan[0] == "manual":
                clear_active_backoff(cursor, key)
        if not enabled:
            _clear_enablement_backoff(cursor, key)

    setting = {
        "save": "settings change",
        "configure": "configuration change",
        "enable": "enable request",
        "disable": "disable request",
        "set_department": "department change",
        "set_model": "model change",
        "add_site": "watched site addition",
        "remove_site": "watched site removal",
        "restore_site": "watched site restoration",
        "set_cadence": "cadence change",
        "set_request_budget": "request budget change",
        "set_failure_backoff": "failure backoff change",
        "rotate": "credential replacement",
        "reveal": "credential",
    }.get(action, "settings change")
    name = NAMES.get(key, key.title())
    return configure_write(alias, write, subject=f"{name} {setting}", read=action == "reveal")


def _clear_enablement_backoff(cursor, key):
    from apps.commondata.collector.schedule import clear_active_backoff

    clear_active_backoff(cursor, key)


def _store_sites(cursor, key, action, data, current):
    """Replace the watched list on the websites row. Enablement and cadence stay as they are."""
    if key != "websites":
        raise PartnerError("That integration does not keep a watched list.")
    try:
        rows = rows_from_document(current)
        removed = None
        if action == "add_site":
            rows = add_site(rows, name=data.get("name"), host=data.get("host"), url=data.get("url"))
        elif action == "restore_site":
            rows = restore_site(rows, data["site"], data["position"])
        else:
            kept = remove_site(rows, data.get("slug"))
            position, site = next((index, row) for index, row in enumerate(rows) if row["slug"] == data.get("slug"))
            removed = {"position": position, "site": site}
            rows = kept
    except SiteError as exc:
        raise PartnerError(str(exc)) from exc
    cursor.execute(
        "UPDATE public.collector_integration SET settings = %s WHERE integration_key = %s",
        (Jsonb({**current, "sites": rows}), key),
    )
    return removed


def system_beat():
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        return read_beat(cursor)


def set_system_beat(*, actor, tenant, seconds):
    _owner(actor, tenancy.root_of(tenant))
    try:
        beat = require_seconds(seconds, maximum=MAX_AUTO_SECONDS)
    except ValueError:
        raise PartnerError("Enter the system beat as a whole number of seconds from 1 to 3600.") from None

    from apps.commondata.collector.schedule import rebase_ordinary_deadlines

    alias = settings.AGORA_DB_ALIAS

    def write(cursor):
        tenancy.lock_tenant(tenant.pk)
        if beat != read_beat(cursor):
            tenancy.save_setting(tenant, tenancy.SYSTEM_HEARTBEAT, str(beat), actor_id=actor.pk)
            rebase_ordinary_deadlines(cursor)

    configure_write(alias, write, subject="The system heartbeat change")


def _cadence_note(mode, seconds, beat):
    """What the editor says the staleness window becomes at this cadence."""
    window = 2 * int(seconds)
    ceiling_hours = (2 * MAX_SECONDS) // 3600
    if mode == "manual":
        lead = f"This cadence is manual ({int(seconds)} seconds)."
    else:
        lead = f"Empty follows the system heartbeat ({int(beat)} seconds)."
    return (
        f"{lead} Dataset coverage checks observations within {window} seconds at this cadence. "
        f"The ceiling is 24 hours, with a dataset coverage window of {ceiling_hours} hours."
    )


def _run_order(cursor, tenant):
    cursor.execute("""
        SELECT i.integration_key FROM public.collector_integration i
        JOIN public.tenancy_orgnode n ON n.id = i.org_node_id
        WHERE n.tenant_id = %s AND n.is_active AND i.enabled
        ORDER BY i.run_order, array_position(%s::text[], i.integration_key), i.integration_key
    """, (tenant.pk, list(DEFAULT_RUN_ORDER)))
    return [key for key, in cursor.fetchall()]


def scheduler_settings():
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        return {"beat_seconds": read_beat(cursor), "max_threads": read_max_threads(cursor)}


def snapshot_schedule_settings():
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        return read_snapshot_schedule(cursor).editor()


def set_snapshot_schedule(*, actor, tenant, daily, weekdays, value):
    _owner(actor, tenancy.root_of(tenant))
    alias = settings.AGORA_DB_ALIAS

    def write(cursor):
        tenancy.lock_tenant(tenant.pk)
        current = read_snapshot_schedule(cursor)
        try:
            schedule = edited_snapshot_schedule(daily, weekdays, value, current.zone)
        except ValueError as exc:
            raise PartnerError(str(exc)) from exc
        if (schedule.daily, schedule.days, schedule.local_time) != (
            current.daily, current.days, current.local_time
        ):
            cursor.execute("""
                UPDATE public.collector_snapshot_schedule
                SET daily = %s, weekdays = %s, anchor_utc = %s, zone_name = %s,
                    next_due = CASE WHEN next_due IS NULL THEN NULL ELSE %s END,
                    revision = revision + 1
            """, (schedule.daily, list(schedule.days), schedule.anchor_utc,
                  schedule.zone_name, schedule.next_after(utcnow())))

    configure_write(alias, write, subject="The snapshot schedule change")


def set_max_threads(*, actor, tenant, value):
    _owner(actor, tenancy.root_of(tenant))
    text = str(value).strip()
    if not text.isascii() or not text.isdecimal() or len(text) > 10 or not 1 <= int(text) <= 2147483647:
        raise PartnerError("Enter max threads as a positive whole number up to 2147483647.")
    alias = settings.AGORA_DB_ALIAS

    def write(cursor):
        tenancy.lock_tenant(tenant.pk)
        if int(text) != read_max_threads(cursor):
            tenancy.save_setting(tenant, tenancy.COLLECTOR_MAX_THREADS, str(int(text)), actor_id=actor.pk)

    configure_write(alias, write, subject="The max threads change")


def set_run_order(*, actor, tenant, keys):
    _owner(actor, tenancy.root_of(tenant))
    alias = settings.AGORA_DB_ALIAS

    def write(cursor):
        tenancy.lock_tenant(tenant.pk)
        current = _run_order(cursor, tenant)
        if len(keys) != len(current) or set(keys) != set(current):
            raise PartnerError("The integration list changed. Try reordering again.")
        if keys != current:
            _store_run_order(cursor, keys)

    configure_write(alias, write, subject="The integration run order change")


def _store_request_budget(cursor, key, raw):
    text = "" if raw is None else str(raw).strip()
    if not text.isdecimal() or len(text) > 7:
        raise PartnerError("Enter the request budget as a whole number of requests from 1 to 1000000.")
    number = int(text)
    if number < 1 or number > 1_000_000:
        raise PartnerError("Enter the request budget as a whole number of requests from 1 to 1000000.")
    cursor.execute(
        "UPDATE public.collector_integration SET request_budget = %s WHERE integration_key = %s",
        (number, key),
    )


def _store_failure_backoff(cursor, key, raw):
    text = "" if raw is None else str(raw).strip().lower()
    if text not in {"true", "false", "on", "off", "1", "0"}:
        raise PartnerError("Choose whether failure backoff is on.")
    cursor.execute(
        "UPDATE public.collector_integration SET failure_backoff = %s WHERE integration_key = %s",
        (text in {"true", "on", "1"}, key),
    )


def _store_run_order(cursor, keys):
    cursor.execute("""
        UPDATE public.collector_integration i SET run_order = ordered.position
        FROM unnest(%s::text[]) WITH ORDINALITY AS ordered(key, position)
        WHERE i.integration_key = ordered.key AND i.run_order IS DISTINCT FROM ordered.position
    """, (keys,))


def _cadence_plan(data, beat, mode):
    """An explicit blank returns a manual pin to Auto at the beat."""
    posted = data.get("cadence_seconds")
    if posted is None:
        return None
    if str(posted).strip() == "":
        if mode == "manual":
            return ("auto", beat, beat)
        return None
    try:
        seconds = require_seconds(posted)
    except ValueError:
        raise PartnerError(
            "Enter the cadence as a whole number of seconds from 1 to 86400, or leave it empty for Auto.",
        ) from None
    return ("manual", seconds)


def _store_cadence(cursor, key, plan):
    if plan is None:
        return
    if plan[0] == "auto":
        _, seconds, aligned = plan
        cursor.execute("""
            UPDATE public.collector_integration
            SET cadence_mode = 'auto', cadence_seconds = %s, aligned_beat_seconds = %s
            WHERE integration_key = %s
        """, (seconds, aligned, key))
        return
    _, seconds = plan
    cursor.execute("""
        UPDATE public.collector_integration
        SET cadence_mode = 'manual', cadence_seconds = %s
        WHERE integration_key = %s
    """, (seconds, key))


def _credential_names(key, declared, document):
    names = vault.credential_names(declared)
    if key in INTEGRATION_KEYS:
        return tuple(name for name in names if name not in QBO_LEGACY_ENV)
    if key in {"plaid", "plaid_demo"} and plaid.explicit_items(document) and plaid.item_ids(document):
        return plaid.credential_names(tuple(name for name in names if name != plaid.LEGACY_TOKEN), document)
    return names


def _configuration_fields(key, fields, document):
    if key in {"plaid", "plaid_demo"} and plaid.explicit_items(document) and plaid.item_ids(document):
        return tuple(name for name in fields if name != "PLAID_ITEM_ID")
    return fields


def _missing_settings(fields, document):
    return {name for name in fields if name not in OPTIONAL_SETTINGS and not str(document.get(name) or "").strip()}


def _missing_credentials(key, names, available):
    if any(_credential_required(key, name) and name not in available for name in names):
        return "Enter the required credentials."
    if key == "unifi_home" and "UNIFI_HOME_API_KEY" not in available and not (
        "UNIFI_HOME_USERNAME" in available and "UNIFI_HOME_PASSWORD" in available
    ):
        return "Enter the UniFi API key or both the username and password."
    return ""


def _credential_required(key, name):
    return key != "unifi_home"


def _settings_for_form(key, document, scope):
    if key == "unifi_home":
        return {**document, "UNIFI_HOME_SITE_IDS": ", ".join(scope_values(scope, "site"))}
    if key in {"plaid", "plaid_demo"} and plaid.explicit_items(document) and not plaid.item_ids(document):
        return {**document, "PLAID_ITEM_ID": ""}
    return document


def _onboarding_scope(key, document, current, scope):
    if key in {"plaid", "plaid_demo"} and plaid.explicit_items(document):
        if plaid.item_ids(document):
            return bind_scope(key, document, scope)
        # Setup provided the legacy Item fields for an empty item set.
        document.pop(plaid.ITEMS_SETTING)
    if key in ONBOARDING_SCOPE_SETTINGS:
        dimension, setting = ONBOARDING_SCOPE_SETTINGS[key]
        if document[setting] != current.get(setting) or not scope_values(scope, dimension):
            items = document[setting].split(",") if key in {"analytics", "square", "unifi_home"} else [document[setting]]
            identities = list(dict.fromkeys(item.strip() for item in items if item.strip()))
            if not identities:
                raise PartnerError("Enter at least one source identifier.")
            scope[dimension] = identities
    return bind_scope(key, document, scope)


def _qbo_seeded(cursor, key):
    cursor.execute("SELECT 1 FROM collector_secret.oauth_token WHERE integration_key = %s", (key,))
    return cursor.fetchone() is not None


@sensitive_variables("data", "pair")
def _seed_qbo(cursor, key, document, current, data):
    realm = document["QBO_REALM_ID"]
    if not REALM.fullmatch(realm) or document["QBO_ENVIRONMENT"] not in HOSTS:
        raise PartnerError("Enter a valid QuickBooks sandbox realm.")
    if _qbo_seeded(cursor, key):
        if realm != current.get("QBO_REALM_ID"):
            raise PartnerError("Use the realm of the existing QuickBooks OAuth pair.")
        return
    pair = {name: data.get(name, "").strip() for name, _ in (*QBO_TOKENS, *QBO_EXPIRIES)}
    pair["system"] = f"sandbox-{realm}"
    try:
        validate(pair)
        if not pair["access_token"] or expires_at(pair, "refresh_expires_at") <= timezone.now():
            raise ValueError
    except (ValueError, OverflowError):
        raise PartnerError("Enter both QuickBooks tokens and ISO 8601 expirations with a timezone. The refresh token must still be valid.") from None
    ciphertext = vault.cipher(os.environ).encrypt(json.dumps(pair).encode())
    cursor.execute("""
        INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
        VALUES (%s, %s) ON CONFLICT DO NOTHING
    """, (key, ciphertext))


@sensitive_variables("values", "value", "cipher")
def _write_credentials(cursor, key, values):
    if not values:
        return
    cipher = vault.cipher(os.environ)
    for name, value in values.items():
        if name == vault.ANALYTICS_KEY:
            try:
                parse_service_account(value)
            except ValueError:
                raise PartnerError("Enter valid Google Analytics service-account JSON.") from None
        cursor.execute("""
            INSERT INTO public.collector_credential (integration_key, name, ciphertext)
            VALUES (%s, %s, %s)
            ON CONFLICT (integration_key, name) DO UPDATE SET ciphertext = EXCLUDED.ciphertext, backported = false
        """, (key, name, cipher.encrypt(value.encode())))
