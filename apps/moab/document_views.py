"""The frozen Documents drawer's HTTP boundary."""
import json

from django.db import router, transaction
from django.http import Http404, JsonResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_POST

from apps.commondata import services as shared

from .boards import sharing
from .boards.models import Pin
from .documents import services as documents
from .scope import Scope


def scope_for(user, *, enabled_integrations_only=False):
    grants = shared.moab_read_grants(user)
    nodes = frozenset(node for domain, _, node in grants if domain in ("operations", "*"))
    keys = shared.moab_integration_keys(grants, actor=user, enabled_only=enabled_integrations_only)
    # The Analytics component manifest uses devops for its shared rendering vocabulary.
    return Scope(
        "owner" if user.is_authenticated else "anonymous",
        frozenset({"devops"}) if nodes or keys else frozenset(),
        operations_read_nodes=nodes,
        integration_keys=keys,
        fact_grants=grants,
        owner_sub=str(user.pk) if user.is_authenticated else "",
    )


def _owner(scope):
    return scope.owner_sub


def drawer_for(scope):
    return {
        "documents": documents.listing(scope),
        "can_upload": True,
        "usage": documents.usage(_owner(scope)),
        "types": documents.accepted_types(),
        "accept": documents.accept_attribute(),
        "refused": json.dumps(documents.refusals()),
        "limits": documents.limits(),
        "quota_full": documents.QUOTA_FULL,
    }


def _reply(request, extra, status=200):
    drawer = drawer_for(scope_for(request.user))
    html = render_to_string("shell/_documents_grid.html", {"documents": drawer, "can_upload": True}, request=request)
    return JsonResponse({
        **extra, "grid_html": html, "usage": drawer["usage"],
        "documents": [{"key": row["key"], "name": row["name"]} for row in drawer["documents"]],
    }, status=status)


@require_POST
def upload(request):
    incoming = request.FILES.get("file")
    if incoming is None:
        return JsonResponse({"error": "Choose a file to upload."}, status=400)
    if incoming.size > documents.MAX_FILE_BYTES:
        return JsonResponse({
            "error": f"That file is {documents.megabytes(incoming.size)}; the limit is {documents.limits()['file_text']} a file.",
        }, status=413)
    try:
        stored = documents.upload(_owner(scope_for(request.user)), incoming.name, incoming.read())
    except documents.UploadError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)
    return _reply(request, {"uploaded": {
        "key": documents.key_of(stored.pk), "name": stored.name, "notes": list(stored.notes),
    }}, status=201)


@require_POST
def remove(request, pk):
    owner = _owner(scope_for(request.user))
    with transaction.atomic(using=router.db_for_write(Pin)):
        key = documents.remove(owner, pk)
        if key is None:
            raise Http404
        pins = Pin.objects.filter(owner_sub=owner, kind=Pin.INTEGRATION, sources__contains=[key])
        pin_ids = list(pins.select_for_update().values_list("pk", flat=True))
        removed, _ = pins.filter(pk__in=pin_ids).delete()
    sharing.revoke_removed_pins(request.user, pin_ids)
    return _reply(request, {"removed": key, "views_removed": removed})
