from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from apps.tenancy import services as tenancy

from . import services


@never_cache
@require_safe
def events_panel(request):
    """The events panel's body, an HTMX fragment for #rb-events-panel. Signed-in only: an expired session gets a bare 401, which HTMX
    does not swap in, rather than a redirect that would draw the sign-in page inside the panel."""
    if not request.user.is_authenticated:
        return HttpResponse(status=401)
    tenant = tenancy.deployment_tenant()
    panel = services.events_for(request.user, tenant) if tenant else services.Panel(False, False, False, [])
    return render(request, "notifications/_events_panel.html", {"permitted": panel.permitted, "silenced": panel.silenced, "subscribed": panel.subscribed, "events": panel.events})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def profile(request):
    """The signed-in person's notification settings: the bell (master switch) and their per-site subscriptions. Always about themselves."""
    tenant = tenancy.deployment_tenant()
    sites = services.subscribable_sites(request.user, tenant) if tenant else []
    error = ""
    if request.method == "POST":
        if request.POST.get("action") == "bell":
            services.set_bell(request.user, on=request.POST.get("bell") == "on")
        elif request.POST.get("action") == "subscriptions" and tenant:
            site_by_id = {str(n.pk): n for n in sites}
            current = services.subscriptions_of(request.user, tenant)
            try:
                for node in sites:
                    for key, _label in services.NotificationEvent.TYPES:
                        wanted = f"{node.pk}:{key}" in request.POST.getlist("sub")
                        if wanted != current.get((node.pk, key), False):
                            services.set_subscription(request.user, site_by_id[str(node.pk)], key, enabled=wanted)
            except services.SubscriptionError as exc:
                error = str(exc)
        if not error:
            return redirect("notifications:profile")
    current = services.subscriptions_of(request.user, tenant) if tenant else {}
    rows = [{"node": n, "cells": [{"key": k, "label": label, "value": f"{n.pk}:{k}", "on": current.get((n.pk, k), False)} for k, label in services.NotificationEvent.TYPES]} for n in sites]
    return render(request, "notifications/profile.html", {"rows": rows, "types": services.NotificationEvent.TYPES, "bell_on": not services.bell_paused(request.user), "error": error})
