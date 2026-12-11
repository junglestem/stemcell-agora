from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.tenancy import services as tenancy

from . import services

SESSION_ERROR = "subscriptions_error"  # read back (and cleared) by the subscriptions_section tag


@never_cache
@require_safe
def events_panel(request):
    """The events panel's body, an HTMX fragment for #rb-events-panel. Signed-in only: an expired session gets a bare 401, which HTMX
    does not swap in, rather than a redirect that would draw the sign-in page inside the panel."""
    if not request.user.is_authenticated:
        return HttpResponse(status=401)
    tenant = tenancy.deployment_tenant()
    panel = services.events_for(request.user, tenant) if tenant else services.Panel(False, False, [])
    return render(request, "notifications/_events_panel.html", {"permitted": panel.permitted, "subscribed": panel.subscribed, "events": panel.events})


@never_cache
@login_required
@require_POST
def save_subscriptions(request):
    """The My Settings subscription form's endpoint: set the signed-in person's own per-site subscriptions, then go back to My Settings.
    Like the password form's endpoint it is POST-only; the controls themselves are drawn by the `subscriptions_section` tag."""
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
            request.session[SESSION_ERROR] = str(exc)
    return redirect(reverse("accounts:account_profile_view") + "#subscriptions")
