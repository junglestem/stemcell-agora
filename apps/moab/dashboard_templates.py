"""Dashboard templates (#259): a pinned view extended with append-only versions.

A template is a `Pin` (`kind=template`) in the same `shell_pin` store as a saved view. Editing it does not rewrite that row. It appends the next version, the way `tenancy.save_setting` appends a Smart Board policy revision. The spec is layout, components, and query shapes. It never holds staged rows.

Two checks gate a load, and neither is the author's grants:

  * the view object — the tenant owner, a `department:<code>` member, a named `user:<id>`, or `data.view` at an audience node;
  * the data — queries run under the viewer's own scope, so a template cannot widen what they can read.
"""
import hashlib
import json
import re
import uuid

from django.db import IntegrityError, router, transaction

from apps.access import services as access
from apps.tenancy import services as tenancy

from .boards.models import Pin, UserPreference
from .components.descriptors import BOARD_COMPONENTS, COMPONENTS, INTEGRATION_COMPONENTS, STRUCTURE
from .services import INTEGRATION_NAMES, PREFERENCES, STARRED_TEMPLATES


EXACT, OPEN = "exact", "open"
BINDINGS = (EXACT, OPEN)
EXPORT_KIND = "dashboard-template"
EXPORT_VERSION = 1
MAX_TITLE = 120
MAX_LANG = 20000
MAX_FILE = 100_000
FORBIDDEN = frozenset({"datasets", "rows", "payload", "facts", "records", "source_record"})
_COMPONENT_NAMES = set(COMPONENTS) | set(INTEGRATION_COMPONENTS) | set(BOARD_COMPONENTS) | {STRUCTURE}
_CALL = re.compile(r"\b([A-Z][A-Za-z0-9]*)\s*\(")
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,120}")
_KEY = re.compile(r"^[0-9a-f]{32}$")


class TemplateError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def author(user) -> bool:
    """Template authoring is the tenant owner seat, at the UI and at every write."""
    tenant = tenancy.deployment_tenant()
    return bool(tenant and user.is_authenticated and access.is_owner(user, tenant))


def _require_author(user):
    if not author(user):
        raise TemplateError("Only the tenant owner can change a template.", status=403)


def _nodes():
    tenant = tenancy.deployment_tenant()
    if tenant is None or not tenant.is_active:
        return []
    return [node for node in tenancy.nodes_of(tenant) if node.is_active]


def audience_choices(user) -> list[dict]:
    """Nodes this owner may publish a template to. Non-owners get none: they have no authoring form."""
    if not author(user):
        return []
    auth = access.authority(user)
    return [{"id": str(node.pk), "name": node.name} for node in _nodes() if auth.has_permission(node, "data.view")]


def department_audience(department: str) -> list[str]:
    """One department, in the deployment's own department list. The profile home's audience control posts its code."""
    if not isinstance(department, str) or not department or "." in department or ":" in department:
        raise TemplateError("Choose a department.")
    tenant = tenancy.deployment_tenant()
    known = {code for code, _name in access.departments(tenant)} if tenant is not None else set()
    if department not in known:
        raise TemplateError("Choose a department.")
    return [f"department:{department}"]


def _profile_tokens(audience) -> list[str]:
    if not isinstance(audience, list) or not audience or not all(isinstance(item, str) for item in audience):
        raise TemplateError("Choose a department.")
    chosen = list(dict.fromkeys(audience))
    for item in chosen:
        kind, _, value = item.partition(":")
        if kind not in ("department", "user") or not value or "." in value:
            raise TemplateError("Choose a department.")
    return chosen


def _audience(user, raw) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw or not all(isinstance(item, str) for item in raw):
        raise TemplateError("Choose who can load this template.")
    chosen = list(dict.fromkeys(raw))
    if len(chosen) > 40:
        raise TemplateError("Choose who can load this template.")
    allowed = {item["id"]: item["id"] for item in audience_choices(user)}
    if any(node not in allowed for node in chosen):
        raise TemplateError("Choose a node you can publish to.")
    return chosen


def _title(raw) -> str:
    title = " ".join(raw.split()) if isinstance(raw, str) else ""
    if not title or len(title) > MAX_TITLE:
        raise TemplateError("A name is one to 120 characters.")
    return title


def _slug(title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:MAX_TITLE].strip("-")
    return slug if _LABEL.fullmatch(slug or "") else "template"


