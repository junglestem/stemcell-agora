from django.apps import AppConfig


class MoabConfig(AppConfig):
    name = "apps.moab"

    def ready(self):
        from .documents.sources import PROVIDER
        from .integrations import register_provider

        register_provider(PROVIDER)
