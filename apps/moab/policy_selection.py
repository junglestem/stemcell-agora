"""The Smart Board policy revision one viewer last chose.

One row per viewer, the same per-user store as query history and the Analytics
context selection: `moab_local`, keyed by `owner_sub` (the viewer's user id).
The editor reads it on open and writes it when the version dropdown changes.
Saving a revision does not write it. Deleting the cached revision stores the
highest revision that remains.
"""
from django.db import router, transaction

from .models import SelectedPolicyVersion


def read(owner_sub):
    """The stored revision, or None when this viewer has never chosen one."""
    if not owner_sub:
        return None
    return SelectedPolicyVersion.objects.filter(owner_sub=owner_sub).values_list("version", flat=True).first()


def remember(owner_sub, version):
    """Store the revision this viewer just chose in the dropdown."""
    if not owner_sub:
        return
    alias = router.db_for_write(SelectedPolicyVersion)
    with transaction.atomic(using=alias):
        row, created = SelectedPolicyVersion.objects.select_for_update().get_or_create(
            owner_sub=owner_sub, defaults={"version": version},
        )
        if not created and row.version != version:
            row.version = version
            row.save(update_fields=["version"])


def release(deleted_version, fallback):
    """Point every cache of a deleted revision at the revision that replaces it."""
    if deleted_version == fallback:
        return
    alias = router.db_for_write(SelectedPolicyVersion)
    with transaction.atomic(using=alias):
        SelectedPolicyVersion.objects.filter(version=deleted_version).update(version=fallback)
