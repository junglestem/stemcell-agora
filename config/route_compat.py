"""Compatibility redirects for relocated shell surfaces."""
from django.shortcuts import redirect
from django.urls import path, reverse


def redirect_to(request, target, **kwargs):
    url = reverse(target, kwargs=kwargs)
    query = request.META.get("QUERY_STRING")
    if query:
        url = f"{url}?{query}"
    return redirect(url, permanent=True, preserve_request=request.method not in {"GET", "HEAD"})


def legacy_path(route, target, *, name=None):
    def forward(request, **kwargs):
        return redirect_to(request, target, **kwargs)

    return path(route, forward, name=name)
