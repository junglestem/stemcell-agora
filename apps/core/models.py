from django.db import models


class LogoTheme(models.Model):
    """One generated accent family for a tenant, from that tenant's logo. Stock themes are not stored here."""

    tenant = models.OneToOneField("tenancy.Tenant", on_delete=models.PROTECT, related_name="logo_theme")
    primary = models.CharField(max_length=7)
    light = models.JSONField()
    dark = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"logo theme of {self.tenant_id}"


class TenantLogo(models.Model):
    """The one PNG saved for a tenant with its generated theme. The sidebar reads these bytes."""

    tenant = models.OneToOneField("tenancy.Tenant", on_delete=models.PROTECT, related_name="uploaded_logo")
    content = models.BinaryField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"logo of {self.tenant_id}"


class LoginAttempt(models.Model):
    """One failed sign-in. The key is a hash (an email or a client address is never stored in the clear here)."""

    scope = models.CharField(max_length=20)  # "login" | "breakglass" | "backchannel"
    key_hash = models.CharField(max_length=64)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["scope", "key_hash", "at"], name="core_attempt_lookup")]
