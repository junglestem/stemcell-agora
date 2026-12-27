"""Turn ordinary authentication challenges into full-page HTMX navigation."""

from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.http import HttpResponse, QueryDict
from django.shortcuts import resolve_url
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme


def _browser_page(request):
    """Path and query of the page the operator is looking at, or empty when it is not a same-origin URL."""
    current = request.headers.get("HX-Current-URL", "").strip()
    if not url_has_allowed_host_and_scheme(
        current, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return ""
    parts = urlsplit(current)
    if not parts.path.startswith("/") or parts.path.startswith("//"):
        return ""
    if parts.query:
        return f"{parts.path}?{parts.query}"
    return parts.path


def _page_login_location(request, location):
    """A poll's default next is the fragment it requested. Return the operator to the page instead.

    A view that chose some other next keeps that target.
    """
    page = _browser_page(request)
    if not page:
        return location
    parts = urlsplit(location)
    query = QueryDict(parts.query, mutable=True)
    built = query.get(REDIRECT_FIELD_NAME, "")
    if urlsplit(built).path != request.path:
        return location
    query[REDIRECT_FIELD_NAME] = page
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query.urlencode(safe="/"), parts.fragment))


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
            location = _page_login_location(request, location)
            response = HttpResponse(headers={"HX-Redirect": location})
            add_never_cache_headers(response)
            patch_vary_headers(response, ("HX-Request", "HX-Current-URL"))
        else:
            patch_vary_headers(response, ("HX-Request",))
        return response
