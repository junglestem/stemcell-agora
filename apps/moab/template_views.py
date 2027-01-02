"""HTTP for dashboard templates (#259). Writes are tenant-owner only. A load checks the view grant, then reads under the viewer."""
import json

from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import dashboard_templates as templates
from . import integrations, query_views
from .document_views import scope_for


def _body(request):
    if request.content_type and request.content_type.startswith("application/json"):
        try:
            parsed = json.loads(request.body[: templates.MAX_FILE])
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return request.POST


def _error(exc: templates.TemplateError):
    return JsonResponse({"error": exc.message}, status=exc.status)


def _spec_from_request(request, body):
    """The board being saved: a signed answer or one of the viewer's own pins. The client does not send the query."""
    scope = scope_for(request.user)
    if body.get("pin") is not None:
        try:
            pin = query_views._owned_pin(scope.owner_sub, body.get("pin"))
        except Http404:
            raise templates.TemplateError("Open a board to save as a template.", status=404) from None
        return templates.spec_of(pin), pin.question
    if body.get("answer"):
        try:
            token = query_views._answer(body, scope.owner_sub)
        except Http404:
            raise templates.TemplateError("Open a board to save as a template.", status=404) from None
        return token["spec"], token.get("question") or ""
    return None, ""


def _saved(request, pin):
    return JsonResponse({
        "template": {"id": pin.template_key, "title": pin.title, "version": pin.version, "binding": pin.binding},
        "templates": templates.library(request.user),
    }, status=201)


@require_http_methods(["GET", "POST"])
def collection(request):
    if request.method == "GET":
        return JsonResponse({"templates": templates.library(request.user)})
    if not templates.author(request.user):
        return JsonResponse({"error": "Only the tenant owner can change a template."}, status=403)
    body = _body(request)
    try:
        spec, question = _spec_from_request(request, body)
        if spec is None and body.get("template"):
            return _revise(request, body["template"], body, spec=None, question=None)
        if spec is None:
            raise templates.TemplateError("Open a board to save as a template.")
        if body.get("template"):
            return _revise(request, body["template"], body, spec=spec, question=question)
        pin = templates.create(
            request.user, spec, title=body.get("title"), binding=body.get("binding"),
            audience=body.get("audience"), question=question,
            label=body.get("label") or "", ensure_label=True,
        )
    except templates.TemplateError as exc:
        return _error(exc)
    return _saved(request, pin)


def _revise(request, template_key, body, *, spec, question):
    version = body.get("version")
    copy_version = int(version) if isinstance(version, int) and not isinstance(version, bool) else None
    if isinstance(version, str) and version.isdecimal():
        copy_version = int(version)
    pin = templates.revise(
        request.user, template_key, title=body.get("title"), binding=body.get("binding"),
        audience=body.get("audience"), spec=spec, question=question, copy_version=copy_version,
        label=body.get("label") if isinstance(body.get("label"), str) else None,
    )
    return _saved(request, pin)


@require_safe
def detail(request, key):
    version = request.GET.get("version")
    number = int(version) if isinstance(version, str) and version.isdecimal() and len(version) < 9 else None
    if version and number is None:
        raise Http404
    pin = templates.load_pin(request.user, key, number)
    if pin is None:
        raise Http404
    scope = scope_for(request.user)
    try:
        spec = templates.apply_spec(pin)
        result = integrations.reopen(spec["keys"], spec["queries"], spec["lang"], spec["summary"], scope, execute=True, board=False)
    except templates.TemplateError as exc:
        return _error(exc)
    if not result.ok and result.integration is None:
        # The view grant passed. The viewer's own grants cut the read to nothing. The layout still renders.
        return JsonResponse({
            "source": "template", "title": pin.title, "lang": spec["lang"], "datasets": {},
            "outcome": "unavailable", "refusal_text": result.refusal,
            "template": {"id": pin.template_key, "version": pin.version, "binding": templates.EXACT},
        })
    payload = integrations.payload(result, scope)
    if not result.ok:
        return JsonResponse({"error": result.refusal, "state": "refused"}, status=410)
    # The stored layout, exactly, including when a later check would have rewritten it.
    payload["lang"] = spec["lang"]
    if scope.owner_sub:
        payload["pin"] = {
            **query_views._offer(scope.owner_sub, spec),
            "target": query_views.answer_token(scope, spec, pin.title),
            "interaction": None,
        }
    return JsonResponse({
        **payload, "source": "template", "title": pin.title,
        "template": {"id": pin.template_key, "version": pin.version, "binding": templates.EXACT},
    })


@require_POST
def star(request, key):
    starred = _body(request).get("starred")
    if not isinstance(starred, bool):
        return JsonResponse({"error": "Choose whether this template is the default."}, status=400)
    scope = scope_for(request.user, enabled_integrations_only=True)
    try:
        templates.set_star(request.user, scope, key, starred)
    except templates.TemplateError as exc:
        return _error(exc)
    return JsonResponse({"templates": templates.library(request.user, scope)})


@require_safe
def export(request, key):
    version = request.GET.get("version")
    number = int(version) if isinstance(version, str) and version.isdecimal() and len(version) < 9 else None
    try:
        filename, raw = templates.export_bytes(request.user, key, number)
    except templates.TemplateError as exc:
        if exc.status == 404:
            raise Http404 from None
        return _error(exc)
    response = HttpResponse(raw, content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@require_POST
def import_file(request):
    if not templates.author(request.user):
        return JsonResponse({"error": "Only the tenant owner can change a template."}, status=403)
    incoming = request.FILES.get("file")
    if incoming is None:
        return JsonResponse({"error": "Choose a template file."}, status=400)
    try:
        pin = templates.import_file(request.user, incoming.read(templates.MAX_FILE + 1), audience=request.POST.get("audience"))
    except templates.TemplateError as exc:
        return _error(exc)
    return _saved(request, pin)


@require_POST
def delete(request, key):
    try:
        templates.remove(request.user, key)
    except templates.TemplateError as exc:
        return _error(exc)
    return JsonResponse({"removed": key, "templates": templates.library(request.user)})


@require_POST
def delete_version(request, key, version):
    try:
        survivor = templates.remove_version(request.user, key, version)
    except templates.TemplateError as exc:
        return _error(exc)
    return JsonResponse({
        "deleted": version, "version": survivor.version, "templates": templates.library(request.user),
    })
