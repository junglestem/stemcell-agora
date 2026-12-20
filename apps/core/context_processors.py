from django.conf import settings


def instance(request):
    return {"instance_name": settings.AGORA_INSTANCE_NAME}


def logo_theme(request):
    """The deployment tenant's generated accent family, when it has one. Empty for every other tenant."""
    from apps.core.logo_theme import deployment_style

    css, label = deployment_style()
    return {"logo_theme_css": css, "logo_theme_label": label}


def favicon(request):
    return {"door_favicon": {
        "href": "core/img/favicon-32.png", "type": "image/png",
        "sizes": "32x32", "apple": "core/img/apple-touch-icon.png",
    }}


def person_initials(name):
    """Two letters when the person has more than one name part; otherwise the first letter."""
    parts = [part for part in (name or "").split() if any(character.isalnum() for character in part)]
    if not parts:
        return "?"
    if len(parts) == 1:
        token = parts[0].split("@", 1)[0]
        return (token[:1] or "?").upper()
    return (parts[0][:1] + parts[-1][:1]).upper()


def chrome(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    name = user.get_full_name() or user.email
    return {"chrome_user": {"name": name, "email": user.email, "initials": person_initials(name)}}
