from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connections
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from . import suite


def healthz(request):
    """Liveness + database reachability for the app itself."""
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})


@require_safe
def suite_registry(request):
    """The deployment's suite registry, public by design: app ids, names and URLs only. The icon bar and the browser
    extension read the same list."""
    response = JsonResponse(suite.registry(suite.own_origin(request), current=suite.current_app(request)))
    response["Cache-Control"] = "public, max-age=300"
    return response


@login_required
@require_safe
def app_help_view(request):
    """The in-app help page the profile menu's Help item opens (Canopy's `app_help_view` pattern, issue #64)."""
    return render(request, "core/help.html")


def permission_denied(request, exception=None):
    return render(request, "core/error.html", {"title": "Not permitted", "message": "You do not have access to this."}, status=403)


def not_found(request, exception=None):
    return render(request, "core/error.html", {"title": "Not found", "message": "There is nothing here."}, status=404)
