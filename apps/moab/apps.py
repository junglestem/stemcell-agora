from django.apps import AppConfig


class MoabConfig(AppConfig):
    name = "apps.moab"

    def ready(self):
        from config.sharelog import install_share_log_filter

        from .documents.sources import PROVIDER
        from .integrations import register_provider
        from .read_models import staged, websites

        install_share_log_filter()
        register_provider(PROVIDER)
        websites.register()
        staged.register()
