"""Public intake forms and the tenant-owner console for them.

The Julia endpoint is csrf_exempt because the caller is a Vapi function tool
authenticated with its own bearer secret, not a browser form.
"""
import hmac
import json
import secrets
from functools import wraps
from io import BytesIO
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import RequestDataTooBig
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.decorators.vary import vary_on_headers

from apps.access import services as access
from apps.console import services as console
from apps.core.throttle import client_ip
from apps.tenancy import services as tenancy

from . import services

PAGE_SIZE = 25
SAVE_NOTICE = "We have your data. This form stays open."
_ISSUED = "intake_issued"
_LANDING = "/client-intake/"
_FRAGMENTS = {
    "intake-status": "intake/_status.html",
    "intake-contact": "intake/_contact.html",
    "intake-departments": "intake/_departments.html",
    "intake-questions": "intake/_questions.html",
    "intake-integrations": "intake/_integrations.html",
}


class SeeOther(HttpResponseRedirect):
    status_code = 303


def shield(response, *, noindex: bool):
    add_never_cache_headers(response)
    # same-origin, not no-referrer. no-referrer makes the browser send Origin: null
    # on the form POST, and Django's CSRF check then rejects every save. same-origin
    # still withholds the token URL from every other site.
    response["Referrer-Policy"] = "same-origin"
    if noindex:
        response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def unavailable(request):
    """Same body for an unknown, malformed, revoked, or archived token."""
    response = render(request, "intake/unavailable.html", status=404)
    return shield(response, noindex=True)


def _owner_tenant(user):
    """Same seat as Partner integrations: sign-in, then the deployment tenant's owner."""
    if not user.is_authenticated:
        return None
    tenant = tenancy.deployment_tenant()
    if tenant is None or tenant.pk not in {item.pk for item in access.visible_tenants(user)}:
        return None
    if not access.is_owner(user, tenant):
        return None
    return tenant


