from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render


def index(request):
    """Placeholder landing page: proves the server-rendered base layout. No product content yet."""
    return render(request, "core/index.html")


def healthz(request):
    """Liveness + database reachability for the app itself."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})
