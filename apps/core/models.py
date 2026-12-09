from django.db import models


class LoginAttempt(models.Model):
    """One failed sign-in. The key is a hash (an email or a client address is never stored in the clear here)."""

    scope = models.CharField(max_length=20)  # "login" | "breakglass" | "backchannel"
    key_hash = models.CharField(max_length=64)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["scope", "key_hash", "at"], name="core_attempt_lookup")]
