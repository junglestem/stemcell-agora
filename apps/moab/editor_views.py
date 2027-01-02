"""Owner-only form editor for the existing dashboard template store."""
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import dashboard_templates as templates
from . import integrations, template_views
from .components import lang, services as registry
from .components.descriptors import BOARD_COMPONENTS, load
from .document_views import scope_for
from .integrations import generation


def _tree(source):
    program = lang.parse(source)
    statements = program.by_name()

    remaining = templates.MAX_LANG

    def expand(expr, path):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("Dashboard is too large to edit")
        if isinstance(expr, lang.Ref):
            if expr.name in path or expr.name not in statements:
                raise ValueError("Unresolved component reference")
            return expand(statements[expr.name].expr, path | {expr.name})
        if isinstance(expr, lang.Call):
            if expr.name not in BOARD_COMPONENTS:
                raise ValueError("Expected a dashboard component")
            return {"name": expr.name, "args": [expand(arg, path) for arg in expr.args]}
        if isinstance(expr, lang.Arr):
            return [expand(item, path) for item in expr.items]
        return expr.value

    root = statements.get("root")
    if root is None or not isinstance(root.expr, lang.Call) or root.expr.name != "Dashboard":
        raise ValueError("Expected a dashboard")
    return expand(root.expr, {"root"})


@never_cache
@require_http_methods(["GET", "POST"])
def editor(request):
    if not templates.author(request.user):
        raise PermissionDenied
    scope = scope_for(request.user)
    error, status = "", 200
    key = request.GET.get("template")
    if request.method == "POST":
        version = request.POST.get("delete_version")
        if version:
            key = request.POST.get("template", "")
            if not version.isascii() or not version.isdecimal() or len(version) > 9:
                raise Http404
            try:
                templates.remove_version(request.user, key, int(version))
            except templates.TemplateError as exc:
                error, status = exc.message, exc.status
            else:
                return redirect(reverse("shell:dashboard_editor", query={"template": key}))
        else:
            try:
                return _submit(request, scope)
            except templates.TemplateError as exc:
                return template_views._error(exc)

    library = templates.library(request.user)
    sources = integrations.catalog(scope, dynamic=True)
    draft = None
    if key:
        pin = templates.current(key)
        if pin is None:
            raise Http404
        draft = templates.document_of(pin)
        draft.update(key=key, audience=pin.audience, version=pin.version)
        source = draft["spec"]["lang"]
        try:
            draft["tree"] = _tree(source)
        except (ValueError, RecursionError):
            # Captured answers may still be in the original conversation layout.
            try:
                draft["tree"] = _tree(_graduate(source, draft["spec"], sources, scope))
            except (ValueError, RecursionError):
                draft["tree"] = None

    return render(request, "shell/dashboard_editor.html", {
        "library": library, "nodes": templates.audience_choices(request.user), "delete_error": error,
        "deletable_versions": templates.deletable_versions(request.user, key) if key else [],
        "editor_data": {
            "draft": draft,
            "components": {item["name"]: item["props"] for item in load()["components"] if item.get("layer") == "board"},
            "sources": [{"key": item.key, "label": item.display_name,
                         "datasets": item.schema.describe()["entities"]} for item in sources],
        },
    }, status=status)


def _graduate(source, spec, sources, scope):
    if not spec["keys"]:
        # Open captures have no source key. A compatible schema can supply the
        # board form while the draft remains open and still needs a source to preview.
        for integration in sources:
            converted, graduated = generation._as_board(source, spec["queries"], integration, scope)
            if graduated:
                return converted
        return source
    selected = generation._selected(spec["keys"], scope)
    if selected is None:
        return source
    target = selected if len(selected) > 1 else selected[0]
    return generation._as_board(source, spec["queries"], target, scope)[0]


def _submit(request, scope):
    if len(request.body) > templates.MAX_FILE:
        raise templates.TemplateError("The dashboard template is too large.")
    body = template_views._body(request)
    action = body.get("action")
    if action not in ("preview", "save"):
        raise templates.TemplateError("Choose Preview or Save.")
    binding = templates._binding(body.get("binding"))
    spec = templates.captured_spec(body.get("spec"), templates.EXACT)
    selected = generation._selected(spec["keys"], scope)
    if selected is None or generation._over_cap(selected):
        raise templates.TemplateError("Choose available integrations for the dashboard.")
    if binding == templates.OPEN and len(selected) != 1:
        raise templates.TemplateError("Choose one integration for this open draft.")
    if binding == templates.OPEN:
        spec["queries"] = templates.captured_spec(spec, binding)["queries"]
    try:
        if registry.shape_of(spec["lang"]) != "board":
            raise ValueError("Expected a dashboard")
        target = selected if len(selected) > 1 else selected[0]
        _, spec["lang"], problems = generation._check(spec, target, scope)
    except (ValueError, RecursionError):
        raise templates.TemplateError("Choose components for a dashboard.") from None
    if problems:
        raise templates.TemplateError(problems[0])
    if action == "preview":
        args = spec["keys"], spec["queries"], spec["lang"], spec["summary"]
        params = body.get("params")
        if params is None:
            result, applied = integrations.reopen(*args, scope), {}
        else:
            result, applied = integrations.rerun(*args, params, scope)
        if not result.ok:
            raise templates.TemplateError(result.refusal)
        payload = integrations.payload(result, scope)
        # Keep the board frame visible; its widgets already render their own data status.
        payload.pop("outcome", None)
        if applied:
            payload.setdefault("controls", {})["params"] = applied
        return JsonResponse(payload)
    fields = {name: body.get(name) for name in ("title", "audience")}
    key = body.get("key")
    if key:
        if templates.current(key) is None:
            raise Http404
        pin = templates.revise(request.user, key, binding=binding, spec=spec, **fields)
    else:
        pin = templates.create(request.user, spec, binding=binding, ensure_label=True, **fields)
    return template_views._saved(request, pin)
