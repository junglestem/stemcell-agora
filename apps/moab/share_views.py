"""Owner-only share management and anonymous presentation of one pinned view."""
import re

from django.http import Http404, HttpResponse, HttpResponseNotFound
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from apps.accounts import services as accounts

from .boards import sharing
from .boards.models import Pin, PinnedViewShare
from .components import services as registry
from .document_views import scope_for
from .query_views import _owned_pin, render_pin
from .services import entitled
from .share_payload import present_board

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


@never_cache
@require_http_methods(["GET", "POST"])
def manage(request, pk):
    pin = _owned_pin(str(request.user.pk), pk)
    token = PinnedViewShare.objects.filter(pin_id=pin.pk).values_list("token", flat=True).first()
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "revoke":
            token = sharing.set_enabled(request.user, pin.pk, False)
        elif action == "enable" and request.POST.get("acknowledgement") == "yes":
            token = sharing.set_enabled(request.user, pin.pk, True)
        else:
            error = "Acknowledge who can see the data before enabling sharing."
    url = request.build_absolute_uri(reverse("shell:shared_pin", args=[token])) if token else ""
    return render(request, "shell/_share_form.html", {"pin": pin, "url": url, "error": error},
                  status=400 if error else 200)


def _public_context(token):
    if not TOKEN.fullmatch(token):
        raise Http404
    pin_id = PinnedViewShare.objects.filter(token=token).values_list("pin_id", flat=True).first()
    pin = Pin.objects.filter(pk=pin_id, kind=Pin.INTEGRATION).first() if pin_id is not None else None
    if pin is None:
        raise Http404
    owner = accounts.get_user(pin.owner_sub)
    if owner is None or not entitled(owner):
        raise Http404
    result, payload = render_pin(pin, scope_for(owner))
    if not result.ok:
        raise Http404
    # The renderer can run long enough for the owner to revoke or unpin during the read.
    if not (PinnedViewShare.objects.filter(pin_id=pin.pk, token=token).exists()
            and Pin.objects.filter(pk=pin.pk).exists()):
        raise Http404
    canvas = {key: payload[key] for key in ("lang", "manifest", "outcome")}
    descriptors = {item["name"]: item for item in canvas["manifest"]["components"]}
    aliases = {
        registry.controls.bound_value(node, descriptors[node.name])
        for statement in registry.parse(canvas["lang"]).statements
        for node in registry.walk(statement.expr)
        if isinstance(node, registry.Call) and node.name in descriptors
    }
    # Layout edits can remove a widget while its original query is still stored on the pin.
    # What remains is shaped to the widgets on the board: a count tile does not carry the records it counted.
    kept = {key: data for key, data in payload["datasets"].items() if key.partition("|")[0] in aliases}
    canvas["lang"], canvas["datasets"] = present_board(canvas["lang"], kept)
    canvas["controls"] = {"params": payload.get("controls", {}).get("params", {})}
    return {"title": pin.title, "canvas": canvas, "refresh_url": reverse("shell:shared_pin_data", args=[token])}


def _present(token, template):
    try:
        context = _public_context(token)
    except Http404:
        response = HttpResponseNotFound("This shared view is unavailable.")
    else:
        response = HttpResponse(render_to_string(template, context))
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@never_cache
@require_safe
def public(request, token):
    return _present(token, "shell/shared_pin.html")


@never_cache
@require_safe
def public_data(request, token):
    """The shared board's data. The page polls this; opening the link stays on public."""
    return _present(token, "shell/_shared_data.html")
