"""Analytics view preferences and the tenant's profile home (prompt or Lang)."""
import json

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.access import services as access
from apps.tenancy import services as tenancy

from . import dashboard_templates as templates
from . import integrations, policy_selection, selected_context
from .boards.models import UserPreference
from .components import validate as lang_validate
from .document_views import scope_for
from .integrations import generation, query

MAX_POLICY_LENGTH = 12000


def enabled(user):
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first()
    return (values or {}).get("smart_board", True)


def profile_document(text: str) -> dict | None:
    """Decode a versioned profile document. Legacy prompts are stored as plain text."""
    if not isinstance(text, str) or not text.lstrip().startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, dict) and parsed.get("profile") in ("lang", "prompt"):
        return parsed
    return None


def preference_document(user):
    """The stored preference document, or None when this viewer has no row."""
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first()
    return None if values is None else dict(values)


def apply_preferences(user, values, *, only_unset=False):
    """Write preference keys the way the settings endpoint does.

    ``only_unset`` leaves a key that is already stored. ``display_theme`` is the
    retired name and is dropped on every write.
    """
    alias = router.db_for_write(UserPreference)
    with transaction.atomic(using=alias):
        row, _ = UserPreference.objects.select_for_update().get_or_create(user_sub=str(user.pk))
        chosen = dict(values)
        if only_unset:
            chosen = {key: value for key, value in chosen.items() if key not in row.values}
        row.values.pop("display_theme", None)
        row.values.update(chosen)
        row.save(update_fields=["values", "updated_at"])


def restore_preferences(user, document):
    """Put the preference document back, including deleting a row this process created."""
    alias = router.db_for_write(UserPreference)
    with transaction.atomic(using=alias):
        if document is None:
            UserPreference.objects.filter(user_sub=str(user.pk)).delete()
            return
        row, _ = UserPreference.objects.select_for_update().get_or_create(user_sub=str(user.pk))
        row.values = dict(document)
        row.save(update_fields=["values", "updated_at"])


def generation_policy(user):
    """The prompt profile used to assist, or None when the toggle is off or the current profile is Lang.

    Lang is a system board, not an enrichment of a question, so it never replaces the literal policy.
    """
    if not enabled(user):
        return None
    current = tenancy.setting_versions(tenancy.deployment_tenant(), tenancy.SMART_BOARD_POLICY).first()
    if current is None:
        return None
    document = profile_document(current.text)
    if document is not None and document.get("profile") == "lang":
        return None
    if not templates.audience_allows(user, document.get("audience") if document else []):
        return None
    if document is not None and document.get("profile") == "prompt":
        text = document.get("text")
        return text if isinstance(text, str) and text.strip() else None
    return current.text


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
    lang_draft = None
    # A version field without policy text or Lang is the dropdown. Saving text, or saving Lang, are the other POSTs.
    choosing = request.method == "POST" and "version" in request.POST and "text" not in request.POST and "lang" not in request.POST
    if request.method == "POST" and "lang" in request.POST:
        if not templates.author(request.user):
            raise PermissionDenied
        saved, error, lang_draft = _save_lang(request, tenant)
    elif request.method == "POST" and not choosing:
        text = request.POST.get("text", "").replace("\r\n", "\n")
        if not text.strip() or len(text) > MAX_POLICY_LENGTH or "\x00" in text:
            error = f"Enter policy text of up to {MAX_POLICY_LENGTH:,} characters."
        else:
            try:
                audience = templates.department_audience(request.POST.get("department", ""))
            except templates.TemplateError as exc:
                error = exc.message
            else:
                saved = tenancy.save_setting(tenant, tenancy.SMART_BOARD_POLICY, json.dumps({
                    "profile": "prompt", "text": text, "audience": audience,
                }, sort_keys=True), actor_id=request.user.pk)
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
    return _render_editor(request, versions, current, selected, text=text, error=error, saved=saved, lang_draft=lang_draft)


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


def _profile_fields(selected, lang_draft):
    document = None if lang_draft else profile_document(selected.text)
    pin = templates.profile_revision(document.get("template"), document.get("version")) if document and document.get("profile") == "lang" else None
    department = ""
    if document:
        for item in document.get("audience") or []:
            if isinstance(item, str) and item.startswith("department:"):
                department = item.split(":", 1)[1]
                break
    draft = lang_draft or {}
    spec = templates.spec_of(pin) if pin is not None else {}
    keys = spec.get("keys", [])
    queries = spec.get("queries", [])
    dataset = f"{keys[0]}:{queries[0]['entity']}" if len(keys) == 1 and queries else ""
    return {
        "mode": "lang" if pin is not None or draft else "prompt",
        "lang": draft.get("lang", pin.lang if pin is not None else ""),
        "title": draft.get("title", pin.title if pin is not None else ""),
        "binding": draft.get("binding", pin.binding if pin is not None else templates.EXACT),
        "department": draft.get("department", department),
        "dataset": draft.get("dataset", dataset),
        "template": draft.get("template", pin.template_key if pin is not None and not pin.retired else ""),
        "prompt": "" if (document and document.get("profile") == "lang") or pin is not None or draft else (document.get("text", "") if document else selected.text),
    }


