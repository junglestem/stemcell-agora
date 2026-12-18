from django.conf import settings


def instance(request):
    return {"instance_name": settings.AGORA_INSTANCE_NAME}


def favicon(request):
    return {"door_favicon": {
        "href": "core/img/favicon-32.png", "type": "image/png",
        "sizes": "32x32", "apple": "core/img/apple-touch-icon.png",
    }}


def chrome(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"chrome_user": {"name": user.get_full_name() or user.email, "email": user.email}}
