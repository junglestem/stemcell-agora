"""Signed-in Moab pages and personal preferences."""
import json
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods, require_safe
from django.views.decorators.vary import vary_on_headers

from apps.access import services as access
from apps.accounts import services as accounts
from apps.commondata.services import system_beat_seconds, upstream_empty_sources
from apps.console import services as console
from apps.core.badges import UPSTREAM_EMPTY_BADGE
from apps.tenancy import services as tenancy

from . import composer_client, dashboard_templates, document_views, feedback_export, integrations, model_registry, query_history, query_views, rotation, selected_context, smart_board
from .boards.models import UserPreference
from .services import INTEGRATION_NAMES, entitled, integration_mark, integration_names



def require_entry(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.user.is_authenticated:
            if not entitled(request.user):
                raise PermissionDenied
        else:
            return redirect_to_login(request.get_full_path())
        return view(request, *args, **kwargs)
    return wrapped


def _invalid(message):
    return JsonResponse({"error": "invalid_request", "message": message}, status=400)


def _sequence(value):
    """A client selection order: a safe integer, never a bool (JSON true is a Python bool)."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 9_007_199_254_740_991


def _preferences(user):
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first() or {}
    shown = {key: values[key] for key in ("theme", "smart_board", "apps_order") if key in values}
    shown.update(rotation.public(user, values))
    return shown


@never_cache
@require_entry
@require_http_methods(["GET", "POST"])
def preferences(request):
    if request.method == "GET":
        return JsonResponse({"preferences": _preferences(request.user)})
    try:
        payload = json.loads(request.body)
        values = payload["values"]
        only_unset = payload.get("only_unset", False)
    except (ValueError, KeyError, TypeError):
        return _invalid("send values as an object, and only_unset as true or false")
    if not isinstance(values, dict) or not isinstance(only_unset, bool):
        return _invalid("send values as an object, and only_unset as true or false")
    allowed = {}
    order_seq = 0
    if values.get("theme") in ("system", "light", "dark"):
        allowed["theme"] = values["theme"]
    if isinstance(values.get("smart_board"), bool):
        allowed["smart_board"] = values["smart_board"]
    if "apps_order" in values:
        order = values["apps_order"]
        if (not isinstance(order, list) or len(order) > len(INTEGRATION_NAMES)
                or any(not isinstance(key, str) or key not in INTEGRATION_NAMES for key in order)
                or len(set(order)) != len(order)):
            return _invalid("send apps_order as a list of distinct integration keys")
        if "seq" in payload and not _sequence(payload["seq"]):
            return _invalid("send apps_order as a list of distinct integration keys")
        allowed["apps_order"] = order
        order_seq = payload["seq"] if "seq" in payload else 0
    refused = rotation.collect(request.user, values, allowed)
    if refused:
        return _invalid(refused)
    alias = router.db_for_write(UserPreference)
    with transaction.atomic(using=alias):
        row, _ = UserPreference.objects.select_for_update().get_or_create(user_sub=str(request.user.pk))
        if only_unset:
            allowed = {key: value for key, value in allowed.items() if key not in row.values}
        # A later Apps order wins when the earlier POST, still open while the viewer left, arrives last.
        if "apps_order" in allowed:
            stored_seq = row.values.get("apps_order_seq", 0)
            if not _sequence(stored_seq):
                stored_seq = 0
            if order_seq < stored_seq:
                allowed.pop("apps_order")
            else:
                allowed["apps_order_seq"] = order_seq
        row.values.pop("display_theme", None)
        row.values.update(allowed)
        row.save(update_fields=["values", "updated_at"])
    return JsonResponse({"preferences": _preferences(request.user)})


@never_cache
@require_entry
@require_POST
def remember_context(request):
    """The one write for the viewer's Analytics context: scope card, cycling, and dismiss all post here."""
    try:
        payload = json.loads(request.body)
        sources = payload["sources"]
    except (ValueError, KeyError, TypeError):
        return _invalid("send sources as a list of context keys")
    if "seq" in payload and not _sequence(payload["seq"]):
        return _invalid("send sources as a list of context keys")
    revision = payload["seq"] if "seq" in payload else 0
    scope = document_views.scope_for(request.user, enabled_integrations_only=True)
    try:
        stored = selected_context.remember(scope, sources, revision)
    except selected_context.Rejected:
        return _invalid("send sources as a list of context keys")
    payload = {"sources": stored or [query_history.BASELINE]}
    default = dashboard_templates.default_for(request.user, stored or [])
    if default:
        payload["default_template"] = default
    return JsonResponse(payload)


ABOS_MARK = {"name": "ABOS", "icon": "core/img/suite-agora.png", "on_dark": True}


@require_entry
@require_safe
def guide_viewer(request, *, overview=False):
    return render(request, "shell/guide.html", {
        "overview": overview,
        "sources": integrations.catalog(document_views.scope_for(request.user)) if overview else (),
    })


def _board(request, panel="board", source=None, *, refresh=False):
    scope = document_views.scope_for(request.user, enabled_integrations_only=True)
    offered = {item["key"]: item for item in integrations.available(scope)}
    if source is not None and (source not in INTEGRATION_NAMES or source not in scope.integration_keys):
        raise Http404
    empty_sources = upstream_empty_sources(offered)
    tiles = []
    names = integration_names((key for key in INTEGRATION_NAMES if key in scope.integration_keys), names=INTEGRATION_NAMES)
    for key, name in names.items():
        item = offered.get(key)
        tiles.append({
            **integration_mark(key, label=name), "default_name": INTEGRATION_NAMES[key],
            "name_suffix": name[len(INTEGRATION_NAMES[key]):], "title": item["description"] if item else "Query reader unavailable",
            "state": "ready" if item else "unavailable", "selected": key == source,
            "upstream_empty": key in empty_sources,
        })
    documents = document_views.drawer_for(scope)
    # A source slug addresses that page. Every other entry reopens the stored context, or ABOS when there is none.
    cached = [source] if source is not None else selected_context.read(scope.owner_sub)
    if source is None:
        ready = {tile["key"] for tile in tiles if tile["state"] == "ready"}
        doc_keys = {document["key"] for document in documents["documents"]}
        chosen = [key for key in (cached or []) if key != query_history.BASELINE and (key in ready or key in doc_keys)]
        chosen_set = set(chosen)
        for tile in tiles:
            tile["selected"] = tile["key"] in chosen_set
        for document in documents["documents"]:
            document["selected"] = document["key"] in chosen_set
    else:
        for document in documents["documents"]:
            document["selected"] = False
    shown = [tile["key"] for tile in tiles if tile["selected"] and tile["state"] == "ready"]
    shown += [document["key"] for document in documents["documents"] if document["selected"]]
    marks = {tile["key"]: tile for tile in tiles}
    marks.update({doc["key"]: {"doc": doc["icon"], "hue": doc["hue"]} for doc in documents["documents"]})
    marks[query_history.BASELINE] = ABOS_MARK
    library = dashboard_templates.library(request.user, scope)
    pins = query_views.shelf(scope.owner_sub, request.user, template_items=library)
    # The live template refresh carries shelf data; rotation.js retains its local choices.
    rotation_state = rotation.annotate(request.user, pins, [] if refresh else library)
    for pin in pins:
        pin["marks"] = [marks[key] for key in (pin["sources"] or [query_history.BASELINE]) if key in marks]
    history_sources = [query_history.BASELINE, *(tile["key"] for tile in tiles if tile["state"] == "ready"),
                       *(document["key"] for document in documents["documents"])]
    app_tiles = sorted(tiles, key=lambda tile: tile["name"].casefold())
    order = _preferences(request.user).get("apps_order", [])
    if order:
        positions = {key: index for index, key in enumerate(order)}
        app_tiles.sort(key=lambda tile: positions.get(tile["key"], len(positions)))
    if refresh:
        return {
            "pins": pins,
            "templates": library,
            "sources": {
                tile["key"]: {field: tile[field] for field in ("state", "title", "upstream_empty")}
                for tile in app_tiles
            },
        }, None
    default = dashboard_templates.default_for(request.user, shown) if shown == cached else None
    page = {
        "refresh_beat": system_beat_seconds(),
        "board_title": names[source] if source else "Analytics",
        "board_panel": panel,
        "selector": {"integrations": app_tiles},
        "upstream_empty_badge": UPSTREAM_EMPTY_BADGE,
        "abos_mark": ABOS_MARK,
        "scope_baseline": not any(tile["selected"] for tile in tiles) and not any(
            document["selected"] for document in documents["documents"]),
        "signed_in": True,
        "smart_board_enabled": smart_board.enabled(request.user),
        "can_edit_smart_board": access.is_owner(request.user, tenancy.deployment_tenant()),
        "can_author_templates": dashboard_templates.author(request.user),
        "templates": library,
        "rotation": rotation_state,
        "template_nodes": dashboard_templates.audience_choices(request.user),
        "documents": documents,
        "pins": pins,
        "query_history": query_history.read(scope.owner_sub, history_sources),
        "history_baseline": query_history.BASELINE,
        "feedback_categories": feedback_export.MISS_CATEGORIES,
        "history_limit": query_history.LIMIT,
        "selected_context": shown or [query_history.BASELINE],
        "default_template": default,
        "composer": {"configured": composer_client.configured()},
        "model_sizers": list(model_registry.response_model_sizers()),
    }
    return None, page


@never_cache
@require_entry
@require_safe
@vary_on_headers("HX-Request", "X-ABOS-Section")
def index(request, panel="board", source=None):
    _payload, page = _board(request, panel=panel, source=source)
    fragment = request.headers.get("X-ABOS-Section") == "true"
    page = {
        **page,
        "section_scope": console.section_scope(request),
        "section_ttl": accounts.session_seconds_remaining(request),
        "section_fragment": fragment,
    }
    if fragment:
        return render(request, "shell/_analytics_section.html", page)
    return render(request, "shell/board.html", page)


@never_cache
@require_entry
@require_safe
def scope_refresh(request):
    """Pins, templates, and source readiness. Every Analytics board polls this."""
    payload, _page = _board(request, refresh=True)
    response = JsonResponse(payload)
    # The shell treats a section poll without this tag as a different login.
    response.headers["X-ABOS-Section-Scope"] = console.section_scope(request)
    return response
