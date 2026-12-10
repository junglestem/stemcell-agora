from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.contrib.auth import update_session_auth_hash

from . import services
from .forms import ChangePasswordForm, LoginForm, ResetRequestForm, SetPasswordForm

# One fixed sentence for every failure: the page never says which part was wrong, or that the caller was throttled.
LOGIN_FAILED = "That email and password did not match an active account, or there have been too many attempts. Try again later."


def _safe_next(request, default="/"):
    target = request.POST.get("next") or request.GET.get("next") or ""
    ok = url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure())
    return target if ok else default


@never_cache
def login_view(request):
    reauth = request.GET.get("reauth") == "1"  # the issuer sets this for prompt=login / max_age: a signed-in user must sign in again
    if request.user.is_authenticated and not reauth:
        return redirect(_safe_next(request))
    form = LoginForm(request.POST or None)
    error = ""
    if request.method == "POST" and form.is_valid():
        user = services.authenticate_password(request, form.cleaned_data["email"], form.cleaned_data["password"])
        if user is not None:
            services.login(request, user)
            return redirect(_safe_next(request))
        error = LOGIN_FAILED
    return render(request, "accounts/login.html", {"form": form, "error": error, "next": request.GET.get("next", ""), "reauth": reauth})


@require_POST
def logout_view(request):
    services.logout(request)
    return redirect("accounts:login")


@never_cache
def reset_request(request):
    form = ResetRequestForm(request.POST or None)
    sent = False
    if request.method == "POST" and form.is_valid():
        services.request_password_reset(request, form.cleaned_data["email"])
        sent = True  # the same message whether or not the address is known
    return render(request, "accounts/reset_request.html", {"form": form, "sent": sent})


@never_cache
def set_password(request, uidb64, token):
    """Invite acceptance and password reset share this page: a single-use token proves control of the mailbox."""
    user = services.user_from_token(uidb64, token)
    if user is None:
        return render(request, "accounts/link_invalid.html", status=400)
    form = SetPasswordForm(request.POST or None, user=user)
    if request.method == "POST" and form.is_valid():
        services.set_password(user, form.cleaned_data["password"])
        return render(request, "accounts/password_set.html")
    return render(request, "accounts/set_password.html", {"form": form})


def _settings_page(request, form, done=False):
    return render(request, "accounts/settings.html", {"form": form, "done": done})


@login_required
@never_cache
def account_profile_view(request):
    """My Settings (Canopy's `account_profile_view` pattern): the signed-in user's own account page. Password change lives here."""
    return _settings_page(request, ChangePasswordForm(user=request.user))


@login_required
@never_cache
def change_password(request):
    """The password form's endpoint. It renders the My Settings page (a GET shows it, a POST re-shows it with the result), so
    the route keeps working and the form lives in one place."""
    form = ChangePasswordForm(request.POST or None, user=request.user)
    done = False
    if request.method == "POST" and form.is_valid():
        services.set_password(request.user, form.cleaned_data["password"])
        update_session_auth_hash(request, request.user)  # keep this session; every other session ends (the hash changed)
        done = True
        form = ChangePasswordForm(user=request.user)
    return _settings_page(request, form, done)
