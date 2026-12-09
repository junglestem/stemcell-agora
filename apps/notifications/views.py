from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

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
    permitted, events = services.events_for(request.user, tenant) if tenant else (False, [])
    return render(request, "notifications/_events_panel.html", {"permitted": permitted, "events": events})
