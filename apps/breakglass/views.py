from functools import wraps

from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.oidc import services as oidc
from apps.outbox import services as outbox

from . import services
from .models import BreakGlassEvent

GENERIC_FAILURE = "Those credentials were not accepted."


def breakglass_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not services.active_session(request):
            return redirect("breakglass:login")
        return view(request, *args, **kwargs)

    return never_cache(wrapper)


@never_cache
def login(request):
    error = ""
    if request.method == "POST":
        account = services.authenticate(request, request.POST.get("username", ""), request.POST.get("password", ""))
        if account is not None:
            services.start_session(request, account)
            return redirect("breakglass:home")
        error = GENERIC_FAILURE
    return render(request, "breakglass/login.html", {"error": error})


@require_POST
def logout(request):
    services.end_session(request)
    return redirect("breakglass:login")


@breakglass_required
def home(request):
    return render(request, "breakglass/home.html", {
        "triage": oidc.triage(), "status": services.status(), "outbox_pending": outbox.pending_count(), "outbox_dead": outbox.dead_count(),
        "events": BreakGlassEvent.objects.all()[:15],
    })


@breakglass_required
def clients(request):
    services.record("action", request, what="view clients")
    return render(request, "breakglass/clients.html", {"clients": oidc.list_clients()})


@require_POST
@breakglass_required
def rotate_secret(request, client_id):
    try:
        secret = oidc.rotate_client_secret(client_id)
    except oidc.ClientConfigError as exc:
        raise Http404(str(exc)) from exc
    services.record("action", request, what="rotate client secret", client=client_id)
    services.alert("client secret rotated", f"Break-glass rotated the secret of OIDC client {client_id}.")
    return render(request, "breakglass/secret.html", {"client_id": client_id, "secret": secret})


@require_POST
@breakglass_required
def set_redirects(request, client_id):
    uris = request.POST.get("redirect_uris", "").split()
    try:
        saved = oidc.set_redirect_uris(client_id, uris)
    except oidc.ClientConfigError as exc:
        return render(request, "breakglass/clients.html", {"clients": oidc.list_clients(), "error": str(exc), "error_client": client_id}, status=400)
    services.record("action", request, what="set redirect uris", client=client_id, uris=saved)
    services.alert("client redirect URIs changed", f"Break-glass changed the redirect URIs of OIDC client {client_id}.")
    return redirect(reverse("breakglass:clients"))
