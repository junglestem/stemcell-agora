"""Redirect retired ABOS entry hosts to Agora."""
from django.http import HttpResponsePermanentRedirect
from django.http.request import split_domain_port

AGORA_HOST = "agora.junglestem.jstem.io"
CLOSED_DOOR_HOSTS = ("moab.junglestem.jstem.io", "canopy.junglestem.jstem.io")


class ClosedDoorRedirect:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host, _ = split_domain_port(request.get_host())
        if host in CLOSED_DOOR_HOSTS:
            return HttpResponsePermanentRedirect(f"https://{AGORA_HOST}{request.get_full_path()}")
        return self.get_response(request)
