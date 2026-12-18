from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connections
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import guides

def healthz(request):
    """Liveness + database reachability for the app itself."""
    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})


@login_required
@require_safe
def app_help_view(request):
    """The consolidated ABOS user guide. Signed in, like the rest of Get Help."""
    return render(request, "core/help.html")


@login_required
@never_cache
@require_safe
def schema_dictionary(request):
    """Field dictionary of the installed product models, built for this request and not stored."""
    return render(request, "core/schema.html", {"entries": guides.schema_dictionary()})


@login_required
@never_cache
@require_safe
def runbooks(request):
    """Steps of each published process, read from the definition when the page opens."""
    return render(request, "core/runbooks.html", {"books": guides.runbooks()})


def permission_denied(request, exception=None):
    return render(request, "core/error.html", {"title": "Not permitted", "message": "You do not have access to this."}, status=403)


def not_found(request, exception=None):
    return render(request, "core/error.html", {"title": "Not found", "message": "There is nothing here."}, status=404)
