"""Route the installed model groups, including Django's own Agora tables."""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connections

AGORA_APPS = frozenset({
    "accounts", "access", "auth", "breakglass", "commondata", "console", "contenttypes",
    "core", "intake", "locations", "logs", "notifications", "oauth2_provider", "oidc", "outbox",
    "rules", "sessions", "staticfiles", "tenancy", "units", "workflow",
})

WEB_ROLES = {
    "agora_app": "agora_app",
    "moab_ro": "moab_ro",
    "moab_app": "moab_app",
    "canopy_app": "canopy_app",
    "quickbooks_handoff": "agora_app",
}

COLLECTOR_TABLES = frozenset({
    "collector_integration", "collector_state", "collector_run", "collector_secret.oauth_token",
    '"collector_secret"."oauth_token"', "facts_endpoint", "facts_fact", "facts_record_current",
    "telemetry_measurement", "registry_device_seen",
})


class ModuleRouter:
    @staticmethod
    def alias(model):
        label = model._meta.app_label
        if (label == "commondata" and "agora_collector" in settings.DATABASES
                and model._meta.db_table in COLLECTOR_TABLES):
            return "agora_collector"
        # Share rows live on the audit connection. Routing stubs set app_label and
        # label only, so a missing label_lower is not the share model.
        if label in AGORA_APPS or getattr(model._meta, "label_lower", None) == "moab.pinnedviewshare":
            return settings.AGORA_DB_ALIAS
        if label == "moab_shared":
            return "moab_ro"
        if label == "moab" or label.startswith("moab_local_"):
            if settings.AGORA_DB_ALIAS == "default" and "moab_app" not in settings.DATABASES:
                return "default"
            return "moab_app"
        if label == "canopy" or label.startswith("canopy_"):
            # Same one-connection fallback Moab uses for moab_app: the test suite has a
            # single database, so canopy models ride it until CANOPY_APP_DATABASE_URL exists.
            if settings.AGORA_DB_ALIAS == "default" and "canopy_app" not in settings.DATABASES:
                return "default"
            return "canopy_app"
        raise ImproperlyConfigured(f"No database route for model {model._meta.label}")

    def db_for_read(self, model, **hints):
        return self.alias(model)

    def db_for_write(self, model, **hints):
        alias = self.alias(model)
        if alias == "moab_ro":
            raise ImproperlyConfigured("The Moab shared connection is read-only")
        for connection in connections.all(initialized_only=True):
            if connection.alias != alias and connection.in_atomic_block:
                raise ImproperlyConfigured("A module write crossed into another database transaction")
        return alias

    def allow_relation(self, obj1, obj2, **hints):
        if self.alias(obj1._meta.model) == self.alias(obj2._meta.model):
            return True
        labels = frozenset((obj1._meta.label_lower, obj2._meta.label_lower))
        return labels in (
            {"locations.location", "canopy_registry.gateway"},
            {"locations.location", "canopy_registry.twin"},
        )

    def allow_migrate(self, db, app_label, **hints):
        return db == "default"
