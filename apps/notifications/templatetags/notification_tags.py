from django import template

from apps.tenancy import services as tenancy

from .. import services
from ..views import SESSION_ERROR

register = template.Library()


@register.inclusion_tag("notifications/_subscriptions.html", takes_context=True)
def subscriptions_section(context):
    """The signed-in person's per-site subscription matrix, drawn inside My Settings. Always about themselves."""
    request = context["request"]
    tenant = tenancy.deployment_tenant()
    sites = services.subscribable_sites(request.user, tenant) if tenant else []
    current = services.subscriptions_of(request.user, tenant) if tenant else {}
    rows = [{"node": n, "cells": [{"key": k, "label": label, "value": f"{n.pk}:{k}", "on": current.get((n.pk, k), False)} for k, label in services.NotificationEvent.TYPES]} for n in sites]
    return {"rows": rows, "types": services.NotificationEvent.TYPES, "error": request.session.pop(SESSION_ERROR, "")}
