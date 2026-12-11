"""Decision definitions: the rules engine's versioned, immutable data (engines execution spec §4; E1, issue #85).

A `DecisionDefinition` is one version of one GoRules ZEN decision graph (JDM). The graph is stored as TEXT, exactly the bytes that were
imported: `content_hash` is the SHA-256 of those bytes, so the hash is checkable against what is stored and what evaluates. It is never
a `jsonb` column, which would re-serialize the document and break the hash (E0 finding 1).

  draft       editable; its bytes may change until it is published. Never cached, and never evaluated unless the caller says so
              (fixture tests).
  published   frozen. The database refuses any change to its key, version, bytes, hash, publisher or publication time, and refuses
              its deletion. A published version is what instances pin (spec §3, §4).
  superseded  a published version that a later version replaced. Still frozen, still evaluates: replay of historical decisions
              needs it. The only change a published row accepts is this one transition.

The engine SDK enforces none of this (E0 finding 6: an in-place UPDATE was served immediately), so the rule lives in the database
(migration 0002), where no code path can step around it, on the pattern of the append-only audit tables.
"""
from django.db import models
from django.db.models import Q
from django.utils import timezone

KEY_PATTERN = r"^[a-z][a-z0-9_.-]{0,99}$"  # e.g. "qc.ph"; never contains "@", which separates the version in the engine's key


class DecisionDefinition(models.Model):
    DRAFT, PUBLISHED, SUPERSEDED = "draft", "published", "superseded"
    STATUSES = [(DRAFT, "Draft"), (PUBLISHED, "Published"), (SUPERSEDED, "Superseded")]

    key = models.CharField(max_length=100)
    version = models.PositiveIntegerField()
    jdm = models.TextField()  # the JDM document as imported: text, never jsonb (the hash is over these bytes)
    content_hash = models.CharField(max_length=64)  # SHA-256 hex of jdm encoded as UTF-8
    status = models.CharField(max_length=12, choices=STATUSES, default=DRAFT)
    publisher = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)  # UTC
    updated_at = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["key", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["key", "version"], name="rules_decision_key_version_unique"),
            models.CheckConstraint(condition=Q(key__regex=KEY_PATTERN), name="rules_decision_key_shape"),
            models.CheckConstraint(condition=Q(version__gte=1), name="rules_decision_version_gte_one"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "superseded"]), name="rules_decision_status_known"),
            models.CheckConstraint(
                condition=Q(status="draft") | (Q(publisher__isnull=False) & Q(published_at__isnull=False)),
                name="rules_decision_published_is_attributed",
            ),
        ]

    def __str__(self):
        return f"{self.key}@{self.version} ({self.status})"

    @property
    def ref(self) -> str:
        """The key the engine's loader callback is asked for: the version rides in the key (`qc.ph@2`)."""
        return f"{self.key}@{self.version}"
