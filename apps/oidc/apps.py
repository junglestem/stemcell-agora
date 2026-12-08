from django.apps import AppConfig


class OidcConfig(AppConfig):
    name = "apps.oidc"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from apps.core.signals import user_deactivated

        from . import checks  # noqa: F401  (registers the deploy checks)
        from .services import revoke_user_tokens

        user_deactivated.connect(lambda sender, user_id, **kw: revoke_user_tokens(user_id), weak=False, dispatch_uid="oidc-revoke-on-deactivate")
