"""Only Agora serves requests until the module ports add their own doors."""
from contextlib import ExitStack

from django.core.exceptions import ImproperlyConfigured
from django.db import connections

from config.db_router import WEB_ROLES


def refuse_module_query(execute, sql, params, many, context):
    alias = context["connection"].alias
    raise ImproperlyConfigured(f"An Agora request attempted SQL on {alias}")


class AgoraDatabaseBoundary:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with ExitStack() as stack:
            for alias in WEB_ROLES.keys() - {"agora_app"}:
                if alias in connections:
                    stack.enter_context(connections[alias].execute_wrapper(refuse_module_query))
            return self.get_response(request)
