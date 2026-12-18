"""Keep module connections confined to the routes that use them."""
from contextlib import ExitStack

from django.core.exceptions import ImproperlyConfigured
from django.db import connections

from config.db_router import WEB_ROLES


def refuse_module_query(execute, sql, params, many, context):
    alias = context["connection"].alias
    raise ImproperlyConfigured(f"This door attempted SQL on {alias}")


class AgoraDatabaseBoundary:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with ExitStack() as stack:
            allowed = {"agora_app"}
            door = getattr(request, "urlconf", None)
            if request.path_info.startswith(("/orient/", "/help/moab/", "/settings/moab/")) or (door == "apps.moab.host_urls" and request.path_info == "/"):
                allowed.update({"moab_app", "moab_ro"})
            if request.path_info.startswith("/observe/") or door == "apps.canopy.host_urls":
                allowed.add("canopy_app")
            for alias in WEB_ROLES.keys() - allowed:
                if alias in connections:
                    stack.enter_context(connections[alias].execute_wrapper(refuse_module_query))
            return self.get_response(request)
