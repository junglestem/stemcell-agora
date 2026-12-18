"""Select a module URLconf before applying the database connection boundary."""
from django.conf import settings


class MoabHostMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.MOAB_HOST and request.get_host().split(":", 1)[0].lower().rstrip(".") == settings.MOAB_HOST:
            request.urlconf = "apps.moab.host_urls"
        return self.get_response(request)
