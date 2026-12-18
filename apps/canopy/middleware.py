"""Serve the Canopy door on its own host. Other hosts keep the Agora URLconf."""
from django.conf import settings


class CanopyHostMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        canopy = getattr(settings, "CANOPY_HOST", "")
        host = request.get_host().split(":")[0].lower()
        if canopy and host == canopy:
            # Not config.urls: this door has no console, issuer, or break-glass fall-through.
            request.urlconf = "apps.canopy.host_urls"
        return self.get_response(request)
