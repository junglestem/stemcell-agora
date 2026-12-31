from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import Http404, HttpResponsePermanentRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from config.route_compat import redirect_to

from . import guides


def healthz(request, **kwargs):
    """Liveness + database reachability for the app itself."""
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})


@never_cache
@login_required
@require_safe
def app_help_view(request, *, owner_check=None, integration_catalog=None, schema_catalog=None):
    if not request.user.is_active:
        raise Http404
    owner = owner_check is not None and owner_check(request.user)
    return render(request, "core/help.html", {
        "system_guide": integration_catalog is not None and owner,
        "owner": owner,
        "schema_maps": schema_catalog is not None,
    })


@never_cache
@login_required
@require_safe
def schema_dictionary(request, *, owner_check=None, integration_catalog=None, schema_catalog=None):
    """Render request-time declarations for the current audience."""
    if not request.user.is_active:
        raise Http404
    if integration_catalog is None:
        return render(request, "core/schema.html", {"entries": guides.schema_dictionary()})
    full = owner_check(request.user)
    try:
        integrations = integration_catalog()
    except DatabaseError:
        integrations = ()
        unavailable = True
    else:
        unavailable = False
    return render(request, "core/dictionary.html", {
        "sections": guides.dictionary_sections(integrations, full=full),
        "full": full,
        "unavailable": unavailable,
    })


@never_cache
@login_required
@require_safe
def schema_maps(request, *, owner_check, schema_catalog, integration_catalog=None):
    if not request.user.is_active:
        raise Http404
    full = owner_check(request.user)
    try:
        integrations = schema_catalog(request.user)
    except DatabaseError:
        integrations = ()
        unavailable = True
    else:
        unavailable = False
    return render(request, "core/schema_maps.html", {
        "sections": guides.schema_sections(integrations, full=full),
        "system_guide": full and integration_catalog is not None,
        "full": full,
        "unavailable": unavailable,
    })


def old_help(request, **kwargs):
    return HttpResponsePermanentRedirect(reverse("core:app_help_view"))


def legacy_help(request, **kwargs):
    return redirect_to(request, "core:app_help_view")


def legacy_dictionary(request, *, owner_check=None, integration_catalog=None, schema_catalog=None):
    if integration_catalog is None:
        return redirect_to(request, "core:schema_dictionary")
    return bundle_dictionary_redirect(request)


@never_cache
@login_required
@require_safe
def bundle_dictionary_redirect(request):
    if not request.user.is_active:
        raise Http404
    return redirect_to(request, "core:schema_dictionary")


def permission_denied(request, exception=None):
    return render(request, "core/error.html", {"title": "Not permitted", "message": "You do not have access to this."}, status=403)


def not_found(request, exception=None):
    return render(request, "core/error.html", {"title": "Not found", "message": "There is nothing here."}, status=404)
