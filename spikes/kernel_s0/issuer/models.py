import uuid

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models

from .catalog import ROLES


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra):  # only used via services.create_user
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    """Opaque stable `sub` (the uuid pk); email is the login; deactivated, never deleted (ruling 6)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)
    # Position in the identity change feed (see services.bump); 0 = never bumped.
    sync_seq = models.BigIntegerField(default=0, db_index=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]
    objects = UserManager()


class OrgNode(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=[("corporate", "corporate"), ("site", "site")])


class Grant(models.Model):
    """(user, org node, role). Direct grants only; inheritance is expanded at read time, never stored."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="grants")
    node = models.ForeignKey(OrgNode, on_delete=models.PROTECT)
    role = models.CharField(max_length=60, choices=[(r, r) for r in ROLES])

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "node", "role"], name="s0_grant_unique")]
