from django.conf import settings


def instance(request):
    return {"instance_name": settings.AGORA_INSTANCE_NAME}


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


def theme_lock(request):
    """Public intake keeps the anonymous mode. Console intake keeps the viewer's stored mode.

    theme.js applies the mode from localStorage ("agora-theme") before first paint. No stored
    value means system, which follows prefers-color-scheme. data-theme-lock="default" on <html>
    is that same path: ignore a stored light or dark choice, and do not write one. Admin url
    names start with admin_; the login page is a separate candidate.
    """
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", "") or ""
    locked = getattr(match, "app_name", "") == "intake" and not name.startswith("admin")
    return {"theme_locked_default": locked}


def chrome(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    name = user.get_full_name() or user.email
    return {"chrome_user": {"name": name, "email": user.email, "initials": person_initials(name)}}
