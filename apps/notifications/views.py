from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.tenancy import services as tenancy

from . import services


@never_cache
@login_required
@require_safe
def events(request):
    tenant = tenancy.deployment_tenant()
    panel = services.events_for(request.user, tenant) if tenant else services.Panel(False, False, [])
    return render(request, "notifications/events.html", {
        "permitted": panel.permitted, "subscribed": panel.subscribed, "events": panel.events,
    })


@never_cache
@login_required
@require_POST
def save_subscriptions(request):
    """POST-only opt-in for the signed-in person. The hard-coded settings grid no longer calls this.
    Existing rows still decide which business events the panel shows."""
    tenant = tenancy.deployment_tenant()
    if tenant:
        sites = services.subscribable_sites(request.user, tenant)
        current = services.subscriptions_of(request.user, tenant)
        wanted_values = set(request.POST.getlist("sub"))
        try:
            for node in sites:
                for key, _label in services.NotificationEvent.TYPES:
                    wanted = f"{node.pk}:{key}" in wanted_values
                    if wanted != current.get((node.pk, key), False):
                        services.set_subscription(request.user, node, key, enabled=wanted)
        except services.SubscriptionError as exc:
            return HttpResponse(str(exc), status=400)
    return redirect("accounts:account_profile_view")
