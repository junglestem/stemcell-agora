from django.apps import AppConfig


class AccessConfig(AppConfig):
    name = "apps.access"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import catalog

        catalog.load()  # a broken catalog fails at startup, not at the first grant
