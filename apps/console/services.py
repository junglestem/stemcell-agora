"""Console's seam. Other apps read the deployment's generated logo theme through here."""
from django.shortcuts import render
from django.utils.crypto import salted_hmac

from apps.accounts import services as accounts
from apps.console.logo_theme import deployment_has_logo_theme, deployment_style
from apps.tenancy import services as tenancy

__all__ = ["deployment_has_logo_theme", "deployment_style", "section_scope", "render_section"]


def section_scope(request):
    """Public comparison tag for this login and tenant.

    The shell compares it across section responses and discards a mismatch.
    It is not a secret: it only has to change when the session or tenant does.
    """
    tenant = tenancy.deployment_tenant()
    tenant_id = tenant.pk if tenant else None
    return salted_hmac("shell.section.scope", f"{request.session.session_key}:{tenant_id}").hexdigest()


def render_section(request, page, fragment, context):
    section = request.headers.get("HX-Request") == "true" and request.headers.get("X-ABOS-Section") == "true"
    return render(request, fragment if section else page, {
        **context,
        "section_scope": section_scope(request),
        "section_ttl": accounts.session_seconds_remaining(request),
    })
