import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone


class ClientRecord(models.Model):
    """One living client intake. Analytics is the section this build fills. Later sections
    (workflows, digital twins) attach to this same record. There is no complete/locked state
    and no packet version: the form stays open, and a packet is a current-state export."""

    SELF_SERVE, OWNER, JULIA = "self_serve", "owner", "julia"
    SOURCES = (
        (SELF_SERVE, "Self-serve"),
        (OWNER, "Owner"),
        (JULIA, "Julia"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_name = models.CharField(max_length=200, blank=True)
    contact_name = models.CharField(max_length=200, blank=True)
    contact_email = models.CharField(max_length=254, blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    company_website_url = models.URLField(max_length=2048, blank=True)
    source = models.CharField(max_length=16, choices=SOURCES)
    start_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    vapi_call_id = models.CharField(max_length=200, unique=True, null=True, blank=True)
    token = models.CharField(max_length=43, unique=True)
    # Offered departments at creation: [{"code", "name"}, ...] in canonical order.
    # Rendering and selection validation read this, never the live registry.
    department_snapshot = models.JSONField(default=list)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    consultation_start_at = models.DateTimeField(null=True, blank=True)
    calendly_event_uri = models.TextField(blank=True, default="")
    calendly_invitee_uri = models.TextField(blank=True, default="")
    consultation_join_url = models.URLField(max_length=2048, blank=True, default="")
    last_exported_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(source__in=["self_serve", "owner", "julia"]),
                name="intake_clientrecord_source",
            ),
        ]


class DepartmentChoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(ClientRecord, on_delete=models.CASCADE, related_name="departments")
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=80)
    builtin = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["record", "code"], name="intake_department_code_unique"),
        ]


class IntegrationChoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(ClientRecord, on_delete=models.CASCADE, related_name="integrations")
    registry_key = models.CharField(max_length=64, blank=True)
    write_in_name = models.CharField(max_length=80, blank=True)
    label_snapshot = models.CharField(max_length=200)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["record", "registry_key"],
                condition=~Q(registry_key=""),
                name="intake_registry_key_unique",
            ),
            models.CheckConstraint(
                condition=~Q(registry_key="") | ~Q(write_in_name=""),
                name="intake_integration_named",
            ),
        ]


class Question(models.Model):
    """A client-authored question. Desired Response is stored neutral: placement into a
    user or system prompt is a later decision and is not recorded here."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    integration = models.ForeignKey(IntegrationChoice, on_delete=models.CASCADE, related_name="questions")
    position = models.PositiveIntegerField(default=0)
    prompt = models.CharField(max_length=500, blank=True)
    desired_response = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)


class MutationReceipt(models.Model):
    """One client mutation id per record, so a retry after a lost response does not add twice."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(ClientRecord, on_delete=models.CASCADE, related_name="receipts")
    key = models.CharField(max_length=80)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["record", "key"], name="intake_mutation_receipt_unique"),
        ]


class RateHit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.CharField(max_length=32)
    key_hash = models.CharField(max_length=64)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["scope", "key_hash", "at"], name="intake_ratehit_window")]


class WorkflowDocument(models.Model):
    record = models.ForeignKey(ClientRecord, on_delete=models.CASCADE, related_name="workflow_documents")
    name = models.CharField(max_length=200)
    size_bytes = models.PositiveBigIntegerField()
    content = models.BinaryField()
    logo_mode = models.CharField(max_length=5, choices=[("light", "Light"), ("dark", "Dark")], blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["record", "logo_mode"], condition=~models.Q(logo_mode=""),
                name="intake_one_logo_per_mode",
            ),
        ]
