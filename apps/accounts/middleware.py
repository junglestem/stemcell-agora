"""Turn ordinary authentication challenges into full-page HTMX navigation."""

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import resolve_url
from django.utils.cache import add_never_cache_headers, patch_vary_headers


class HtmxLoginRedirectMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # Let the view decide whether authentication is required and build next.
        # Browsers follow a 302 before HTMX can inspect its response headers.
        if response.status_code != 302 or request.user.is_authenticated:
            return response
        location = response.headers.get("Location", "")
        if location.partition("?")[0] != resolve_url(settings.LOGIN_URL).partition("?")[0]:
            return response
        if request.headers.get("HX-Request") == "true":
            response = HttpResponse(headers={"HX-Redirect": location})
            add_never_cache_headers(response)
        patch_vary_headers(response, ("HX-Request",))
        return response
