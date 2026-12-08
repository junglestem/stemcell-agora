"""The suite's break-glass local admin (standard filed on jstem-devops #25 / #53, Dec 7, 2026), as Agora implements it.

This is deliberately NOT a User and not a role: it has its own table, its own password, its own login path and its own session
marker, and this app imports nothing from accounts, access or tenancy (an import contract enforces it). So it cannot mint
users or change RBAC, and it never appears in the identity feed. Its whole reach is local triage and repair of Agora's own OIDC
configuration. There is exactly one, created from the command line, never through a UI.
"""
from django.db import models


class BreakGlassAccount(models.Model):
    username = models.CharField(max_length=40, default="breakglass", unique=True)
    password = models.CharField(max_length=128)  # hashed
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_rotated_at = models.DateTimeField(auto_now_add=True)
    # Set by every successful sign-in. A used credential has been read out of the vault by a human, so it stops working for NEW
    # sign-ins until `manage.py rotate_breakglass` replaces it (the suite standard: the password rotates after any use).
    rotation_required = models.BooleanField(default=False)


class BreakGlassEvent(models.Model):
    """Every use, logged. Append-only (a database trigger refuses UPDATE, DELETE and TRUNCATE)."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    kind = models.CharField(max_length=30)  # login.success, login.failure, login.blocked, login.refused_rotation_pending, action, logout, provision, rotate
    ip = models.CharField(max_length=64, blank=True)
    user_agent = models.CharField(max_length=200, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-id"]
