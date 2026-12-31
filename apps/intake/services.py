"""Client intake records.

The integration list is `apps.moab.services.intake_catalog` (a projection of
`apps.moab.integrations.catalog`), read when that step renders. The department
list is a snapshot of `apps.access.services.canonical_departments`, copied once
when the record is created. Nothing here enables a collector or stores a credential.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta, timezone as dt_timezone
from urllib.parse import urljoin, urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.access.services import canonical_departments
from apps.core.services import MAX_BYTES as LOGO_MAX_BYTES
from apps.core.services import LogoImageError, analyze_plate
from apps.moab.services import (
    DOCUMENT_MAX_FILE_BYTES, DOCUMENT_MAX_TOTAL_BYTES, DocumentUploadError,
    document_accept_attribute, intake_catalog, validate_document_upload,
)
from apps.outbox.services import enqueue

from .models import ClientRecord, DepartmentChoice, IntegrationChoice, MutationReceipt, Question, RateHit

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_MUTATION_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_CODE_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_QKEY = re.compile(r"^q_([0-9a-f-]{36})_(prompt|desired)$")
_DEVICE = ("sensor", "device", "twin", "camera", "plc", "mqtt", "modbus", "home assistant", "unifi")

ORG_MAX = 200
NAME_MAX = 200
EMAIL_MAX = 254
PHONE_MAX = 40
CONTACT_LIMITS = {
    "organization_name": ORG_MAX, "contact_name": NAME_MAX,
    "contact_email": EMAIL_MAX, "contact_phone": PHONE_MAX, "company_website_url": 2048,
}
LOGO_MODES = ("light", "dark")
_website_validator = URLValidator(schemes=["http", "https"])

WRITE_IN_MAX = 80
QUESTION_MAX = 500
DESIRED_MAX = 4000
DEPT_NAME_MAX = 80
MAX_QUESTIONS = 10
MAX_WRITE_INS = 25
MAX_CUSTOM_DEPARTMENTS = 25
SNAPSHOT = "intake_snapshot"
PROVENANCE = {"authored_by": "client", "placement": None}


class IntakeError(Exception):
    def __init__(self, message, status=400, retry_after=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.retry_after = retry_after


def resume_url(token: str) -> str:
    """Absolute link from the deployment origin. Not the request host."""
    return f"{settings.AGORA_ISSUER.rstrip('/')}/client-intake/r/{token}/"


def resume_path(token: str) -> str:
    return f"/client-intake/r/{token}/"


def contact_url() -> str:
    raw = (getattr(settings, "INTAKE_CONTACT_URL", "") or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return raw
    return ""


def enforce(scope: str, raw_key: str, maximum: int, window: int) -> None:
    """Record the attempt, then reject when this window is already over the limit."""
    digest = hmac.new(
        settings.SECRET_KEY.encode(), f"intake:{scope}:{raw_key}".encode(), hashlib.sha256,
    ).hexdigest()
    now = timezone.now()
    # The web process leaves `default` as a dummy engine. Bind the transaction to the
    # write alias, as locations and the outbox drain do, or the router rejects the insert.
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        RateHit.objects.create(scope=scope, key_hash=digest, at=now)
        count = RateHit.objects.filter(
            scope=scope, key_hash=digest, at__gte=now - timedelta(seconds=window),
        ).count()
        RateHit.objects.filter(at__lt=now - timedelta(seconds=window * 4)).delete()
    if count > maximum:
        raise IntakeError("Too many requests. Wait and try again.", 429, retry_after=window)


def open_record(token: str) -> ClientRecord | None:
    """Exact token lookup. Archived and unknown tokens are both missing."""
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    return ClientRecord.objects.filter(token=token, archived_at__isnull=True).first()


def open_issued(record_id) -> ClientRecord | None:
    """The browser that just started a form, by record id. Not a resume credential."""
    if not record_id:
        return None
    try:
        return ClientRecord.objects.filter(pk=record_id, archived_at__isnull=True).first()
    except (ValidationError, ValueError, TypeError):
        return None


def get_record(record_id) -> ClientRecord | None:
    return ClientRecord.objects.filter(pk=record_id).first()


def _department_snapshot() -> list[dict]:
    """Copy the canonical registry. Later edits to that registry do not touch this list."""
    return [{"code": code, "name": name} for code, name in canonical_departments()]


def _insert_record(**fields) -> ClientRecord:
    """Every door inserts here, so the department snapshot is taken on one path."""
    return ClientRecord.objects.create(department_snapshot=_department_snapshot(), **fields)


def create_self_serve(start_key: str) -> tuple[ClientRecord, bool]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", start_key or ""):
        raise IntakeError("Start the form again.", 400)
    existing = ClientRecord.objects.filter(start_key=start_key).first()
    if existing is not None:
        return existing, False
    for _ in range(5):
        token = secrets.token_urlsafe(32)
        try:
            with transaction.atomic(using=settings.AGORA_DB_ALIAS):
                return _insert_record(
                    source=ClientRecord.SELF_SERVE, start_key=start_key, token=token,
                ), True
        except IntegrityError:
            existing = ClientRecord.objects.filter(start_key=start_key).first()
            if existing is not None:
                return existing, False
            if ClientRecord.objects.filter(token=token).exists():
                continue
            raise
    raise IntakeError("Could not allocate a link.", 503)


def create_owner() -> ClientRecord:
    for _ in range(5):
        token = secrets.token_urlsafe(32)
        try:
            with transaction.atomic(using=settings.AGORA_DB_ALIAS):
                return _insert_record(source=ClientRecord.OWNER, token=token)
        except IntegrityError:
            if ClientRecord.objects.filter(token=token).exists():
                continue
            raise
    raise IntakeError("Could not allocate a link.", 503)


def create_julia(*, call_id: str, email: str, name: str = "", organization: str = "", phone: str = "") -> tuple[ClientRecord, bool]:
    call_id = _clean(call_id, 200) or None
    email = _clean(email, EMAIL_MAX)
    if not email:
        raise IntakeError("Enter the contact's email address.", 400)
    _email(email)
    name = _clean(name, NAME_MAX)
    organization = _clean(organization, ORG_MAX)
    phone = _clean(phone, PHONE_MAX)
    if call_id:
        existing = ClientRecord.objects.filter(vapi_call_id=call_id).first()
        if existing is not None:
            return existing, False
    for _ in range(5):
        token = secrets.token_urlsafe(32)
        try:
            with transaction.atomic(using=settings.AGORA_DB_ALIAS):
                record = _insert_record(
                    organization_name=organization, contact_name=name, contact_email=email,
                    contact_phone=phone,
                    source=ClientRecord.JULIA, vapi_call_id=call_id, token=token,
                )
                # Same transaction as the insert: a rollback drops the message, and the
                # loser of a call-id race does not enqueue a second one.
                _enqueue_resume_email(record)
                return record, True
        except IntegrityError:
            if call_id:
                existing = ClientRecord.objects.filter(vapi_call_id=call_id).first()
                if existing is not None:
                    return existing, False
            if ClientRecord.objects.filter(token=token).exists():
                continue
            raise
    raise IntakeError("Could not allocate a link.", 503)


def archive(record: ClientRecord) -> ClientRecord:
    if record.archived_at is None:
        record.archived_at = timezone.now()
        record.save(update_fields=["archived_at"])
    return record


def unarchive(record: ClientRecord) -> ClientRecord:
    if record.archived_at is not None:
        record.archived_at = None
        record.save(update_fields=["archived_at"])
    return record


def delete_archived(record_id):
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        record = ClientRecord.objects.select_for_update().filter(pk=record_id).first()
        if record is None:
            raise IntakeError("Not found.", 404)
        if record.archived_at is None:
            raise IntakeError("Archive this intake before deleting it.", 409)
        record.delete()


def save_field(record_id, data, revision, mutation_id) -> ClientRecord:
    field = data.get("field", "")

    def apply(record):
        if field in CONTACT_LIMITS:
            return _assign_contact_field(record, field, data.get(field, ""))
        if field in {"prompt", "desired_response"}:
            question = _own_question(record, data.get("question"))
            if field == "prompt":
                value = _clean(data.get(f"q_{question.id}_prompt", ""), QUESTION_MAX)
                if question.prompt == value:
                    return False
                question.prompt = value
            else:
                value = _clean(data.get(f"q_{question.id}_desired", ""), DESIRED_MAX, newlines=True)
                if question.desired_response == value:
                    return False
                question.desired_response = value
            question.save(update_fields=["prompt", "desired_response", "updated_at"])
            return True
        raise IntakeError("That field is not on this form.", 400)

    return _mutate(record_id, revision, mutation_id, apply)


def save_form(record_id, data, revision, mutation_id) -> ClientRecord:
    def apply(record):
        return _sync(record, data)

    return _mutate(record_id, revision, mutation_id, apply)


def toggle(record_id, data, revision, mutation_id, *, removal=None) -> ClientRecord:
    field = data.get("field", "")
    if field == "registry":
        override = ("registry", data.get("registry_key", ""), data.get("checked") == "1")
    elif field == "department":
        override = ("department", data.get("department_code", ""), data.get("checked") == "1")
    else:
        raise IntakeError("That field is not on this form.", 400)

    def apply(record):
        kind, key, checked = override
        row = None
        if not checked and removal is not None:
            row = (
                record.integrations.filter(registry_key=key).first() if kind == "registry"
                else record.departments.filter(code=key, builtin=True).first()
            )
            if row:
                removal.update(_selection_snapshot(row, "integration" if kind == "registry" else kind))
        return _sync(record, data, override=override)

    return _mutate(record_id, revision, mutation_id, apply)


def add_item(record_id, data, revision, mutation_id) -> tuple[ClientRecord, str]:
    created: dict[str, str] = {}
    kind = data.get("kind", "")

    def apply(record):
        changed = _sync(record, data)
        if kind == "question":
            row = _own_integration(record, data.get("integration"))
            locked = IntegrationChoice.objects.select_for_update().get(pk=row.pk)
            if locked.questions.count() >= MAX_QUESTIONS:
                raise IntakeError("Ten questions is the limit for this integration.", 400)
            question = Question.objects.create(integration=locked, position=_next_question(locked))
            created["focus"] = str(question.id)
            return True
        if kind == "department":
            name = _collapse(_clean(data.get("department_name", ""), DEPT_NAME_MAX))
            if not name:
                raise IntakeError("Enter a department name.", 400)
            code = _code(name)
            if code in _offered(record) or record.departments.filter(code=code).exists():
                raise IntakeError("That department is already on the form.", 400)
            if record.departments.filter(builtin=False).count() >= MAX_CUSTOM_DEPARTMENTS:
                raise IntakeError("That is too many departments.", 400)
            row = DepartmentChoice.objects.create(
                record=record, code=code, name=name, builtin=False, position=_next_department(record),
            )
            created["focus"] = f"department-row-{row.id}"
            return True
        if kind == "write_in":
            name = _collapse(_clean(data.get("write_in_name", ""), WRITE_IN_MAX))
            if not name:
                raise IntakeError("Enter an integration name.", 400)
            norm = name.casefold()
            taken = {
                _collapse(row.write_in_name).casefold()
                for row in record.integrations.all() if row.write_in_name
            }
            if norm in taken:
                raise IntakeError("That integration is already on the form.", 400)
            if record.integrations.filter(registry_key="").count() >= MAX_WRITE_INS:
                raise IntakeError("That is too many integrations to add by hand.", 400)
            row = IntegrationChoice.objects.create(
                record=record, registry_key="", write_in_name=name, label_snapshot=name,
                position=_next_integration(record),
            )
            created["focus"] = f"integration-row-{row.id}"
            return True
        raise IntakeError("That action is not on this form.", 400)

    record = _mutate(record_id, revision, mutation_id, apply)
    return record, created.get("focus", "")


def _item_fields(row, *fields):
    return {"pk": str(row.pk), **{field: getattr(row, field) for field in fields}}


def _question_fields(question):
    return _item_fields(question, "position", "prompt", "desired_response")


def _selection_snapshot(row, kind):
    if kind == "department":
        fields = _item_fields(row, "code", "name", "builtin", "position")
    else:
        fields = _item_fields(row, "registry_key", "write_in_name", "label_snapshot", "position")
        fields["questions"] = [_question_fields(question) for question in row.questions.all()]
    return {"kind": kind, "fields": fields}


def remove_item(record_id, data, revision, mutation_id, *, removal=None) -> tuple[ClientRecord, str]:
    kind = data.get("kind", "")
    focus = ""

    def apply(record):
        nonlocal focus
        _sync(record, data)
        if kind == "question":
            row = _own_question(record, data.get("id"))
            focus = f"add-question-{row.integration_id}"
            saved = {"kind": kind, "fields": {**_question_fields(row), "integration_id": str(row.integration_id)}}
        elif kind == "department":
            row = _own_department(record, data.get("id"))
            if row.builtin:
                raise IntakeError("That department is not on this form.", 400)
            saved = _selection_snapshot(row, kind)
            focus = "add-department"
        elif kind == "integration":
            row = _own_integration(record, data.get("id"))
            saved = _selection_snapshot(row, kind)
            focus = "write-in"
        else:
            raise IntakeError("That action is not on this form.", 400)
        row.delete()
        if removal is not None:
            removal.update(saved)
        return True

    record = _mutate(record_id, revision, mutation_id, apply)
    return record, focus


def restore_item(record_id, data, revision, mutation_id, removal):
    def apply(record):
        fields = dict(removal["fields"])
        kind = removal["kind"]
        _sync(record, data)
        try:
            with transaction.atomic(using=settings.AGORA_DB_ALIAS):
                if kind == "question":
                    integration = _own_integration(record, fields.pop("integration_id"))
                    integration.questions.create(**fields)
                elif kind == "department":
                    record.departments.create(**fields)
                else:
                    questions = fields.pop("questions")
                    integration = record.integrations.create(**fields)
                    for question in questions:
                        integration.questions.create(**question)
        except IntegrityError as exc:
            raise IntakeError("This removal can no longer be undone.", 409) from exc
        return True

    _mutate(record_id, revision, mutation_id, apply)


def export_document(record: ClientRecord) -> dict:
    """Current-state packet. Repeatable. No version: the tenant versions it on import."""
    now = timezone.now()
    record.last_exported_at = now
    record.save(update_fields=["last_exported_at"])
    catalog = {item["key"] for item in intake_catalog()}
    return {
        "record_id": str(record.id),
        "source": record.source,
        "exported_at": now.isoformat(),
        "organization_name": record.organization_name,
        "contact_name": record.contact_name,
        "contact_email": record.contact_email,
        "contact_phone": record.contact_phone,
        "sections": {
            "analytics": {
                "departments": [
                    {"code": row.code, "name": row.name, "builtin": row.builtin}
                    for row in record.departments.order_by("position", "id")
                ],
                "integrations": [_export_integration(row, catalog) for row in record.integrations.order_by("position", "id")],
            },
        },
    }


def attach_workflow_document(record, incoming):
    if incoming is None:
        raise IntakeError("Choose a document to upload.")
    if incoming.size > DOCUMENT_MAX_FILE_BYTES:
        raise IntakeError("The limit is 10 MB per document.", 413)
    content = incoming.read()
    try:
        name, _extension, _staged = validate_document_upload(incoming.name, content)
    except DocumentUploadError as exc:
        raise IntakeError(exc.message, exc.status) from exc
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        locked = ClientRecord.objects.select_for_update().get(pk=record.pk)
        if locked.archived_at is not None:
            raise IntakeError("This intake is unavailable.", 404)
        used = locked.workflow_documents.aggregate(total=Sum("size_bytes"))["total"] or 0
        if used + len(content) > DOCUMENT_MAX_TOTAL_BYTES:
            raise IntakeError("The intake has reached its document upload limit.", 413)
        locked.workflow_documents.create(name=name, size_bytes=len(content), content=content)
        locked.save(update_fields=["updated_at"])


def delete_workflow_document(record, document_id):
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        locked = ClientRecord.objects.select_for_update().filter(
            pk=record.pk, token=record.token, archived_at__isnull=True,
        ).first()
        if locked is None:
            raise IntakeError("This intake is unavailable.", 404)
        # The uploaded bytes live in this row, so deleting it frees storage atomically.
        deleted, _ = locked.workflow_documents.filter(pk=document_id).delete()
        if deleted:
            locked.save(update_fields=["updated_at"])


def logo_slots(record):
    attached = dict(record.workflow_documents.exclude(logo_mode="").values_list("logo_mode", "pk"))
    return [(mode, attached.get(mode)) for mode in LOGO_MODES]


def logo_document(record, document_id):
    return record.workflow_documents.exclude(logo_mode="").filter(pk=document_id).first()


def update_logo(record, mode, *, incoming=None, remove=False):
    if mode not in LOGO_MODES:
        raise IntakeError("This logo slot is unavailable.", 404)
    if not remove:
        if incoming is None or incoming.size == 0:
            raise IntakeError("Choose a PNG logo.")
        if incoming.size > LOGO_MAX_BYTES:
            raise IntakeError("That file is too large.", 413)
        content = incoming.read(LOGO_MAX_BYTES + 1)
        try:
            analyze_plate(content)
        except LogoImageError as exc:
            raise IntakeError(str(exc)) from exc
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        locked = ClientRecord.objects.select_for_update().filter(
            pk=record.pk, token=record.token, archived_at__isnull=True,
        ).first()
        if locked is None:
            raise IntakeError("This intake is unavailable.", 404)
        if not remove:
            used = locked.workflow_documents.exclude(logo_mode=mode).aggregate(total=Sum("size_bytes"))["total"] or 0
            if used + len(content) > DOCUMENT_MAX_TOTAL_BYTES:
                raise IntakeError("The intake has reached its document upload limit.", 413)

        deleted, _ = locked.workflow_documents.filter(logo_mode=mode).delete()
        if not remove:
            locked.workflow_documents.create(
                logo_mode=mode, name=f"{mode.title()}-mode logo.png", size_bytes=len(content), content=content,
            )
        if deleted or not remove:
            locked.save(update_fields=["updated_at"])


WIZARD_STEPS = ("contact", "departments", "integrations", "questions", "workflows", "consultation")
WIZARD_STEP_LABELS = {
    "contact": "Contact",
    "departments": "Departments",
    "integrations": "Integrations",
    "questions": "Questions",
    "workflows": "Workflows",
    "consultation": "Consultation",
}


_CONTACT_FIELDS = (
    ("contact_name", "name"),
    ("organization_name", "organization"),
    ("contact_email", "email"),
    ("contact_phone", "phone"),
)


def consultation_missing(record):
    contact = [label for field, label in _CONTACT_FIELDS if not getattr(record, field).strip()]
    missing = []
    if contact:
        missing.append(("contact", "Enter your " + ", ".join(contact) + " in Contact."))
    if not list(record.departments.all()):
        missing.append(("departments", "Select at least one department in Departments."))
    if not list(record.integrations.all()):
        missing.append(("integrations", "Select at least one system in Integrations."))
    return missing


def _step_done(record):
    """Saved-data completion. Position in the wizard does not count."""
    return {
        "contact": all(getattr(record, field).strip() for field, _label in _CONTACT_FIELDS),
        "departments": record.departments.exists(),
        "integrations": record.integrations.exists(),
        "questions": _question_prompt_saved(record),
        "workflows": record.workflow_documents.filter(logo_mode="").exists(),
        "consultation": record.consultation_start_at is not None,
    }


def _question_prompt_saved(record) -> bool:
    """Add Question inserts a blank row. Completion needs a nonblank prompt."""
    prompts = Question.objects.filter(integration__record_id=record.pk).values_list("prompt", flat=True)
    return any(prompt.strip() for prompt in prompts)


def _progress(record, *, current):
    done = _step_done(record)
    steps = []
    completed = 0
    first_open = None
    for index, key in enumerate(WIZARD_STEPS, start=1):
        filled = done[key]
        if filled:
            completed += 1
        elif first_open is None:
            first_open = index
        steps.append({
            "key": key,
            "label": WIZARD_STEP_LABELS[key],
            "state": "filled" if filled else "upcoming",
            "current": key == current,
        })
    # The caption is the page the viewer is on, or the first step that still has no saved data.
    number = WIZARD_STEPS.index(current) + 1 if current in WIZARD_STEPS else (first_open or len(WIZARD_STEPS))
    return {"number": number, "completed": completed, "total": len(WIZARD_STEPS), "steps": steps}


def wizard_progress(step, record):
    return _progress(record, current=step)


def saved_progress(record):
    return _progress(record, current="")


def screen(record: ClientRecord, posted=None) -> dict:
    """Template context. `posted` overlays the inputs after a rejected save."""
    record = ClientRecord.objects.prefetch_related("departments", "integrations__questions").get(pk=record.pk)
    catalog = intake_catalog()
    catalog_keys = {item["key"] for item in catalog}
    departments = list(record.departments.all())
    integrations = sorted(record.integrations.all(), key=lambda row: (row.position, str(row.id)))
    organization_name, contact_name, contact_email, contact_phone = (
        record.organization_name, record.contact_name, record.contact_email, record.contact_phone,
    )
    write_in_name = department_name = ""
    checked_keys = {row.registry_key for row in integrations if row.registry_key}
    checked_codes = {row.code for row in departments if row.builtin}
    prompts: dict[str, str] = {}
    desired: dict[str, str] = {}
    if posted is not None:
        if "organization_name" in posted:
            organization_name = posted.get("organization_name", "")
        if "contact_name" in posted:
            contact_name = posted.get("contact_name", "")
        if "contact_email" in posted:
            contact_email = posted.get("contact_email", "")
        if "contact_phone" in posted:
            contact_phone = posted.get("contact_phone", "")
        if "write_in_name" in posted:
            write_in_name = posted.get("write_in_name", "")
        if "department_name" in posted:
            department_name = posted.get("department_name", "")
        if SNAPSHOT in posted or posted.get("wizard_step") == "integrations" or "registry" in posted:
            checked_keys = set(posted.getlist("registry"))
        if SNAPSHOT in posted or posted.get("wizard_step") == "departments" or "department" in posted:
            checked_codes = set(posted.getlist("department"))
        if posted.get("field") == "registry":
            key = posted.get("registry_key", "")
            if posted.get("checked") == "1":
                checked_keys.add(key)
            else:
                checked_keys.discard(key)
        if posted.get("field") == "department":
            code = posted.get("department_code", "")
            if posted.get("checked") == "1":
                checked_codes.add(code)
            else:
                checked_codes.discard(code)
        for key in posted.keys():
            match = _QKEY.match(key)
            if not match:
                continue
            bucket = prompts if match.group(2) == "prompt" else desired
            bucket[match.group(1)] = posted.get(key, "")
    builtin_by_code = {row.code: row for row in departments if row.builtin}
    return {
        "token": record.token,
        "revision": record.revision,
        "organization_name": organization_name,
        "contact_name": contact_name,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "company_website_url": (posted or {}).get("company_website_url", record.company_website_url),
        "resume_url": resume_url(record.token),
        "resume_path": resume_path(record.token),
        "contact_url": contact_url(),
        "write_in_name": write_in_name,
        "department_name": department_name,
        "documents": record.workflow_documents.filter(logo_mode="").defer("content").order_by("pk"),
        "document_accept": document_accept_attribute(),
        "catalog": [
            {"key": item["key"], "display_name": item["display_name"], "checked": item["key"] in checked_keys}
            for item in catalog
        ],
        "builtins": [
            {"code": code, "name": name, "checked": code in checked_codes}
            for code, name in _snapshot_pairs(record)
        ],
        "custom_departments": [
            {"id": str(row.id), "name": row.name}
            for row in sorted((row for row in departments if not row.builtin), key=lambda row: (row.position, str(row.id)))
        ],
        "integrations": [
            _screen_integration(row, catalog_keys, prompts, desired)
            for row in integrations
        ],
        "builtin_ids": {code: str(builtin_by_code[code].id) for code in builtin_by_code},
    }


def _screen_integration(row, catalog_keys, prompts, desired) -> dict:
    questions = []
    for question in sorted(row.questions.all(), key=lambda item: (item.position, str(item.id))):
        qid = str(question.id)
        questions.append({
            "id": qid,
            "prompt": prompts.get(qid, question.prompt),
            "desired_response": desired.get(qid, question.desired_response),
        })
    return {
        "id": str(row.id),
        "label": row.label_snapshot,
        "registry_key": row.registry_key,
        "write_in": bool(row.write_in_name) and not row.registry_key,
        "unresolved": bool(row.registry_key) and row.registry_key not in catalog_keys,
        "questions": questions,
    }


def _export_integration(row, catalog) -> dict:
    write_in = row.write_in_name
    return {
        "registry_key": row.registry_key or None,
        "write_in_name": write_in or None,
        "label": row.label_snapshot,
        "unresolved": bool(row.registry_key) and row.registry_key not in catalog,
        "auto_provision": False,
        "device_consulting": _device(write_in) if write_in else False,
        "questions": [
            {
                "prompt": question.prompt,
                "desired_response": question.desired_response,
                "provenance": dict(PROVENANCE),
            }
            for question in row.questions.order_by("position", "id")
        ],
    }


def _enqueue_resume_email(record: ClientRecord) -> None:
    context = {
        "name": record.contact_name,
        "resume_url": resume_url(record.token),
        "contact_url": "https://junglestem.com/contact/",
        "logo_url": urljoin(settings.AGORA_ISSUER, static("core/img/junglestem-logo.png")),
    }
    enqueue(
        record.contact_email,
        "Welcome to your jungleSTEM client intake",
        render_to_string("intake/email/resume.txt", context).strip(),
        kind="intake",
        qr_url=context["resume_url"],
        html_body=render_to_string("intake/email/resume.html", context),
    )


def _mutate(record_id, revision, mutation_id, apply) -> ClientRecord:
    mutation_id = (mutation_id or "").strip()
    if mutation_id and not _MUTATION_RE.fullmatch(mutation_id):
        raise IntakeError("That request is not valid.", 400)
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        try:
            record = ClientRecord.objects.select_for_update().get(pk=record_id)
        except (ClientRecord.DoesNotExist, ValidationError, ValueError):
            raise IntakeError("unavailable", 404)
        if record.archived_at is not None:
            raise IntakeError("unavailable", 404)
        if mutation_id and MutationReceipt.objects.filter(record=record, key=mutation_id).exists():
            return record
        try:
            posted = int(revision)
        except (TypeError, ValueError):
            raise IntakeError("This form changed somewhere else. Your edits are still here.", 409)
        if posted != record.revision:
            raise IntakeError("This form changed somewhere else. Your edits are still here.", 409)
        changed = bool(apply(record))
        if changed:
            record.revision += 1
            record.save(update_fields=[*CONTACT_LIMITS, "revision", "updated_at"])
        if mutation_id:
            MutationReceipt.objects.create(record=record, key=mutation_id)
        return record


def _sync(record, data, *, override=None) -> bool:
    contact_changed = _sync_contact(record, data)
    questions_changed = _sync_questions(record, data)
    registry_changed = False
    department_changed = False
    full = SNAPSHOT in data and "wizard_step" not in data
    registry_snapshot = full or data.get("wizard_step") == "integrations"
    department_snapshot = full or data.get("wizard_step") == "departments"
    if registry_snapshot or (override and override[0] == "registry"):
        keys = set(data.getlist("registry")) if registry_snapshot else None
        registry_changed = _sync_registry(record, keys, override if override and override[0] == "registry" else None)
    if department_snapshot or (override and override[0] == "department"):
        codes = set(data.getlist("department")) if department_snapshot else None
        department_changed = _sync_departments(record, codes, override if override and override[0] == "department" else None)
    return contact_changed or questions_changed or registry_changed or department_changed


def _sync_contact(record, data) -> bool:
    changed = False
    for field in CONTACT_LIMITS:
        if field in data:
            changed = _assign_contact_field(record, field, data[field]) or changed
    return changed


def _assign_contact_field(record, field, raw) -> bool:
    value = _clean(raw, CONTACT_LIMITS[field])
    if field == "contact_email" and value:
        _email(value)
    if field == "company_website_url" and value:
        try:
            _website_validator(value)
        except ValidationError as exc:
            raise IntakeError("Enter a valid company website URL.", 400) from exc
    if getattr(record, field) == value:
        return False
    setattr(record, field, value)
    return True


def _sync_questions(record, data) -> bool:
    questions = list(Question.objects.filter(integration__record=record))
    known = {str(question.id) for question in questions}
    for key in data.keys():
        match = _QKEY.match(key)
        if match and match.group(1) not in known:
            raise IntakeError("That question is not on this form.", 400)
    changed = False
    for question in questions:
        prompt_key = f"q_{question.id}_prompt"
        desired_key = f"q_{question.id}_desired"
        prompt = _clean(data.get(prompt_key, question.prompt), QUESTION_MAX) if prompt_key in data else question.prompt
        desired_value = (
            _clean(data.get(desired_key, question.desired_response), DESIRED_MAX, newlines=True)
            if desired_key in data else question.desired_response
        )
        if question.prompt != prompt or question.desired_response != desired_value:
            question.prompt = prompt
            question.desired_response = desired_value
            question.save(update_fields=["prompt", "desired_response", "updated_at"])
            changed = True
    return changed


def _sync_registry(record, keys, override) -> bool:
    catalog = {item["key"]: item["display_name"] for item in intake_catalog()}
    if keys is None:
        if override is None:
            return False
        return _set_registry(record, override[1], override[2], catalog)
    if override is not None:
        if override[2]:
            keys.add(override[1])
        else:
            keys.discard(override[1])
    for key in keys:
        if key not in catalog:
            raise IntakeError("Choose an integration from the list.", 400)
    existing = {row.registry_key: row for row in record.integrations.all() if row.registry_key}
    changed = False
    for key, row in existing.items():
        if key in catalog and key not in keys:
            row.delete()
            changed = True
    for key in keys:
        if key not in existing:
            IntegrationChoice.objects.create(
                record=record, registry_key=key, write_in_name="", label_snapshot=catalog[key],
                position=_next_integration(record),
            )
            changed = True
    return changed


def _set_registry(record, key, checked, catalog) -> bool:
    if key not in catalog:
        raise IntakeError("Choose an integration from the list.", 400)
    existing = record.integrations.filter(registry_key=key).first()
    if checked and existing is None:
        IntegrationChoice.objects.create(
            record=record, registry_key=key, write_in_name="", label_snapshot=catalog[key],
            position=_next_integration(record),
        )
        return True
    if not checked and existing is not None:
        existing.delete()
        return True
    return False


def _snapshot_pairs(record) -> list[tuple[str, str]]:
    """Offered departments in stored order. Skips a malformed entry. Does not read the registry."""
    pairs = []
    seen = set()
    for item in record.department_snapshot or []:
        if not isinstance(item, dict):
            continue
        code, name = item.get("code"), item.get("name")
        if not isinstance(code, str) or not isinstance(name, str) or not code or code in seen:
            continue
        pairs.append((code, name))
        seen.add(code)
    return pairs


def _offered(record) -> dict[str, str]:
    return dict(_snapshot_pairs(record))


def _sync_departments(record, codes, override) -> bool:
    offered = _offered(record)
    if codes is None:
        if override is None:
            return False
        return _set_department(record, override[1], override[2], offered)
    if override is not None:
        if override[2]:
            codes.add(override[1])
        else:
            codes.discard(override[1])
    for code in codes:
        if code not in offered:
            raise IntakeError("Choose a department from the list.", 400)
    existing = {row.code: row for row in record.departments.all() if row.builtin}
    changed = False
    for code, row in existing.items():
        if code not in codes:
            row.delete()
            changed = True
    for code in codes:
        if code not in existing:
            DepartmentChoice.objects.create(
                record=record, code=code, name=offered[code], builtin=True, position=_next_department(record),
            )
            changed = True
    return changed


def _set_department(record, code, checked, offered) -> bool:
    if code not in offered:
        raise IntakeError("Choose a department from the list.", 400)
    existing = record.departments.filter(code=code).first()
    if checked and existing is None:
        DepartmentChoice.objects.create(
            record=record, code=code, name=offered[code], builtin=True, position=_next_department(record),
        )
        return True
    if not checked and existing is not None and existing.builtin:
        existing.delete()
        return True
    return False


def _own_question(record, raw) -> Question:
    try:
        question = Question.objects.select_related("integration").get(pk=raw)
    except (Question.DoesNotExist, ValidationError, ValueError, TypeError):
        raise IntakeError("That question is not on this form.", 400)
    if question.integration.record_id != record.id:
        raise IntakeError("That question is not on this form.", 400)
    return question


def _own_integration(record, raw) -> IntegrationChoice:
    try:
        return IntegrationChoice.objects.get(pk=raw, record=record)
    except (IntegrationChoice.DoesNotExist, ValidationError, ValueError, TypeError):
        raise IntakeError("That integration is not on this form.", 400)


def _own_department(record, raw) -> DepartmentChoice:
    try:
        return DepartmentChoice.objects.get(pk=raw, record=record)
    except (DepartmentChoice.DoesNotExist, ValidationError, ValueError, TypeError):
        raise IntakeError("That department is not on this form.", 400)


def _next_integration(record) -> int:
    current = record.integrations.order_by("-position").values_list("position", flat=True).first()
    return 0 if current is None else current + 1


def _next_department(record) -> int:
    current = record.departments.order_by("-position").values_list("position", flat=True).first()
    return 0 if current is None else current + 1


def _next_question(integration) -> int:
    current = integration.questions.order_by("-position").values_list("position", flat=True).first()
    return 0 if current is None else current + 1


def _clean(value, limit: int, *, newlines: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise IntakeError("Enter text.", 400)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    chars = []
    for ch in value:
        if ch == "\n":
            chars.append("\n" if newlines else " ")
        elif ch.isprintable():
            chars.append(ch)
    text = "".join(chars).strip()
    if len(text) > limit:
        raise IntakeError("That is too long.", 400)
    return text


def _collapse(value: str) -> str:
    return " ".join(value.split())


def _code(name: str) -> str:
    raw = "".join(ch.lower() if ch.isalnum() else "_" for ch in name)
    code = "_".join(part for part in raw.split("_") if part)[:32]
    if not _CODE_RE.fullmatch(code or ""):
        raise IntakeError("Enter a department name that uses letters or numbers.", 400)
    return code


def _email(value: str) -> None:
    try:
        validate_email(value)
    except ValidationError:
        raise IntakeError("Enter a valid email address.", 400)


def _device(name: str) -> bool:
    folded = name.casefold()
    return any(word in folded for word in _DEVICE)


def _calendly_join_url(location):
    if not isinstance(location, dict):
        return ""
    for url in (location.get("join_url"), location.get("location")):
        if not isinstance(url, str):
            continue
        try:
            _website_validator(url)
        except ValidationError:
            continue
        return url
    return ""


def _calendly_book(records, event_uri, invitee_uri, payload):
    scheduled = payload.get("scheduled_event")
    start = scheduled.get("start_time") if isinstance(scheduled, dict) else None
    starts_at = parse_datetime(start) if isinstance(start, str) else None
    if starts_at is None or timezone.is_naive(starts_at):
        raise ValueError("Calendly booking requires an offset-aware start time.")

    starts_at = starts_at.astimezone(dt_timezone.utc)
    return records.update(
        consultation_start_at=starts_at,
        calendly_event_uri=event_uri,
        calendly_invitee_uri=invitee_uri,
        consultation_join_url=_calendly_join_url(scheduled.get("location")),
    )


def _calendly_cancel(records, event_uri, invitee_uri, payload):
    return records.filter(calendly_event_uri=event_uri, calendly_invitee_uri=invitee_uri).update(
        consultation_start_at=None, calendly_event_uri="", calendly_invitee_uri="", consultation_join_url="",
    )


_CALENDLY_HANDLERS = {
    "invitee.created": _calendly_book,
    "invitee.canceled": _calendly_cancel,
}


def handle_calendly_event(envelope):
    if not isinstance(envelope, dict) or not isinstance(envelope.get("event"), str):
        raise ValueError("Calendly event type is required.")
    event_type = envelope["event"]
    handler = _CALENDLY_HANDLERS.get(event_type)
    if handler is None:
        return

    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Calendly payload is required.")
    email, event_uri, invitee_uri = (payload.get(key) for key in ("email", "event", "uri"))
    for value in (email, event_uri, invitee_uri):
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError("Calendly invitee email and booking identifiers are required.")
        value.encode("utf-8")

    records = ClientRecord.objects.filter(contact_email__iexact=email, archived_at__isnull=True)
    if not handler(records, event_uri, invitee_uri, payload):
        logging.getLogger(__name__).info("Calendly %s matched no open intake booking", event_type)