def _label_taken(label: str) -> bool:
    return Pin.objects.filter(kind=Pin.TEMPLATE, label=label, version=1, retired=False).exists()


def _fresh_label(title: str) -> str:
    """A unique label for a template the shelf saved without one. The star stores that label."""
    base = _slug(title)
    candidate = base
    for number in range(2, 50):
        if not _label_taken(candidate):
            return candidate
        suffix = f"-{number}"
        candidate = f"{base[:MAX_TITLE - len(suffix)].strip('-')}{suffix}"
    raise TemplateError("That template label is already in use.", status=409)


def _check_label(label: str) -> None:
    if label != "" and (not isinstance(label, str) or not _LABEL.fullmatch(label)):
        raise TemplateError("Use up to 120 ASCII letters, digits, hyphens, or underscores for the label.")


def _label_conflict(exc: IntegrityError) -> bool:
    return getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) == "one_active_template_per_label"


def _binding(raw) -> str:
    if raw not in BINDINGS:
        raise TemplateError("Choose an exact dataset or an open binding.")
    return raw


def components_of(lang: str) -> list[str]:
    return [name for name in dict.fromkeys(_CALL.findall(lang or "")) if name in _COMPONENT_NAMES]


def _reject_record_data(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in FORBIDDEN:
                raise TemplateError("A template file holds the layout and the query shapes, not record data.")
            _reject_record_data(item)
    elif isinstance(value, list):
        for item in value:
            _reject_record_data(item)


def _queries(raw, *, drop_integration: bool) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > 6:
        raise TemplateError("A template needs its query shapes.")
    cleaned = []
    for query in raw:
        if not isinstance(query, dict):
            raise TemplateError("A template needs its query shapes.")
        _reject_record_data(query)
        if not isinstance(query.get("id"), str) or not isinstance(query.get("entity"), str) or not isinstance(query.get("select"), list):
            raise TemplateError("A template needs its query shapes.")
        kept = dict(query)
        if drop_integration:
            kept.pop("integration", None)
        cleaned.append(kept)
    return cleaned


def captured_spec(spec: dict, binding: str) -> dict:
    """Layout, components, and query shapes. Exact binding keeps the dataset keys. Open binding leaves them for load time."""
    if not isinstance(spec, dict):
        raise TemplateError("Open a board to save as a template.")
    _reject_record_data(spec)
    lang = spec.get("lang")
    if not isinstance(lang, str) or not lang.strip() or len(lang) > MAX_LANG:
        raise TemplateError("Open a board to save as a template.")
    keys = spec.get("keys")
    if isinstance(keys, str) and keys:
        keys = [keys]
    if not isinstance(keys, list) or not all(isinstance(key, str) and key for key in keys):
        one = spec.get("integration")
        keys = [one] if isinstance(one, str) and one else []
    if binding == EXACT and not keys:
        raise TemplateError("An exact template needs the dataset it was saved from.")
    open_binding = binding == OPEN
    summary = spec.get("summary") if isinstance(spec.get("summary"), str) else ""
    return {
        "keys": [] if open_binding else list(dict.fromkeys(keys)),
        "queries": _queries(spec.get("queries") or [], drop_integration=open_binding),
        "lang": lang if lang.endswith("\n") else lang.rstrip() + "\n",
        "summary": summary.strip()[:300],
        "components": components_of(lang),
    }


def fixed_spec(spec: dict) -> dict:
    """Capture one integration for a pin or a template.

    Queries may span that integration's datasets. Each query keeps the dataset
    it reads, and a second integration is refused. Exact and open template
    authoring both record that integration; on load, each query runs against
    its own dataset under the viewer's scope.
    """
    stored = captured_spec(spec, EXACT)
    keys, queries = stored["keys"], stored["queries"]
    default = keys[0] if len(keys) == 1 else None
    integrations = set()
    for item in queries:
        key = item.get("integration", default)
        if not isinstance(key, str) or key not in keys:
            raise TemplateError("Choose the integration used by this board.")
        integrations.add(key)
    if len(integrations) != 1:
        raise TemplateError("A saved board must use one integration.")
    stored["keys"] = [integrations.pop()]
    for item in queries:
        item.pop("integration", None)
    return stored


def pin_spec(spec: dict, *, from_cache: bool) -> dict:
    """Snapshot pins retain the entire context that served the cached answer (#586)."""
    if from_cache:
        return captured_spec(spec, EXACT)
    return fixed_spec(spec)


def template_spec(spec: dict) -> dict:
    """A template captures the query shapes for one integration."""
    return fixed_spec(spec)


def spec_of(pin: Pin) -> dict:
    spec = pin.spec if isinstance(pin.spec, dict) else {}
    keys = spec.get("keys")
    if not isinstance(keys, list) or not keys:
        keys = list(pin.sources or [])
    return {
        "keys": list(keys),
        "queries": list(spec.get("queries") or []),
        "lang": spec.get("lang") or pin.lang,
        "summary": spec.get("summary") or "",
        "components": list(spec.get("components") or components_of(spec.get("lang") or pin.lang)),
    }


def _spec_key(template_key: str, version: int) -> str:
    return hashlib.sha256(f"{template_key}:{version}".encode()).hexdigest()


def _versions(template_key: str, *, include_retired=False):
    rows = Pin.objects.filter(template_key=template_key, kind=Pin.TEMPLATE).order_by("-version")
    return rows if include_retired else rows.filter(retired=False)


def profile_revision(template_key, version):
    if not isinstance(template_key, str) or not _KEY.fullmatch(template_key) or type(version) is not int:
        return None
    return _versions(template_key, include_retired=True).filter(version=version).first()


def current(template_key: str) -> Pin | None:
    if not isinstance(template_key, str) or not _KEY.fullmatch(template_key):
        return None
    return _versions(template_key).first()


def current_by_label(label: str) -> Pin | None:
    if not isinstance(label, str) or not _LABEL.fullmatch(label):
        return None
    return Pin.objects.filter(kind=Pin.TEMPLATE, label=label, retired=False).order_by("-version").first()


def _at(template_key: str, version: int | None) -> Pin | None:
    row = current(template_key)
    if row is None or version is None:
        return row
    return _versions(template_key).filter(version=version).first()


def _department_member(user, code: str) -> bool:
    """A department audience member holds that department's role grant (#275). The owner's seat is not consulted here."""
    tenant = tenancy.deployment_tenant()
    if tenant is None or not code:
        return False
    return code in access.integration_department_claims(user, tenant)


def can_load(user, pin: Pin) -> bool:
    """Access to the view object. The author's data grants are not consulted.

    Audience entries are org node ids (templates saved before department audiences), `department:<code>`
    role grants, or `user:<id>` named users. Data reads stay on the viewer's own grants either way.
    """
    if pin is None or pin.kind != Pin.TEMPLATE or pin.retired:
        return False
    return audience_allows(user, pin.audience)


def audience_allows(user, audience):
    if not user.is_authenticated:
        return False
    if author(user):
        return True
    audience = [node for node in audience if isinstance(node, str)] if isinstance(audience, list) else []
    if not audience:
        return False
    named = f"user:{user.pk}"
    for item in audience:
        if item == named:
            return True
        if item.startswith("department:") and _department_member(user, item.split(":", 1)[1]):
            return True
    nodes = {item for item in audience if not item.startswith(("department:", "user:"))}
    if not nodes:
        return False
    auth = access.authority(user)
    for node in _nodes():
        if str(node.pk) in nodes and auth.has_permission(node, "data.view"):
            return True
    return False


def _stars(values):
    stars = values.get(STARRED_TEMPLATES)
    return stars if isinstance(stars, PREFERENCES[STARRED_TEMPLATES]) else {}


def starred_labels(user):
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first() or {}
    return _stars(values)


def _star_context(pin):
    sources = pin.sources or []
    if pin.label and len(sources) == 1 and sources[0] in INTEGRATION_NAMES:
        return sources[0]
    return None


# A missing entry means this viewer has not chosen. QuickBooks then opens QBO-01.
# An empty string is an explicit clear, and that choice stays on the next visit.
STANDARD_LABELS = {"quickbooks": "QBO-01"}


def _chosen_label(stars, context):
    """The viewer's label, '' when they cleared it, or None when they have not chosen."""
    if context not in stars:
        return None
    label = stars[context]
    if isinstance(label, str) and _LABEL.fullmatch(label):
        return label
    return ""


def _marked(stars, context, label):
    chosen = _chosen_label(stars, context)
    if chosen is None:
        return STANDARD_LABELS.get(context) == label
    return chosen == label


def set_star(user, scope, key, starred):
    """Remember one label for this integration, or record that the viewer cleared it."""
    pin = current(key)
    context = _star_context(pin) if pin and can_load(user, pin) else None
    if context is None or context not in scope.integration_keys:
        raise TemplateError("That template is not available as a default.", status=404)
    with transaction.atomic(using=router.db_for_write(UserPreference)):
        row, _ = UserPreference.objects.select_for_update().get_or_create(user_sub=str(user.pk))
        stars = _stars(row.values)
        if starred:
            stars[context] = pin.label
        else:
            current_label = stars[context] if context in stars else STANDARD_LABELS.get(context)
            if current_label == pin.label:
                stars[context] = ""
        if stars:
            row.values[STARRED_TEMPLATES] = stars
        else:
            row.values.pop(STARRED_TEMPLATES, None)
        row.save(update_fields=["values", "updated_at"])


def default_for(user, sources):
    """The template a single-integration context opens.

    No personal star on QuickBooks opens QBO-01. A stored empty label does not.
    """
    if len(sources) != 1 or sources[0] not in INTEGRATION_NAMES:
        return None
    context = sources[0]
    chosen = _chosen_label(starred_labels(user), context)
    label = STANDARD_LABELS.get(context) if chosen is None else chosen
    if not label:
        return None
    pin = current_by_label(label)
    if pin is None or _star_context(pin) != context:
        return None
    frame = frame_for(user, pin.template_key)
    if frame and frame["spec"]["keys"] == sources:
        return {"id": pin.template_key, "title": pin.title}
    return None


def _describe(pin: Pin, *, owner: bool, stars, scope) -> dict:
    item = {
        "id": pin.template_key,
        "title": pin.title,
        "binding": pin.binding,
        "version": pin.version,
        "state": "ready",
        "sources": list(pin.sources or []),
        "removable": owner,
        "load_label": "Load this template",
    }
    if pin.label:
        item["label"] = pin.label
    context = _star_context(pin)
    if context and context in scope.integration_keys:
        item["star_context"] = context
        item["starred"] = _marked(stars, context, pin.label)
    if owner:
        item["remove_label"] = "Delete template"
        item["audience"] = list(pin.audience or [])
        item["versions"] = [
            {"version": row.version, "created_at": row.created_at.isoformat()}
            for row in _versions(pin.template_key).order_by("-version")
        ]
    return item


def library(user, scope=None) -> list[dict]:
    """Current version of each template this viewer may load."""
    owner = author(user)
    rows = Pin.objects.filter(kind=Pin.TEMPLATE, retired=False).exclude(template_key="").order_by("template_key", "-version", "-id")
    seen = {}
    for row in rows:
        seen.setdefault(row.template_key, row)
    visible = [row for row in seen.values() if can_load(user, row)]
    visible.sort(key=lambda row: (row.title.lower(), row.template_key))
    if scope is None:
        from .document_views import scope_for

        scope = scope_for(user, enabled_integrations_only=True)
    stars = starred_labels(user)
    return [_describe(row, owner=owner, stars=stars, scope=scope) for row in visible]


def _write(user, *, template_key, version, title, audience, spec, question, label=""):
    lang = spec["lang"]
    sources = list(spec["keys"])
    return Pin.objects.create(
        title=title, lang=lang, owner_sub=str(user.pk), kind=Pin.TEMPLATE, sources=sources,
        spec=spec, spec_key=_spec_key(template_key, version), claimed=False, question=question or "",
        template_key=template_key, version=version, binding=EXACT, audience=audience, label=label,
    )


def _audit(user, action, pin: Pin):
    tenant = tenancy.deployment_tenant()
    if tenant is None:
        return
    access.record_audit(action, actor=user, tenant=tenant, detail={
        "template": pin.template_key, "version": pin.version, "binding": pin.binding,
    })


def create(user, spec: dict, *, title, binding, audience, question="", label="", ensure_label=False) -> Pin:
    _require_author(user)
    _binding(binding)
    title = _title(title)
    _check_label(label)
    nodes = _audience(user, audience)
    stored = template_spec(spec)
    template_key = uuid.uuid4().hex
    attempts = 5 if label == "" and ensure_label else 1
    pin = None
    for attempt in range(attempts):
        try:
            with transaction.atomic(using=router.db_for_write(Pin)):
                chosen = _fresh_label(title) if label == "" and ensure_label else label
                pin = _write(
                    user, template_key=template_key, version=1, title=title, audience=nodes,
                    spec=stored, question=question, label=chosen,
                )
            break
        except IntegrityError as exc:
            if not _label_conflict(exc) or label != "" or not ensure_label or attempt + 1 == attempts:
                if _label_conflict(exc):
                    raise TemplateError("That template label is already in use.", status=409) from exc
                raise
    _audit(user, "dashboard_template.save", pin)
    return pin


def create_profile(user, spec: dict, *, title, binding, audience, question="") -> Pin:
    """A Lang profile written from the profile home. Only the owner can author it."""
    _require_author(user)
    _binding(binding)
    title = _title(title)
    tokens = _profile_tokens(audience)
    stored = template_spec(spec)
    template_key = uuid.uuid4().hex
    with transaction.atomic(using=router.db_for_write(Pin)):
        pin = _write(user, template_key=template_key, version=1, title=title, audience=tokens, spec=stored, question=question)
    _audit(user, "dashboard_template.save", pin)
    return pin


def revise_profile(user, template_key: str, *, title, binding, audience, spec, question="") -> Pin:
    """Append a Lang profile version. The previous row is left as it was."""
    _require_author(user)
    _binding(binding)
    title = _title(title)
    tokens = _profile_tokens(audience)
    stored = template_spec(spec)
    with transaction.atomic(using=router.db_for_write(Pin)):
        _versions(template_key, include_retired=True).select_for_update().filter(version=1).first()
        previous = _versions(template_key).first()
        if previous is None:
            raise TemplateError("That profile is not available.", status=404)
        pin = _write(
            user, template_key=template_key, version=previous.version + 1, title=title,
            audience=tokens, spec=stored, question=question or previous.question, label=previous.label,
        )
    _audit(user, "dashboard_template.save", pin)
    return pin


def _reserve_label(template_key: str, previous: Pin, title: str, requested) -> str:
    """Keep the label the star already stores. A blank template takes one on the next save."""
    if previous.label:
        return previous.label
    if requested is None or requested == "":
        chosen = _fresh_label(title)
    elif not isinstance(requested, str) or not _LABEL.fullmatch(requested):
        raise TemplateError("Use up to 120 ASCII letters, digits, hyphens, or underscores for the label.")
    else:
        chosen = requested
    original = previous if previous.version == 1 else _versions(template_key).filter(version=1).first()
    if original is not None and not original.label:
        original.label = chosen
        original.save(update_fields=["label"])
    return chosen


def revise(user, template_key: str, *, title, binding, audience, spec=None, question=None, copy_version=None, label=None) -> Pin:
    """Append the next version. The previous row's spec is left as it was."""
    _require_author(user)
    _binding(binding)
    title = _title(title)
    nodes = _audience(user, audience)
    try:
        with transaction.atomic(using=router.db_for_write(Pin)):
            _versions(template_key).select_for_update().filter(version=1).first()
            previous = _versions(template_key).select_for_update().first()
            if previous is None:
                raise TemplateError("That template is not available to you.", status=404)
            if spec is None:
                source = previous if copy_version is None else _versions(template_key).filter(version=copy_version).first()
                if source is None:
                    raise TemplateError("That version is not available.", status=404)
                spec = spec_of(source)
                question = source.question if question is None else question
            stored = template_spec(spec)
            chosen = _reserve_label(template_key, previous, title, label)
            pin = _write(
                user, template_key=template_key, version=previous.version + 1, title=title,
                audience=nodes, spec=stored, question=question if question is not None else previous.question,
                label=chosen,
            )
    except IntegrityError as exc:
        if _label_conflict(exc):
            raise TemplateError("That template label is already in use.", status=409) from exc
        raise
    _audit(user, "dashboard_template.save", pin)
    return pin


def _profile_row(pin):
    return any(isinstance(item, str) and item.startswith(("department:", "user:")) for item in pin.audience or [])


def _drop(user, template_key: str) -> None:
    with transaction.atomic(using=router.db_for_write(Pin)):
        _versions(template_key).select_for_update().filter(version=1).first()
        rows = list(_versions(template_key).select_for_update())
        if not rows:
            raise TemplateError("That template is not available to you.", status=404)
        if any(_profile_row(row) for row in rows):
            raise TemplateError("Retire this board from Smart Board policy to preserve its history.", status=409)
        Pin.objects.filter(pk__in=[row.pk for row in rows]).delete()
    _audit(user, "dashboard_template.delete", rows[0])


def remove(user, template_key: str) -> None:
    _require_author(user)
    _drop(user, template_key)


def retire_profile(user, template_key: str) -> None:
    """The profile home retires a system board. It leaves every list; the setting history stays."""
    _require_author(user)
    with transaction.atomic(using=router.db_for_write(Pin)):
        _versions(template_key, include_retired=True).select_for_update().filter(version=1).first()
        rows = list(_versions(template_key))
        if not rows:
            raise TemplateError("That profile is not available.", status=404)
        Pin.objects.filter(pk__in=[row.pk for row in rows]).update(retired=True)
    _audit(user, "dashboard_template.delete", rows[0])


def deletable_versions(user, template_key):
    _require_author(user)
    rows = list(_versions(template_key))
    if any(_profile_row(row) for row in rows):
        return []
    return [row for row in rows if row.version > 1]


def remove_version(user, template_key: str, version: int) -> Pin:
    """Drop one revision. Version 1 stays, the same rule as the original Smart Board policy."""
    _require_author(user)
    if version < 2:
        raise TemplateError("The original template version is permanent.", status=403)
    with transaction.atomic(using=router.db_for_write(Pin)):
        current_row = _versions(template_key).select_for_update().first()
        if current_row is None:
            raise TemplateError("That template is not available to you.", status=404)
        rows = _versions(template_key)
        if any(_profile_row(row) for row in rows):
            raise TemplateError("Edit this board’s revisions from Smart Board policy.", status=409)
        deleted, _ = rows.filter(version=version).delete()
        if not deleted:
            raise TemplateError("That version is not available.", status=404)
        survivor = _versions(template_key).first()
    _audit(user, "dashboard_template.delete", current_row)
    return survivor


def frame_for(user, template_key: str) -> dict | None:
    """The applied template's form, or None when this viewer may not load it."""
    pin = current(template_key)
    if not can_load(user, pin):
        return None
    try:
        spec = apply_spec(pin)
    except TemplateError:
        return None
    return {"lang": pin.lang, "spec": spec, "binding": EXACT}


def load_pin(user, template_key: str, version: int | None):
    pin = _at(template_key, version)
    if not can_load(user, pin):
        return None
    if version is not None and version != current(template_key).version and not author(user):
        return None
    return pin


def apply_spec(pin: Pin) -> dict:
    """Use the recorded context. Old open captures with no source must be republished."""
    try:
        return template_spec(spec_of(pin))
    except TemplateError as exc:
        raise TemplateError("The owner must save this board with a fixed dataset before it can be opened.", status=409) from exc


def document_of(pin: Pin) -> dict:
    spec = spec_of(pin)
    return {
        "v": EXPORT_VERSION,
        "kind": EXPORT_KIND,
        "title": pin.title,
        **({"label": pin.label} if pin.label else {}),
        "binding": pin.binding,
        "question": pin.question,
        "spec": {
            "keys": [] if pin.binding == OPEN else list(spec["keys"]),
            "queries": spec["queries"],
            "lang": spec["lang"],
            "summary": spec["summary"],
            "components": spec["components"],
        },
    }


def export_bytes(user, template_key: str, version: int | None) -> tuple[str, bytes]:
    _require_author(user)
    pin = _at(template_key, version)
    if pin is None:
        raise TemplateError("That template is not available to you.", status=404)
    body = document_of(pin)
    _reject_record_data(body)
    raw = json.dumps(body, indent=2, sort_keys=True).encode()
    slug = re.sub(r"[^a-z0-9]+", "-", pin.title.lower()).strip("-") or "template"
    return f"{slug}.json", raw


def import_file(user, raw: bytes, *, audience) -> Pin:
    _require_author(user)
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_FILE:
        raise TemplateError("Choose a template file of up to 100 KB.")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise TemplateError("That file is not a template.") from exc
    if not isinstance(parsed, dict) or parsed.get("v") != EXPORT_VERSION or parsed.get("kind") != EXPORT_KIND:
        raise TemplateError("That file is not a template.")
    if any(key in parsed for key in ("audience", "owner", "owner_sub", "datasets", "rows")):
        raise TemplateError("A template file holds the layout and the query shapes, not record data.")
    _reject_record_data(parsed)
    question = parsed.get("question")
    return create(
        user, parsed.get("spec"), title=parsed.get("title"), binding=parsed.get("binding"), audience=audience,
        question=question if isinstance(question, str) else "", label=parsed.get("label", ""),
    )
