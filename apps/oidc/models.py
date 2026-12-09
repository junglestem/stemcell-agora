import uuid

from django.db import models
from django.db.models.functions import Now
from django.utils import timezone


class ClientProfile(models.Model):
    """What Agora knows about a registered OAuth client beyond DOT's Application: which module's roles it is issued (its audience),
    what kind it is, and which scopes it may ever ask for. DOT's own management UI is not mounted (it would be a second write path),
    so clients are declared in a file (apps/oidc/clients.py) and repaired through the break-glass console."""

    WEB, SYNC, LOGIN = "web", "sync", "login"
    KINDS = [
        (WEB, "Web app (authorization code + PKCE)"),
        (SYNC, "Identity-feed consumer (client credentials)"),
        (LOGIN, "App login screen (back-channel credential validation: password grant)"),
    ]

    application = models.OneToOneField("oauth2_provider.Application", on_delete=models.PROTECT, related_name="profile")
    kind = models.CharField(max_length=10, choices=KINDS)
    audience = models.CharField(max_length=40)  # a catalog module key: the roles this client is issued
    scopes = models.CharField(max_length=200)  # space-separated: the most this client may request


class FeedChange(models.Model):
    """The identity change feed's log. Written ONLY by database triggers (see migration 0002), so a write that bypasses the services
    layer still lands here. Positions are handed out under an advisory lock held to commit, so position order is commit order and a
    client cursor can never skip a slow committer. Append-only; never pruned in K1 (a full resync reads the entities, not the log)."""

    seq = models.BigAutoField(primary_key=True)
    kind = models.CharField(max_length=10)  # user | node | tenant
    entity_id = models.UUIDField()
    at = models.DateTimeField(db_default=Now())

    class Meta:
        indexes = [models.Index(fields=["kind", "entity_id"], name="oidc_feed_entity")]


class FeedState(models.Model):
    """One row. `epoch` identifies this database's feed: a client that sees it change (or sees `head` below its cursor, as after a
    restore from backup) must discard its cursor and resync from zero."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    epoch = models.UUIDField(default=uuid.uuid4)


class PushEndpoint(models.Model):
    """A sync client's registered push endpoint and Agora's delivery state for it. Declared with the client (`push_url` in the clients file,
    apps/oidc/clients.py), never created any other way: a subscription is where password hashes may be sent, so the owner's file is its
    only source. At most one per sync client; one delivery in flight, in order (contract: docs/sync-push.md).

    `acked_seq` is the feed position the consumer last REPORTED holding (its own cursor, echoed in its reply). It is the consumer's word, not
    Agora's belief: the next push always starts there, so a missed push, a duplicate and a consumer that lost its cache all repair themselves.
    NULL means no reply yet: the first push is a heartbeat at the current head."""

    profile = models.OneToOneField(ClientProfile, on_delete=models.PROTECT, related_name="push")
    url = models.URLField(max_length=300)
    enabled = models.BooleanField(default=True)  # off when the declaration drops `push_url`; rows are never deleted
    acked_seq = models.BigIntegerField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)  # last reply that took the page (or was in step on a heartbeat)
    failures = models.PositiveIntegerField(default=0)  # consecutive, drives the backoff
    last_error = models.CharField(max_length=300, blank=True)
