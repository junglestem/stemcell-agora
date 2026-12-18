"""Serve the Canopy door on its own host. Other hosts keep the Agora URLconf."""
from django.conf import settings


class CanopyHostMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        canopy = getattr(settings, "CANOPY_HOST", "")
        host = request.get_host().split(":")[0].lower()
        if canopy and host == canopy:
            # The shell urlconf, not config.urls: the issuer and break-glass stay on the Agora host.
            request.urlconf = "apps.canopy.host_urls"
        return self.get_response(request)
