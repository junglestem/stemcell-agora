"""The client app's identity cache. There is deliberately no User model and no django.contrib.auth in this stack:
the only identity tables are these, and the web process's database role has SELECT on them and nothing else.
Only the sync worker (a different process with a different database role) can write them."""
from django.db import models


class CachedUser(models.Model):
    sub = models.UUIDField(primary_key=True)
    email = models.EmailField(db_index=True)
    name = models.CharField(max_length=200)
    is_active = models.BooleanField()
    # Exactly the claims document the issuer would put in a token for this audience (same builder, issuer side).
    claims = models.JSONField()
    # Django password hash string (algorithm$iterations$salt$hash). NULL = not entitled to cached login.
    password_hash = models.CharField(max_length=255, null=True)
    seq = models.BigIntegerField()  # the issuer feed position this row reflects


class SyncState(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    cursor = models.BigIntegerField(default=0)
    last_ok_at = models.DateTimeField(null=True)
    last_error = models.TextField(blank=True, default="")
