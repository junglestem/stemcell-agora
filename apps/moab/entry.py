"""The Moab door uses the instance account and session."""
import json
import math
from functools import wraps
from pathlib import Path

from django import forms
from django.contrib.auth import update_session_auth_hash
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_safe, require_POST, require_http_methods
from django.views.static import serve

from apps.access import services as access
from apps.accounts import services as accounts

from apps.tenancy import services as tenancy

from . import composer_client, document_views, integrations, mentalbreak, query_views
from .boards.models import UserPreference
from .documents import services as documents
from .leaderboard import services as leaderboard
from .models import KioskSetting

KIOSK_KEY = "moab_kiosk"
GAME_ROOT = Path(__file__).parent / "mentalbreak"
RESET_UNAVAILABLE = "Could not complete that right now. Try again later."


def _authority(user):
    if user.is_authenticated and user.is_active:
        return access.access_resolver().access_for(user.pk)
    return None, {}


def _entitled(user):
    tenant = tenancy.deployment_tenant()
    return bool(tenant and tenant.is_active and user.is_authenticated and user.is_active
                and accounts.has_active_membership(user, tenant)
                and _authority(user)[1].get("view"))


def kiosk_enabled():
    return KioskSetting.objects.filter(pk=1, enabled=True).exists()


def require_entry(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.user.is_authenticated:
            if not _entitled(request.user):
                raise PermissionDenied
        elif not (request.session.get(KIOSK_KEY) and kiosk_enabled()):
            request.session.pop(KIOSK_KEY, None)
            return redirect("shell:login")
        return view(request, *args, **kwargs)
    return wrapped


class SignInForm(forms.Form):
    email = forms.EmailField(max_length=254)
    password = forms.CharField(strip=False)


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters("password")
def login(request):
    request.session.pop(KIOSK_KEY, None)
    if request.user.is_authenticated:
        return redirect("shell:index")
    form = SignInForm(request.POST if request.method == "POST" else None)
    message = ""
    if form.is_bound:
        message = "Those credentials were not accepted."
        if form.is_valid():
            user = accounts.authenticate_password(request, **form.cleaned_data)
            if user is not None and _entitled(user):
                accounts.login(request, user)
                return redirect("shell:index")
    return render(request, "shell/login.html", {
        "kiosk_on": kiosk_enabled(), "message": message, "reset_unavailable": RESET_UNAVAILABLE,
    })


@never_cache
@require_POST
@sensitive_post_parameters("code", "new_password", "confirm_password")
def login_reset(request, step):
    return _reset_password(request, step, request.POST.get("email", "").strip())


@never_cache
@require_entry
@require_safe
def settings_page(request):
    if not request.user.is_authenticated:
        raise PermissionDenied
    return render(request, "shell/settings.html", {
        "account_email": request.user.email,
        "scope": document_views.scope_for(request.user),
        "reset_unavailable": RESET_UNAVAILABLE,
    })


@never_cache
@require_entry
@require_POST
@sensitive_post_parameters("code", "new_password", "confirm_password")
def settings_password(request, step):
    if not request.user.is_authenticated:
        raise PermissionDenied
    return _reset_password(request, step, request.user.email, keep_session=True)


def _reset_password(request, step, email, *, keep_session=False):
    if step not in {"request", "validate", "complete"}:
        raise Http404
    code = request.POST.get("code", "")[:1024]
    password = request.POST.get("new_password", "")
    policy = {"audience": "moab", "entitled": _entitled}
    if not email:
        return _invalid("Enter your email address.")
    if step == "request":
        accounts.request_reset_code(email, app_name="Moab", **policy)
        return JsonResponse({"status": "accepted", "message": "If that address belongs to an account that can use Moab, a code is on its way."})
    if not code.strip():
        return _invalid("Enter the code from the email.")
    try:
        if step == "validate":
            accounts.check_reset_code(email, code=code, **policy)
            return JsonResponse({"status": "valid"})
        if not password:
            return _invalid("Enter a new password.")
        if password != request.POST.get("confirm_password"):
            return _invalid("The two passwords do not match.")
        if len(password) > 1024:
            return _invalid("That password is too long.", error="invalid_password")
        accounts.complete_reset(email, code=code, new_password=password, **policy)
    except accounts.ResetCodeInvalid:
        return _invalid("That code did not work. Check it, or ask for a new one.", error="invalid_code")
    except accounts.PasswordRejected as exc:
        return _invalid(" ".join(exc.messages) or "That password was not accepted.", error="invalid_password")
    message = "Your password has been changed."
    if keep_session:
        request.user.refresh_from_db(fields=["password"])
        update_session_auth_hash(request, request.user)
    else:
        message += " Sign in."
    return JsonResponse({"status": "ok", "message": message})


def _invalid(message, error="invalid_request"):
    return JsonResponse({"error": error, "message": message}, status=400)


@require_POST
def logout(request):
    accounts.logout(request)
    return redirect("shell:login")


@never_cache
@require_safe
def kiosk_state(request):
    return JsonResponse({"enabled": kiosk_enabled()})


@require_POST
def kiosk_enter(request):
    if not kiosk_enabled():
        return redirect("shell:login")
    accounts.logout(request)
    request.session[KIOSK_KEY] = True
    return redirect("shell:index")


@require_POST
@require_entry
def kiosk_setting(request):
    if _authority(request.user)[0] not in {"tenant_owner", "tenant_admin"}:
        raise PermissionDenied
    try:
        enabled = json.loads(request.body).get("enabled")
    except (ValueError, AttributeError):
        enabled = None
    if not isinstance(enabled, bool):
        return _invalid("enabled must be true or false")
    KioskSetting.objects.update_or_create(pk=1, defaults={
        "enabled": enabled, "changed_by_sub": str(request.user.pk), "changed_at": timezone.now(),
    })
    return JsonResponse({"enabled": enabled})


def _party_available(user):
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return False
    if user.is_authenticated and access.is_owner(user, tenant):
        return True
    owners = {str(owner.pk) for owner in access.users_with("agora.tenant_owner", tenancy.root_of(tenant))}
    enabled = {
        sub for sub, values in UserPreference.objects.filter(user_sub__in=owners).values_list("user_sub", "values")
        if values.get("party") is True
    }
    return bool(owners) and owners == enabled


def require_party(view):
    @require_entry
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not _party_available(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


def _preferences(user):
    if not user.is_authenticated:
        return {}
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first() or {}
    if not _party_available(user):
        return {**values, "party": False}
    return values


@require_entry
@require_http_methods(["GET", "POST"])
def preferences(request):
    if not request.user.is_authenticated:
        raise PermissionDenied
    if request.method == "GET":
        return JsonResponse({"preferences": _preferences(request.user)})
    try:
        payload = json.loads(request.body)
        values = payload["values"]
        only_unset = payload.get("only_unset", False)
    except (ValueError, KeyError, TypeError):
        return _invalid("send values as an object, and only_unset as true or false")
    if not isinstance(values, dict) or not isinstance(only_unset, bool):
        return _invalid("send values as an object, and only_unset as true or false")
    allowed = {}
    if values.get("theme") in ("system", "light", "dark"):
        allowed["theme"] = values["theme"]
    if isinstance(values.get("display_theme"), str) and values["display_theme"] in DISPLAY_THEMES:
        allowed["display_theme"] = values["display_theme"]
    if isinstance(values.get("party"), bool):
        if values["party"] and not _party_available(request.user):
            raise PermissionDenied
        allowed["party"] = values["party"]
    volume = values.get("game_volume")
    if (isinstance(volume, dict) and set(volume) == {"level", "muted"}
            and type(volume["level"]) is int and 0 <= volume["level"] <= 10
            and isinstance(volume["muted"], bool)):
        allowed["game_volume"] = volume
    position = values.get("eraser_position")
    if isinstance(position, dict) and set(position) == {"x", "y"} and all(
        type(value) in (int, float) and -100_000 <= value <= 100_000 and math.isfinite(value)
        for value in position.values()
    ):
        allowed["eraser_position"] = {key: round(value, 1) for key, value in position.items()}
    alias = router.db_for_write(UserPreference)
    with transaction.atomic(using=alias):
        row, _ = UserPreference.objects.select_for_update().get_or_create(user_sub=str(request.user.pk))
        if only_unset:
            allowed = {key: value for key, value in allowed.items() if key not in row.values}
        row.values.update(allowed)
        row.save(update_fields=["values", "updated_at"])
    return JsonResponse({"preferences": _preferences(request.user)})


INTEGRATION_NAMES = {
    "analytics": "Analytics", "cpanel": "cPanel", "github": "GitHub", "godaddy": "GoDaddy",
    "homeassistant": "Home Assistant", "nodered": "Node-RED", "plaid": "Plaid", "porkbun": "Porkbun",
    "prism": "PRISM", "proxmox": "Proxmox", "quickbooks": "QuickBooks", "render": "Render",
    "square": "Square", "unifi_home": "UniFi Home", "websites": "Websites",
}
ICON_NAMES = {"godaddy": "domains", "cpanel": "hosting", "porkbun": "registrar", "unifi_home": "unifi"}
ON_DARK_ICONS = {"prism", "square", "github", "render", "godaddy", "plaid", "proxmox"}


def integration_mark(key):
    name = ICON_NAMES.get(key, key)
    extension = "png" if key == "prism" else "svg"
    return {
        "key": key,
        "name": INTEGRATION_NAMES[key],
        "icon": f"shell/img/integrations/{name}.{extension}",
        "on_dark": key in ON_DARK_ICONS,
        "hue": 7,
    }


DISPLAY_THEMES = {"standard": "Standard", "showcase": "Showcase", "editorial": "Editorial", "compact": "Compact"}


@require_entry
@require_safe
def guide_viewer(request, *, overview=False):
    return render(request, "shell/guide_fragment.html", {
        "overview": overview,
        "sources": integrations.catalog(document_views.scope_for(request.user)) if overview else (),
    })


@never_cache
@require_entry
@require_safe
def index(request):
    account = request.user.is_authenticated
    tier, _ = _authority(request.user)
    saved = _preferences(request.user)
    scope = document_views.scope_for(request.user)
    offered = {item["key"]: item for item in integrations.available(scope)}
    tiles = []
    for key, name in INTEGRATION_NAMES.items():
        if key not in scope.integration_keys:
            continue
        item = offered.get(key)
        tiles.append({
            **integration_mark(key), "default_name": name, "title": item["description"] if item else "Query reader unavailable",
            "state": "ready" if item else "unavailable",
            "demo": scope.public_only and key in {"plaid", "quickbooks", "websites"},
        })
    pins = query_views.shelf(scope.owner_sub) if account else []
    for pin in pins:
        pin["marks"] = [integration_mark(key) for key in pin["sources"] if key in scope.integration_keys and key in INTEGRATION_NAMES]
    return render(request, "shell/game_shell.html", {
        "selector": {
            "integrations": tiles, "saved_views": account,
            "views": pins,
        } if tiles or account else None,
        "signed_in": account,
        "username": request.user.name if account else "jungleSTEM Demo",
        "is_admin": tier in {"tenant_owner", "tenant_admin"},
        "kiosk_on": kiosk_enabled(),
        "party_gated": not _party_available(request.user),
        "party": saved.get("party", False) if account else None,
        "preferences": {"values": saved},
        "email": request.user.email if account else "",
        "theme_choices": (("system", "System"), ("light", "Light"), ("dark", "Dark")),
        "display_theme": saved.get("display_theme", "showcase"),
        "display_theme_choices": DISPLAY_THEMES.items(),
        "documents": document_views.drawer_for(scope),
        "disk_label": documents.disk_label(request.user.name if account else "jungleSTEM Demo"),
        "mentalbreak": mentalbreak.shelf(),
        "composer": {"configured": composer_client.configured()},
        "arcade": {
            **leaderboard.drawer_state(str(request.user.pk) if account else ""),
            "mode": "account" if account else "demo",
        },
    })


@never_cache
@require_party
@require_safe
@xframe_options_sameorigin
def game_asset(request, path):
    return serve(request, path, document_root=GAME_ROOT)