def _render_editor(request, versions, current, selected, *, text="", error=None, saved=None, deleted=None, lang_draft=None):
    if selected is None:
        raise Http404
    profile = _profile_fields(selected, lang_draft)
    if lang_draft and error:
        shown = ""
    elif error and text:
        shown = text
    else:
        shown = profile["prompt"]
    tenant = tenancy.deployment_tenant()
    can_author = templates.author(request.user)
    sources = []
    if can_author:
        scope = scope_for(request.user)
        sources = integrations.catalog(scope, dynamic=True)
        context = request.POST.get("context_source", request.GET.get("context_source"))
        if context is None:
            cached = selected_context.read(scope.owner_sub) or []
            context = cached[0] if len(cached) == 1 else None
        matching = [source for source in sources if source.key == context]
        if matching and not profile["dataset"] and lang_draft is None:
            sources = matching
    datasets = [
        (f"{source.key}:{entity.name}", f"{source.display_name} · {entity.name}")
        for source in sources for entity in source.schema.entities
    ]
    if not profile["dataset"] and lang_draft is None and len(datasets) == 1:
        profile["dataset"] = datasets[0][0]
    return render(request, "shell/_smart_board_policy.html", {
        "current": current.version, "selected": selected.version,
        "text": shown, "error": error, "saved": saved,
        "versions": versions.values("version", "created_at"),
        "max_length": MAX_POLICY_LENGTH, "deleted": deleted,
        "lang_error": error if lang_draft else None,
        "prompt_error": error if lang_draft is None else None,
        "can_author_lang": can_author,
        "datasets": datasets,
        "dataset_values": {value for value, _ in datasets},
        "profile": profile, "lang_limit": lang_validate.MAX_CHARS,
        "departments": access.departments(tenant) if tenant is not None else [],
    })


def _lang_queries(source, dataset, scope):
    if not source.strip() or len(source) > lang_validate.MAX_CHARS or "\x00" in source:
        raise templates.TemplateError(f"Enter a Lang profile of up to {lang_validate.MAX_CHARS:,} characters.")
    key, _, name = dataset.rpartition(":")
    selected = generation._selected(key, scope)
    entity = selected[0].schema.entity(name) if selected else None
    if entity is None:
        raise templates.TemplateError("Choose an available dataset.")
    columns = {field.name: field.type for field in entity.fields}
    result = lang_validate.validate(
        source if source.endswith("\n") else source + "\n",
        scope=scope, surface="integration", dataset_columns=columns,
    )
    if not result.ok:
        raise templates.TemplateError(result.errors[0])
    if not result.datasets:
        raise templates.TemplateError("Reference the selected dataset in the Lang profile.")
    shapes = [
        {"id": alias, "entity": entity.name, "select": result.dataset_fields.get(alias) or [entity.fields[0].name]}
        for alias in result.datasets
    ]
    try:
        queries = query.parse(shapes, selected[0].schema)
    except query.QueryError as exc:
        raise templates.TemplateError(exc.problems[0]) from exc
    return key, [item.describe() for item in queries]


def _save_lang(request, tenant):
    """Save a Lang profile, or return (None, error, draft) without writing."""
    lang_source = request.POST.get("lang", "").replace("\r\n", "\n")
    title = request.POST.get("title", "")
    department = request.POST.get("department", "")
    dataset = request.POST.get("dataset", "").strip()
    template_key = request.POST.get("template", "").strip()
    draft = {
        "lang": lang_source, "title": title,
        "department": department, "dataset": dataset, "template": template_key,
    }
    try:
        key, queries = _lang_queries(lang_source, dataset, scope_for(request.user))
        audience = templates.department_audience(department)
        spec = {"keys": [key], "queries": queries, "lang": lang_source, "summary": title}
        if template_key:
            pin = templates.revise_profile(
                request.user, template_key, title=title, binding=templates.EXACT, audience=audience, spec=spec, question=title,
            )
        else:
            pin = templates.create_profile(
                request.user, spec, title=title, binding=templates.EXACT, audience=audience, question=title if isinstance(title, str) else "",
            )
    except templates.TemplateError as exc:
        return None, exc.message, draft
    saved = tenancy.save_setting(tenant, tenancy.SMART_BOARD_POLICY, json.dumps({
        "profile": "lang", "template": pin.template_key, "version": pin.version,
        "title": pin.title, "binding": pin.binding, "audience": list(pin.audience or []),
    }, sort_keys=True), actor_id=request.user.pk)
    return saved, None, None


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
        revision = _named_revision(tenancy.setting_versions(tenant, tenancy.SMART_BOARD_POLICY), str(version))
        document = profile_document(revision.text)
        if document and document["profile"] == "lang" and not templates.author(request.user):
            raise PermissionDenied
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


@never_cache
@require_POST
def retire(request):
    """Retire the system board a Lang profile assigned. It leaves every list."""
    tenant = tenancy.deployment_tenant()
    if not templates.author(request.user):
        raise PermissionDenied
    template_key = request.POST.get("template", "")
    try:
        templates.retire_profile(request.user, template_key)
    except templates.TemplateError as exc:
        if exc.status == 403:
            raise PermissionDenied from None
        raise Http404 from None
    access.record_audit(
        "smart_board_policy.retire", actor=request.user, tenant=tenant, detail={"template": template_key},
    )
    versions = tenancy.setting_versions(tenant, tenancy.SMART_BOARD_POLICY)
    current = versions.first()
    return _render_editor(request, versions, current, current, deleted=None)
