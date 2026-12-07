"""The custom user model (AUTH_USER_MODEL from the very first migration) and tenant membership.

Users are deactivated, never deleted (ruling 6): `delete()` raises, every foreign key to a user is PROTECT, and a database
trigger refuses a DELETE. The `id` is the opaque, permanent OIDC `sub`. There is no is_staff / is_superuser / is_platform_admin
here on purpose: authority is grants (apps.access), and platform authority is grants inside the platform tenant.
"""
import uuid

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower


class UserManager(BaseUserManager):
    use_in_migrations = False

    def create_user(self, email, name, password=None):
        """Policy-free primitive: use accounts.services.create_user. Email is stored lowercased."""
        user = self.model(email=email.strip().lower(), name=name.strip())
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)  # the login; globally unique; lowercased
    name = models.CharField(max_length=200)  # display name; may be pseudonymized (ruling 6) without touching `id`
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]
    objects = UserManager()

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(email=Lower("email")), name="accounts_email_lowercase")]

    def __str__(self):
        return self.email

    def get_full_name(self):
        return self.name

    def get_short_name(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Users are deactivated, never deleted.", {self})


class Membership(models.Model):
    """A user's place in a tenant. Grants only count while the membership is active, and ending one removes the user's
    grants in that tenant (apps.access), so re-adding a member never resurrects old access."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="memberships")
    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="memberships")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "tenant"], name="accounts_one_membership_per_tenant")]

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("Memberships are ended, never deleted.", {self})
