"""Run the sidecar first enable and the Plaid and Home Assistant batteries.

This is the one-off on the process that has jungleSTEM's composer settings and
staged reader. It uses the sidecar save and Auto-tune actions, then the same
claim and battery as the web loop. It does not invent a winner. The report is
one JSON line per result, marked HANDOFF_RESULT, and contains scores only.
"""
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from apps.moab.deployed_tune import (
    AUTO_TUNE, enable_payload, first_enable_choice, never_tuned_gaps, readiness, score_record,
)
from apps.moab.management.commands.run_model_bakeoff import LOCK_KEY, _try_lock, _unlock
from apps.moab.model_bakeoff import _claim, _run_one, _write_pending

MARKER = "HANDOFF_RESULT"


class Command(BaseCommand):
    help = "Run a first enable and the Plaid and Home Assistant tunes on the web layout."

    def handle(self, **options):
        runtime = _runtime()
        self._emit({"kind": "runtime", **runtime})
        if runtime["blocker"]:
            raise CommandError(runtime["blocker"])
        connection = connections[settings.AGORA_DB_ALIAS]
        if not _try_lock(connection):
            self._emit({"kind": "runtime", **runtime, "blocker": "bakeoff_lock"})
            raise CommandError("bakeoff_lock")
        failed = False
        try:
            rows = _rows(connection)
            choice = first_enable_choice(rows)
            self._emit({
                "kind": "plan",
                "first_enable": choice,
                "auto_tune": list(AUTO_TUNE),
                "never_tuned_gaps": never_tuned_gaps(rows),
            })
            if choice is None:
                failed = True
            else:
                failed = self._entry(connection, rows, choice, "first_enable") or failed
            by_key = {row["key"]: row for row in rows}
            for key in AUTO_TUNE:
                if key not in by_key:
                    self._emit({
                        "kind": "entry", "entry": "auto_tune", "integration": key,
                        "applied": False, "reason": "missing_row",
                    })
                    failed = True
                    continue
                failed = self._entry(connection, rows, key, "auto_tune") or failed
        finally:
            _unlock(connection)
        if failed:
            raise CommandError("deployed tune did not finish every entry")

    def _entry(self, connection, rows, key, entry):
        from apps.access import services as access
        from apps.commondata.partner_integrations import PartnerError, change_partner
        from apps.tenancy import services as tenancy

        owner = access.deployment_owner()
        node = tenancy.root_of(tenancy.deployment_tenant())
        row = next(item for item in rows if item["key"] == key)
        action = "save" if entry == "first_enable" else "auto_tune"
        data = enable_payload(row) if entry == "first_enable" else {}
        try:
            change_partner(actor=owner, node=node, key=key, action=action, data=data)
        except PartnerError as exc:
            self._emit({
                "kind": "entry", "entry": entry, "integration": key,
                "applied": False, "reason": str(exc) or "partner",
            })
            return True
        claimed = _claim(connection, key)
        if claimed is None:
            self._emit({
                "kind": "entry", "entry": entry, "integration": key,
                "applied": False, "reason": "not_due",
            })
            return True
        generation, clear_generation = claimed
        try:
            document = _run_one(connection, key, generation, clear_generation)
        except Exception as exc:
            _write_pending(connection, key, type(exc).__name__, generation)
            self._emit({
                "kind": "entry", "entry": entry, "integration": key,
                "applied": False, "reason": type(exc).__name__,
            })
            return True
        record = score_record(document)
        self._emit({"kind": "entry", "entry": entry, "integration": key, **record})
        return not record["applied"]

    def _emit(self, payload):
        self.stdout.write(MARKER + " " + json.dumps(payload, sort_keys=True, separators=(",", ":")))
        self.stdout.flush()


def _runtime():
    from apps.moab import composer_client as composer
    from apps.moab.model_bakeoff import _blocker

    alias = settings.AGORA_DB_ALIAS
    blocker = None
    db_role = ""
    reader_role = ""
    if alias != "agora_app":
        blocker = "owner_reads_unavailable"
    elif not composer.configured():
        blocker = "composer_not_configured"
    elif "moab_ro" not in connections:
        blocker = "staged_reads_unavailable"
    else:
        try:
            with connections["agora_app"].cursor() as cursor:
                cursor.execute("SELECT current_user")
                db_role = cursor.fetchone()[0]
            with connections["moab_ro"].cursor() as cursor:
                cursor.execute("SELECT current_user")
                reader_role = cursor.fetchone()[0]
        except Exception as exc:
            blocker = type(exc).__name__
        else:
            if db_role != "agora_app":
                blocker = "owner_reads_unavailable"
            elif reader_role != "moab_ro":
                blocker = "staged_reads_unavailable"
            else:
                blocker = _blocker()
    return {
        "db_role": db_role,
        "reader_role": reader_role,
        "composer_configured": bool(composer.configured()),
        "blocker": blocker,
    }


def _rows(connection):
    from apps.commondata.collector import vault
    from apps.commondata.management.commands.seed_collector_config import INTEGRATIONS
    from apps.commondata.partner_integrations import CATALOG, _document

    catalog = {key: (credentials, fields, domain) for key, credentials, fields, domain in INTEGRATIONS}
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT integration_key, enabled, tune_state, COALESCE(department_code, ''), settings
            FROM public.collector_integration
            ORDER BY integration_key
        """)
        stored_rows = cursor.fetchall()
        rows = []
        for key, enabled, tune_state, department, document in stored_rows:
            if key not in catalog:
                continue
            credentials, fields, domain = catalog[key]
            names = vault.credential_names(credentials)
            stored = set(vault.stored_credentials(cursor, key, names)) if names else set()
            settings_doc = _document(document) or {}
            missing_credentials, missing_settings = readiness(key, stored, settings_doc)
            rows.append({
                "key": key,
                "enabled": bool(enabled),
                "tune_state": tune_state or "never",
                "department": department,
                "catalog_department": domain,
                "fields": CATALOG[key][1],
                "settings": settings_doc if isinstance(settings_doc, dict) else {},
                "ready": not missing_credentials and not missing_settings,
                "missing_credentials": missing_credentials,
                "missing_settings": missing_settings,
            })
    return rows
