from django.apps import AppConfig
from django.core.checks import Error, register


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


@register()
def dictionary_metadata(app_configs=None, **kwargs):
    if app_configs is not None and not any(config.name == MoabConfig.name for config in app_configs):
        return []
    from .integrations import declaration_metadata_errors

    return [Error(message, id="moab.E001") for message in declaration_metadata_errors()]
