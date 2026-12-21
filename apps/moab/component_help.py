from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .components import descriptors


@login_required
@never_cache
@require_safe
def component_library(request):
    """OpenUI component definitions, built for this request and not stored."""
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
