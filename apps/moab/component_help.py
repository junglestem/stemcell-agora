from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access.services import has_tenant_owner_tier

from . import help_examples
from .components import descriptors


@login_required
@never_cache
@require_safe
def component_library(request):
    """OpenUI component definitions, built for this request and not stored."""
    if not request.user.is_active or not has_tenant_owner_tier(request.user):
        raise Http404
    registry = descriptors.read_registry()
    groups = {surface: [] for surface in (*descriptors.SURFACES, "board")}
    for component in sorted(registry["components"], key=lambda item: item["name"]):
        surfaces = component.get("surfaces", ["composer"])
        component["surfaces"] = surfaces
        for group in ("board",) if component.get("layer") == "board" else surfaces:
            groups[group].append(component)
    return render(request, "moab/component_library.html", {
        "version": registry["version"],
        "count": len(registry["components"]),
        "groups": groups,
    })


@login_required
@never_cache
@require_safe
def dashboard_examples(request):
    """Worked prompts for an exact dashboard, rendered for this request and not stored."""
    if not request.user.is_active or not has_tenant_owner_tier(request.user):
        raise Http404
    return render(request, "moab/dashboard_examples.html", {"examples": help_examples.EXAMPLES})
