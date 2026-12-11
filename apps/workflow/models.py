"""Process definitions and instances (engines execution spec §3; issue #86).

Both tables hold plain Postgres rows; there is no engine process and no authoritative in-memory state.

STORAGE RULE (E0 finding 1, issue #15). The serialized SpiffWorkflow state is delta-based and depends on key order, which `jsonb`
does not preserve: a round trip through `jsonb` silently dropped task data on 50 of 50 spike instances. So `ProcessInstance.state` and
`ProcessDefinition.bpmn_xml` are `TextField`s, and no engine-owned document is ever a `JSONField`. (`pins`, `form_specs` and
`formulation_pin` are our own plain maps and are `JSONField`s on purpose.) This corrects spec §3, which said JSONB.

Immutability is enforced in the database (migration 0002), not only here: a published definition's content and an instance's
identity columns (definition, business key, site, `formulation_pin`) cannot be updated by any code path.
"""
import hashlib
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


def content_hash(text: str) -> str:
    """sha256 over the UTF-8 bytes of `text`: the bytes that are stored, so the hash is re-verifiable from the row."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ProcessDefinition(models.Model):
    """One version of one BPMN process. Immutable once published: only `status` may move on, published -> superseded.

    `process_id` is the BPMN `<process id>` the runner instantiates from `bpmn_xml` (a file may hold several, for call activities).
    `form_specs` ships inside the version as data: {user task id: [field specs]}, rendered server-side (E3/E6)."""

    DRAFT, PUBLISHED, SUPERSEDED = "draft", "published", "superseded"
    STATUSES = [(DRAFT, "Draft"), (PUBLISHED, "Published"), (SUPERSEDED, "Superseded")]

    key = models.CharField(max_length=100)
    version = models.PositiveIntegerField()
    process_id = models.CharField(max_length=200)
    bpmn_xml = models.TextField()  # text, never jsonb/JSONField, so content_hash matches the stored bytes
    content_hash = models.CharField(max_length=64, editable=False)
    form_specs = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default=DRAFT)
    publisher = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["key", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["key", "version"], name="workflow_definition_key_version_unique"),
            models.CheckConstraint(condition=Q(version__gte=1), name="workflow_definition_version_gte_one"),
            models.CheckConstraint(
                condition=Q(status="draft") | (Q(published_at__isnull=False) & ~Q(process_id="") & ~Q(bpmn_xml="")),
                name="workflow_definition_published_complete",
            ),
        ]

    def __str__(self):
        return f"{self.key} v{self.version} ({self.status})"

    def save(self, *args, **kwargs):
        self.content_hash = content_hash(self.bpmn_xml)
        if self.status == self.PUBLISHED and self.published_at is None:
            self.published_at = timezone.now()
        super().save(*args, **kwargs)


class ProcessInstance(models.Model):
    """One running (or finished) process, pinned to a definition version at start.

    `state` is the serialized engine state (SpiffWorkflow 1.5 serializer, JSON text). It embeds the pinned process spec, so an
    in-flight instance is independent of later definition edits. `version` is the optimistic revision: every committed advance bumps
    it by one. `pins` maps a decision key to the version this instance evaluates; `formulation_pin` is written once at start and
    never updated (spec §3)."""

    RUNNING, WAITING, NEEDS_ATTENTION, COMPLETED, CANCELLED = "running", "waiting", "needs_attention", "completed", "cancelled"
    STATUSES = [
        (RUNNING, "Running"),  # automatic work is still owed (a step-budget checkpoint): next_wake_at is due now
        (WAITING, "Waiting"),  # at rest: a user task, a timer or a message
        (NEEDS_ATTENTION, "Needs attention"),  # parked after exhausting retries (E4)
        (COMPLETED, "Completed"),
        (CANCELLED, "Cancelled"),
    ]
    ACTIVE = (RUNNING, WAITING, NEEDS_ATTENTION)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    definition = models.ForeignKey(ProcessDefinition, on_delete=models.PROTECT, related_name="instances")
    business_key = models.CharField(max_length=200)  # the correlation key: an order id, a run id
    org_node = models.ForeignKey("tenancy.OrgNode", on_delete=models.PROTECT, related_name="+")  # the site
    state = models.TextField()  # the serialized engine state. NEVER a JSONField (module docstring).
    pins = models.JSONField(default=dict, blank=True)  # decision key -> pinned version
    formulation_pin = models.JSONField(null=True, blank=True)  # written once by start; null when the definition has no formulation
    version = models.PositiveIntegerField(default=0)  # the optimistic revision
    next_wake_at = models.DateTimeField(null=True, blank=True)  # earliest due timer, or now when budgeted work is owed
    status = models.CharField(max_length=16, choices=STATUSES, default=RUNNING)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One active process per business key: it is the key deliver_message correlates on.
            models.UniqueConstraint(
                fields=["business_key"], condition=Q(status__in=["running", "waiting", "needs_attention"]),
                name="workflow_instance_active_business_key_unique",
            ),
        ]
        indexes = [models.Index(fields=["next_wake_at"], condition=Q(next_wake_at__isnull=False), name="workflow_instance_wake")]

    def __str__(self):
        return f"{self.definition.key}:{self.business_key} ({self.status})"


class AdvanceReceipt(models.Model):
    """The recorded outcome of an idempotent advance, written in the advance's own transaction. A repeat of the same key returns
    `outcome` instead of acting again. `scope` is the operation ("complete": the caller's idempotency key; "message": the adapter's
    `event_id`). `request_hash` fingerprints the arguments so one key reused for a different request is refused, not replayed."""

    scope = models.CharField(max_length=16)
    key = models.CharField(max_length=200)
    instance = models.ForeignKey(ProcessInstance, on_delete=models.PROTECT, related_name="receipts")
    request_hash = models.CharField(max_length=64)
    outcome = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "key"], name="workflow_receipt_scope_key_unique")]
