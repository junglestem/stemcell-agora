"""Analytics view preferences and the tenant's generation-policy editor."""
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.access import services as access
from apps.tenancy import services as tenancy

from .boards.models import UserPreference

MAX_POLICY_LENGTH = 12000


def enabled(user):
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first()
    return (values or {}).get("smart_board", True)


def generation_policy(user):
    if not enabled(user):
        return None
    current = tenancy.setting_versions(tenancy.deployment_tenant(), tenancy.SMART_BOARD_POLICY).first()
    return current.text if current else None


@never_cache
@require_http_methods(["GET", "POST"])
def editor(request):
    tenant = tenancy.deployment_tenant()
    if not access.is_tenant_operator(request.user, tenant):
        raise PermissionDenied
    versions = tenancy.setting_versions(tenant, tenancy.SMART_BOARD_POLICY)
    error = None
    text = ""
    saved = None
    if request.method == "POST":
        text = request.POST.get("text", "").replace("\r\n", "\n")
        if not text.strip() or len(text) > MAX_POLICY_LENGTH or "\x00" in text:
            error = f"Enter policy text of up to {MAX_POLICY_LENGTH:,} characters."
        else:
            saved = tenancy.save_setting(tenant, tenancy.SMART_BOARD_POLICY, text, actor_id=request.user.pk)
    current = saved or versions.first()
    selected = current
    if request.method == "GET" and (version := request.GET.get("version")):
        if not version.isascii() or not version.isdecimal() or len(version) > 9:
            raise Http404
        selected = versions.filter(version=int(version)).first()
    if selected is None:
        raise Http404
    return render(request, "shell/_smart_board_policy.html", {
        "current": current.version, "selected": selected.version,
        "text": text if error else selected.text, "error": error, "saved": saved,
        "versions": versions.values("version", "created_at"),
        "max_length": MAX_POLICY_LENGTH,
    })
