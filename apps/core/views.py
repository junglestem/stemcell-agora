from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import FileResponse, Http404, HttpResponsePermanentRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from config.route_compat import redirect_to

from . import guides
from .floorplan import FLOORPLAN_EXPORT, floorplan_provenance
from .wiki_provenance import wiki_provenance, wiki_stamp


def healthz(request, **kwargs):
    """Liveness + database reachability for the app itself."""
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})


@never_cache
@login_required
@require_safe
def app_help_view(request, **kwargs):
    if not request.user.is_active:
        raise Http404
    return render(request, "core/help.html")


@never_cache
@login_required
@require_safe
def wiki_index(request, *, owner_check, integration_catalog):
    if integration_catalog is None or not owner_check(request.user):
        raise Http404
    documents = (
        ("Data Dictionary", "core:schema_dictionary", wiki_stamp("dictionary")),
        ("Schema", "core:schema_maps", wiki_stamp("schema")),
        ("Projections", "core:wiki_projections", wiki_stamp("projections")),
        ("Floorplan", "core:wiki_floorplan", floorplan_provenance()),
        ("Component Library", "component_library", wiki_stamp("components")),
        ("Dashboard Examples", "dashboard_examples", wiki_stamp("dashboards")),
        ("Style Guide", "style_guide", wiki_stamp("style")),
    )
    return render(request, "core/wiki.html", {
        "documents": documents,
        "index_stamp": wiki_provenance().get("index"),
    })


@never_cache
@require_safe
def wiki_floorplan(request, *, owner_check, integration_catalog):
    if integration_catalog is None or not owner_check(request.user):
        raise Http404
    return FileResponse(FLOORPLAN_EXPORT.open("rb"), content_type="text/html; charset=utf-8")


@never_cache
@login_required
@require_safe
def schema_dictionary(request, *, owner_check, integration_catalog):
    return _wiki_metadata(request, owner_check, integration_catalog, guides.dictionary_sections, "core/dictionary.html")


@never_cache
@login_required
@require_safe
def schema_maps(request, *, owner_check, integration_catalog):
    return _wiki_metadata(request, owner_check, integration_catalog, guides.schema_sections, "core/schema_maps.html")


@never_cache
@require_safe
def wiki_projections(request, *, owner_check, integration_catalog):
    return _wiki_metadata(request, owner_check, integration_catalog, guides.projection_sections, "core/projections.html")


def _wiki_metadata(request, owner_check, integration_catalog, sections, template):
    if integration_catalog is None or not owner_check(request.user):
        raise Http404
    try:
        integrations = integration_catalog()
    except DatabaseError:
        integrations = ()
        unavailable = True
    else:
        unavailable = False
    return render(request, template, {
        "sections": sections(integrations),
        "unavailable": unavailable,
    })


def old_help(request, **kwargs):
    return HttpResponsePermanentRedirect(reverse("core:app_help_view"))


def legacy_help(request, **kwargs):
    return redirect_to(request, "core:app_help_view")


@never_cache
@login_required
@require_safe
def legacy_dictionary(request, *, owner_check, integration_catalog):
    if integration_catalog is None or not owner_check(request.user):
        raise Http404
    return redirect_to(request, "core:schema_dictionary")


def permission_denied(request, exception=None):
    return render(request, "core/error.html", {"title": "Not permitted", "message": "You do not have access to this."}, status=403)


def not_found(request, exception=None):
    return render(request, "core/error.html", {"title": "Not found", "message": "There is nothing here."}, status=404)