def owner_only(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        tenant = _owner_tenant(request.user)
        if tenant is None:
            raise Http404("Not found.")
        request.tenant = tenant
        request.auth = access.authority(request.user)
        request.perms_anywhere = access.permissions_anywhere(request.user, tenant)
        request.root = tenancy.root_of(tenant)
        request.root_perms = request.auth.permissions_at(request.root)
        return view(request, *args, **kwargs)

    return wrapper


def _standalone_preview(request):
    return (
        request.GET.get("preview") == "1"
        and request.user.is_authenticated
        and _owner_tenant(request.user) is not None
    )


def _form_url(path, preview, step=None):
    query = {"preview": "1"} if preview else {}
    if step:
        query["step"] = step
    return f"{path}?{urlencode(query)}" if query else path


def _respond(request, record, *, status=200, error="", notice="", focus="", posted=None, retry_after=None, redirect=False):
    # Autosave writes a locked copy. This instance still has the contact fields
    # from the start of the request, and the progress bar reads them.
    record.refresh_from_db()
    step = request.POST.get("wizard_step") or request.GET.get("step") or "contact"
    steps = services.WIZARD_STEPS
    if step not in steps:
        raise Http404
    index = steps.index(step)
    path = services.resume_path(record.token)
    preview = _standalone_preview(request)
    destination = request.POST.get("navigate")
    # Any other step is reachable. The consultation gate limits the booking link, not movement.
    if redirect and status < 400 and destination in steps and destination != step:
        url = _form_url(path, preview, destination)
        response = SeeOther(url)
        if request.headers.get("HX-Request") == "true":
            response = HttpResponse(headers={"HX-Redirect": url})
        return shield(response, noindex=True)
    context = services.screen(record, posted)
    if step == "contact":
        context["logo_slots"] = [_logo_slot(record, mode, pk, preview) for mode, pk in services.logo_slots(record)]
    context.update(
        wizard_step=step, wizard_progress=services.wizard_progress(step, record),
        consultation_start_at=record.consultation_start_at,
        consultation_join_url=record.consultation_join_url,
        next_step=steps[index + 1] if index + 1 < len(steps) else "",
        previous_step=steps[index - 1] if index else "",
        missing=services.consultation_missing(record) if step == "consultation" else [],
        integration_options=sorted(
            context["catalog"] + [
                {**row, "display_name": row["label"]}
                for row in context["integrations"] if row["unresolved"] and not row["write_in"]
            ],
            key=lambda option: option["display_name"].casefold(),
        ),
        write_ins=[
            {**row, "display_name": row["label"]}
            for row in context["integrations"] if row["write_in"]
        ],
        # Snapshot order, then custom additions. Re-sorting would drop the stored order.
        department_options=context["builtins"] + context["custom_departments"],
    )
    if step == "consultation" and not context["missing"]:
        prefill = urlencode({"email": record.contact_email, "name": record.contact_name})
        context["consultation_url"] = f"https://calendly.com/charlie-junglestem/30min?{prefill}"
    if posted is None:
        # A section swap redraws the draft lines. Keep text that was not just added.
        if request.POST.get("kind") != "write_in":
            context["write_in_name"] = request.POST.get("write_in_name", "")
        if request.POST.get("kind") != "department":
            context["department_name"] = request.POST.get("department_name", "")
    context.update(error=error, notice=notice, focus=focus or "", noindex=True, fragment=False,
                   intake_undo=getattr(request, "intake_undo", None))
    if preview:
        context.update(chrome_user=None, shell_current=None, preview_query="?preview=1", step_query="?preview=1&step=")
    else:
        context["step_query"] = "?step="
    if request.headers.get("HX-Request") == "true":
        # The full page already has one status, progress, and revision node. Only a
        # fragment response emits the out-of-band copies that update them.
        context["fragment"] = True
        target = request.headers.get("HX-Target") or "intake-status"
        template = _FRAGMENTS.get(target, "intake/_status.html")
    elif redirect and status < 400:
        return shield(SeeOther(_form_url(path, preview, step if step != "contact" else None)), noindex=True)
    else:
        # Standalone OPEN FORM is the client view: step 1 has no admin BACK.
        if index == 0 and not preview and _owner_tenant(request.user) is not None:
            context["admin_back_url"] = reverse("intake:admin_detail", args=[record.pk])
        template = "intake/form.html"
    response = render(request, template, context, status=status)
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return shield(response, noindex=True)


def _mutation(request, token, run):
    record = services.open_record(token)
    if record is None:
        return unavailable(request)
    notice, focus = "", ""
    try:
        services.enforce(
            "mutation-ip", client_ip(request), settings.INTAKE_MUTATION_MAX, settings.INTAKE_MUTATION_WINDOW,
        )
        services.enforce(
            "mutation-record", str(record.id), settings.INTAKE_RECORD_MAX, settings.INTAKE_MUTATION_WINDOW,
        )
        notice, focus = run(record)
    except services.IntakeError as exc:
        if exc.status == 404:
            return unavailable(request)
        return _respond(
            request, record, status=exc.status, error=exc.message, posted=request.POST, retry_after=exc.retry_after,
        )
    return _respond(request, record, notice=notice, focus=focus, redirect=True)


def _issued_record(request):
    """Record id for this browser only. The resume token stays off the address."""
    record = services.open_issued(request.session.get(_ISSUED))
    if record is None and _ISSUED in request.session:
        request.session.pop(_ISSUED, None)
    return record


@require_http_methods(["GET"])
def landing(request):
    # A query string is not a credential. Refresh of the issued page is this GET.
    record = _issued_record(request)
    if record is not None:
        response = render(request, "intake/landing.html", {
            "issued": services.resume_url(record.token),
            "resume_path": services.resume_path(record.token),
            "noindex": True,
        })
        return shield(response, noindex=True)
    response = render(request, "intake/landing.html", {
        "start_key": secrets.token_urlsafe(16),
        "noindex": False,
    })
    return shield(response, noindex=False)


@require_POST
def start(request):
    try:
        services.enforce("create", client_ip(request), settings.INTAKE_CREATE_MAX, settings.INTAKE_CREATE_WINDOW)
        record, _created = services.create_self_serve(request.POST.get("start_key", ""))
    except services.IntakeError as exc:
        response = render(request, "intake/landing.html", {
            "start_key": secrets.token_urlsafe(16),
            "error": exc.message,
            "noindex": False,
        }, status=exc.status)
        if exc.retry_after:
            response["Retry-After"] = str(exc.retry_after)
        return shield(response, noindex=False)
    request.session[_ISSUED] = str(record.pk)
    return shield(SeeOther(_LANDING), noindex=True)


@require_GET
def form(request, token):
    record = services.open_record(token)
    if record is None:
        return unavailable(request)
    return _respond(request, record)


def _logo_slot(record, mode, pk, preview=False):
    return {
        "mode": mode,
        "url": reverse("intake:logo_preview", args=[record.token, pk]) if pk else "",
        "upload_url": _form_url(reverse("intake:logo_upload", args=[record.token, mode]), preview),
        "remove_url": _form_url(reverse("intake:logo_remove", args=[record.token, mode]), preview),
        "target": f"#logo-slot-{mode}",
    }


@require_GET
def logo_preview(request, token, document_id):
    record = services.open_record(token)
    document = services.logo_document(record, document_id) if record else None
    if document is None:
        return unavailable(request)
    response = HttpResponse(document.content, content_type="image/png")
    response["X-Content-Type-Options"] = "nosniff"
    return shield(response, noindex=True)


@require_POST
def logo_upload(request, token, mode):
    return _update_logo(request, token, mode)


@require_POST
def logo_remove(request, token, mode):
    return _update_logo(request, token, mode, remove=True)


def _update_logo(request, token, mode, *, remove=False):
    record = services.open_record(token)
    if record is None or mode not in services.LOGO_MODES:
        return unavailable(request)
    error, status, retry_after = "", 200, None
    try:
        services.enforce("mutation-ip", client_ip(request), settings.INTAKE_MUTATION_MAX, settings.INTAKE_MUTATION_WINDOW)
        services.enforce("mutation-record", str(record.pk), settings.INTAKE_RECORD_MAX, settings.INTAKE_MUTATION_WINDOW)
        services.update_logo(record, mode, incoming=request.FILES.get("file"), remove=remove)
    except services.IntakeError as exc:
        if exc.status == 404:
            return unavailable(request)
        error, status, retry_after = exc.message, exc.status, exc.retry_after
    if request.headers.get("HX-Request") == "true":
        pk = dict(services.logo_slots(record))[mode]
        response = render(request, "intake/_logo_slot.html", {
            "slot": _logo_slot(record, mode, pk, _standalone_preview(request)), "organization_name": record.organization_name, "logo_error": error,
            "logo_error_headline": "Delete failed" if remove else "Upload failed",
        }, status=status)
    elif error:
        response = _respond(request, record, error=error, status=status)
    else:
        response = SeeOther(_form_url(services.resume_path(record.token), _standalone_preview(request)))
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return shield(response, noindex=True)


@require_POST
def upload_document(request, token):
    def run(record):
        services.attach_workflow_document(record, request.FILES.get("document"))
        return "Document uploaded.", ""

    return _mutation(request, token, run)


@require_POST
def delete_document(request, token, document_id):
    if request.POST.get("return_to_admin"):
        if _owner_tenant(request.user) is None:
            raise Http404
        record = services.open_record(token)
        if record is None:
            raise Http404
        try:
            services.delete_workflow_document(record, document_id)
        except services.IntakeError as exc:
            if exc.status == 404:
                raise Http404 from exc
            raise
        return SeeOther(reverse("intake:admin_detail", args=[record.id]))

    def run(record):
        services.delete_workflow_document(record, document_id)
        return "", ""

    return _mutation(request, token, run)


def _offer_removal_undo(request, record, removal):
    kind = removal["kind"]
    statement = {"question": "Removed question.", "department": "Removed department.", "integration": "Removed integration."}[kind]
    key = secrets.token_urlsafe(16)
    request.session["intake_removal"] = {"record": str(record.pk), "key": key, "removal": removal}
    request.intake_undo = {"key": key, "statement": statement}


@require_POST
def field(request, token):
    def run(record):
        kind = request.POST.get("field", "")
        revision = request.POST.get("revision")
        mutation = request.POST.get("mutation_id")
        if kind in {"registry", "department"}:
            removal = {}
            services.toggle(record.id, request.POST, revision, mutation, removal=removal)
            if removal:
                _offer_removal_undo(request, record, removal)
            if kind == "registry":
                key = request.POST.get("registry_key", "")
                notice = "Integration removed." if request.POST.get("checked") != "1" else "Saved."
                return notice, f"registry-{key}"
            code = request.POST.get("department_code", "")
            notice = "Department removed." if request.POST.get("checked") != "1" else "Saved."
            return notice, f"department-{code}"
        services.save_field(record.id, request.POST, revision, mutation)
        return "Saved.", ""

    return _mutation(request, token, run)


@require_POST
def save(request, token):
    def run(record):
        services.save_form(record.id, request.POST, request.POST.get("revision"), request.POST.get("mutation_id"))
        return SAVE_NOTICE, ""

    return _mutation(request, token, run)


@require_POST
def add(request, token):
    def run(record):
        _record, focus = services.add_item(
            record.id, request.POST, request.POST.get("revision"), request.POST.get("mutation_id"),
        )
        kind = request.POST.get("kind", "")
        notice = {"question": "Question added.", "department": "Department added.", "write_in": "Integration added."}.get(
            kind, "Saved.",
        )
        return notice, focus

    return _mutation(request, token, run)


@require_POST
def remove(request, token):
    def run(record):
        revision, mutation_id = request.POST.get("revision"), request.POST.get("mutation_id")
        saved = request.session.get("intake_removal")
        if request.POST.get("undo"):
            if not saved or saved["record"] != str(record.pk) or saved["key"] != request.POST["undo"]:
                raise services.IntakeError("This removal can no longer be undone.", 409)
            services.restore_item(record.pk, request.POST, revision, mutation_id, saved["removal"])
            request.session.pop("intake_removal", None)
            return "Removal undone.", ""

        removal = {}
        _record, focus = services.remove_item(record.pk, request.POST, revision, mutation_id, removal=removal)
        kind = request.POST.get("kind", "")
        notice = {
            "question": "Removed question.", "department": "Removed department.", "integration": "Removed integration.",
        }.get(kind, "Saved.")
        if removal:
            _offer_removal_undo(request, record, removal)
        return notice, focus
    return _mutation(request, token, run)


def _julia_denied():
    response = JsonResponse({"ok": False}, status=401)
    return shield(response, noindex=True)


def _julia_authorized(request) -> bool:
    secret = settings.INTAKE_JULIA_SECRET or ""
    header = request.headers.get("Authorization", "")
    presented = header[7:] if header.startswith("Bearer ") else ""
    if not secret or not presented:
        return False
    left = presented.encode()
    right = secret.encode()
    if len(left) != len(right):
        return False
    return secrets.compare_digest(left, right)


@csrf_exempt
@require_POST
def julia(request):
    try:
        if len(request.body) > 1_048_576:
            raise RequestDataTooBig
    except RequestDataTooBig:
        return shield(JsonResponse({"ok": False}, status=413), noindex=True)
    if not _julia_authorized(request):
        return _julia_denied()
    tool_call_id = None
    try:
        try:
            payload, envelope_call_id, tool_call_id = _julia_payload(request)
        finally:
            services.enforce("julia", client_ip(request), settings.INTAKE_JULIA_MAX, settings.INTAKE_JULIA_WINDOW)
        if payload is None:
            raise services.IntakeError("That request is not valid.", 400)
        record, created = services.create_julia(
            call_id=envelope_call_id or payload.get("call_id", ""),
            email=payload.get("email") or payload.get("contact_email") or "",
            name=payload.get("name") or payload.get("contact_name") or "",
            organization=payload.get("organization") or payload.get("organization_name") or "",
            phone=payload.get("phone") or payload.get("contact_phone") or "",
        )
    except services.IntakeError as exc:
        response = _julia_result(tool_call_id, error=exc.message)
        if exc.status == 429:
            response["Retry-After"] = str(exc.retry_after or settings.INTAKE_JULIA_WINDOW)
        return response
    # The token stays in the email. This body is what Julia reads back on the call.
    if created:
        result = f"The intake form email was sent to {record.contact_email}."
    else:
        result = "The intake form email was already sent for this call; the caller already has their link."
    return _julia_result(tool_call_id, result=result)


def _julia_result(tool_call_id, **entry):
    if isinstance(tool_call_id, str) and tool_call_id:
        entry["toolCallId"] = tool_call_id
    return shield(JsonResponse({"results": [entry]}), noindex=True)


def _calendly_authorized(body, header):
    key = settings.CALENDLY_WEBHOOK_SIGNING_KEY
    if not key or not header.isascii():
        return False
    parts = dict(part.strip().split("=", 1) for part in header.split(",") if "=" in part)
    timestamp = parts.get("t", "")
    if not timestamp.isdecimal():
        return False
    digest = hmac.digest(key.encode(), timestamp.encode() + b"." + body, "sha256").hex()
    return hmac.compare_digest(digest, parts.get("v1", ""))


@csrf_exempt
@require_POST
def calendly(request):
    try:
        body = request.body
        if len(body) > 65536:
            raise RequestDataTooBig
    except RequestDataTooBig:
        return shield(JsonResponse({"ok": False}, status=413), noindex=True)
    if not _calendly_authorized(body, request.headers.get("Calendly-Webhook-Signature", "")):
        return shield(JsonResponse({"ok": False}, status=401), noindex=True)
    try:
        event = json.loads(body)
        services.handle_calendly_event(event)
    except (ValueError, OverflowError, RecursionError):
        return shield(JsonResponse({"ok": False}, status=400), noindex=True)
    return shield(JsonResponse({"ok": True}), noindex=True)


def _julia_payload(request):
    ctype = (request.content_type or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return request.POST, None, None
    try:
        data = json.loads(request.body.decode() or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise services.IntakeError("That request is not valid.", 400)
    if not isinstance(data, dict):
        raise services.IntakeError("That request is not valid.", 400)
    message = data.get("message")
    envelope = message if isinstance(message, dict) else data
    call_id = None
    for container in (envelope, data):
        call = container.get("call")
        if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"].strip():
            call_id = call["id"]
            break

    tool_calls = envelope.get("toolCallList", envelope.get("toolCalls"))
    if tool_calls is None:
        return envelope, call_id, None
    tool_call_id = None
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            function = tool_call.get("function") if isinstance(tool_call, dict) else None
            if not isinstance(function, dict) or function.get("name") not in (None, "start_client_intake"):
                continue
            tool_call_id = tool_call.get("id")
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except (json.JSONDecodeError, RecursionError):
                    break
            if isinstance(arguments, dict):
                return arguments, call_id, tool_call_id
    return None, call_id, tool_call_id


def _admin_page(request, *, error="", status=200):
    tab = "archived" if request.GET.get("tab") == "archived" else "open"
    rows = services.ClientRecord.objects.all()
    rows = rows.filter(archived_at__isnull=tab != "archived").order_by("-updated_at", "-created_at")
    paginator = Paginator(rows, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page") or 1)
    listed = []
    for record in page.object_list:
        listed.append({
            "id": record.id,
            "name": record.organization_name or "Client intake",
            "email": record.contact_email,
            "source": record.get_source_display(),
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "wizard_progress": services.saved_progress(record),
            "consultation_start_at": record.consultation_start_at,
            "archived": record.archived_at is not None,
        })

    def href(number):
        return f"?tab={tab}&page={number}"

    pagination = None
    if paginator.num_pages > 1:
        pagination = {
            "previous": href(page.previous_page_number()) if page.has_previous() else "",
            "next": href(page.next_page_number()) if page.has_next() else "",
            "pages": [
                {"n": number, "href": href(number), "current": number == page.number}
                for number in paginator.page_range
            ],
        }
    context = {
        "tab": tab, "rows": listed, "count": paginator.count, "pagination": pagination, "error": error,
    }
    if status != 200:
        return render(request, "intake/admin_list.html", context, status=status)

    if request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "intake-list-body":
        response = render(request, "intake/_admin_list_body.html", {**context, "refresh_button": True})
        response.headers["X-ABOS-Section-Scope"] = console.section_scope(request)
        return response

    context["refresh_url"] = reverse("intake:admin_list") + href(page.number)
    return console.render_section(request, "intake/admin_list.html", "intake/_admin_section.html", context)


@never_cache
@owner_only
@require_GET
@vary_on_headers("HX-Request", "X-ABOS-Section", "HX-Target")
def admin_list(request):
    return _admin_page(request)


@owner_only
@require_POST
def admin_start(request):
    try:
        services.enforce("create", client_ip(request), settings.INTAKE_CREATE_MAX, settings.INTAKE_CREATE_WINDOW)
        record = services.create_owner()
    except services.IntakeError as exc:
        response = _admin_page(request, error=exc.message, status=exc.status)
        if exc.retry_after:
            response["Retry-After"] = str(exc.retry_after)
        return response
    return SeeOther(f"/console/client-intakes/{record.id}/")


@owner_only
@require_GET
def admin_detail(request, record_id):
    record = services.get_record(record_id)
    if record is None:
        raise Http404("Not found.")
    return render(request, "intake/admin_detail.html", {
        "record": record,
        "resume_url": services.resume_url(record.token),
        "preview_url": _form_url(services.resume_url(record.token), True),
        "wizard_progress": services.saved_progress(record),
        "consultation_start_at": record.consultation_start_at,
        "documents": record.workflow_documents.defer("content").order_by("pk"),
    })


@owner_only
@require_POST
def admin_archive(request, record_id):
    record = services.get_record(record_id)
    if record is None:
        raise Http404("Not found.")
    services.archive(record)
    return SeeOther(f"/console/client-intakes/{record.id}/")


@owner_only
@require_POST
def admin_unarchive(request, record_id):
    record = services.get_record(record_id)
    if record is None:
        raise Http404("Not found.")
    services.unarchive(record)
    return SeeOther(f"/console/client-intakes/{record.id}/")


@owner_only
@require_POST
def admin_delete(request, record_id):
    try:
        services.delete_archived(record_id)
    except services.IntakeError as exc:
        return HttpResponse(exc.message, status=exc.status)
    url = reverse("intake:admin_list") + "?tab=archived"
    if request.headers.get("HX-Request") == "true":
        return HttpResponse(headers={"HX-Redirect": url})
    return SeeOther(url)


@owner_only
@require_GET
def admin_document(request, record_id, document_id):
    record = services.get_record(record_id)
    document = record.workflow_documents.filter(pk=document_id).first() if record else None
    if document is None:
        raise Http404
    return shield(FileResponse(
        BytesIO(document.content), as_attachment=True, filename=document.name,
        content_type="application/octet-stream",
    ), noindex=True)


@owner_only
@require_GET
def admin_export(request, record_id):
    record = services.get_record(record_id)
    if record is None:
        raise Http404("Not found.")
    payload = services.export_document(record)
    response = JsonResponse(payload, json_dumps_params={"indent": 2})
    response["Content-Disposition"] = f'attachment; filename="client-intake-{record.id}.json"'
    return response
