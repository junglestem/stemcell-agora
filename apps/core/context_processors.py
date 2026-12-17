from django.conf import settings

from . import suite


def instance(request):
    return {"instance_name": settings.AGORA_INSTANCE_NAME}


def chrome(request):
    """Shell chrome. The suite icon bar is a signed-in surface only (owner ruling, Dec 7, 2026): for an anonymous viewer
    nothing here is set, so no template can render it by accident."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        "suite_bar": suite.icon_bar(suite.own_origin(request), current=suite.current_app(request)),
        "chrome_user": {"name": user.get_full_name() or user.email, "email": user.email},
        "logout_url": getattr(settings, "LOGOUT_PATH", "/logout/"),
    }
