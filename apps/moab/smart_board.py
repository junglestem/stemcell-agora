"""Analytics view preferences and the tenant's generation-policy editor."""
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.access import services as access
from apps.tenancy import services as tenancy

from . import policy_selection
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
    # A version field without policy text is the dropdown. Saving text is the other POST.
    choosing = request.method == "POST" and "version" in request.POST and "text" not in request.POST
    if request.method == "POST" and not choosing:
        text = request.POST.get("text", "").replace("\r\n", "\n")
        if not text.strip() or len(text) > MAX_POLICY_LENGTH or "\x00" in text:
            error = f"Enter policy text of up to {MAX_POLICY_LENGTH:,} characters."
        else:
            saved = tenancy.save_setting(tenant, tenancy.SMART_BOARD_POLICY, text, actor_id=request.user.pk)
    current = saved or versions.first()
    owner = str(request.user.pk)
    if choosing:
        # The dropdown posts the choice. A URL is not a choice, so GET never writes.
        selected = _named_revision(versions, request.POST.get("version", ""))
        policy_selection.remember(owner, selected.version)
    elif saved is not None:
        # Show the revision just written. Leave the cached choice alone, so a
        # viewer whose cache is an earlier revision returns to it on the next open.
        selected = saved
    elif request.method == "GET" and (version := request.GET.get("version")):
        selected = _named_revision(versions, version)
    else:
        selected = _cached_revision(owner, versions)
    return _render_editor(request, versions, current, selected, text=text, error=error, saved=saved)


def _named_revision(versions, raw):
    """The revision a dropdown or a read-only URL names, or 404."""
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 9:
        raise Http404
    selected = versions.filter(version=int(raw)).first()
    if selected is None:
        raise Http404
    return selected


def _cached_revision(owner, versions):
    """The viewer's cached revision, or the newest when they have none or it is gone.

    A stale cache (the named revision was deleted) renders the newest survivor
    without writing. The delete POST updates caches that named the deleted
    revision; a plain open must not race that write and overwrite another tab's
    choice.
    """
    newest = versions.first()
    cached = policy_selection.read(owner)
    if cached is None or newest is None:
        return newest
    selected = versions.filter(version=cached).first()
    if selected is not None:
        return selected
    return newest


def _render_editor(request, versions, current, selected, *, text="", error=None, saved=None, deleted=None):
    if selected is None:
        raise Http404
    return render(request, "shell/_smart_board_policy.html", {
        "current": current.version, "selected": selected.version,
        "text": text if error else selected.text, "error": error, "saved": saved,
        "versions": versions.values("version", "created_at"),
        "max_length": MAX_POLICY_LENGTH, "deleted": deleted,
    })


@never_cache
@require_POST
def delete_revision(request, version):
    tenant = tenancy.deployment_tenant()
    if not access.is_tenant_operator(request.user, tenant) or version < 2:
        raise PermissionDenied
    # The policy row and its audit live on the Agora database. The cached
    # selection lives on moab_app, so it is written after this transaction
    # commits rather than inside it.
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        if not tenancy.delete_smart_board_revision(tenant, version):
            raise Http404
        access.record_audit(
            "smart_board_policy.delete", actor=request.user, tenant=tenant, detail={"version": version},
        )
        versions = tenancy.setting_versions(tenant, tenancy.SMART_BOARD_POLICY)
        current = versions.first()
        selected = request.POST.get("selected", "")
        if selected.isascii() and selected.isdecimal() and len(selected) <= 9:
            selected = versions.filter(version=int(selected)).first()
        else:
            selected = None
        selected = selected or current
    if current is not None:
        policy_selection.release(version, current.version)
    return _render_editor(request, versions, current, selected, deleted=version)
