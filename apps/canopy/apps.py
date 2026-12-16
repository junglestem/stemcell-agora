from django.apps import AppConfig


class CanopyConfig(AppConfig):
    name = "apps.canopy"
    # The router's canopy group. Gateway and Twin are canopy_registry.* so they may
    # reference locations.Location (config.db_router.ModuleRouter.allow_relation).
    label = "canopy_registry"
    verbose_name = "Canopy"
