"""Public share state and its audit entry commit on the same connection."""
import secrets

from django.db import router, transaction
from django.http import Http404

from apps.access import services as access
from apps.tenancy import services as tenancy

from .models import Pin, PinnedViewShare


def _audit(actor, pin_id, enabled):
    action = "pinned_view_share.enable" if enabled else "pinned_view_share.revoke"
    access.record_audit(
        action, actor=actor, tenant=tenancy.deployment_tenant(),
        detail={"pin_id": pin_id, **({"acknowledged": True} if enabled else {})},
    )


def set_enabled(actor, pin_id, enabled):
    with transaction.atomic(using=router.db_for_write(PinnedViewShare)):
        share, _ = PinnedViewShare.objects.select_for_update().get_or_create(pin_id=pin_id)
        if not Pin.objects.filter(pk=pin_id, owner_sub=str(actor.pk), kind=Pin.INTEGRATION).exists():
            raise Http404
        if enabled != bool(share.token):
            share.token = secrets.token_urlsafe(32) if enabled else None
            share.save(update_fields=["token"])
            _audit(actor, pin_id, enabled)
        return share.token


def revoke_removed_pins(actor, pin_ids):
    if not pin_ids:
        return
    with transaction.atomic(using=router.db_for_write(PinnedViewShare)):
        enabled = PinnedViewShare.objects.select_for_update().filter(pin_id__in=pin_ids, token__isnull=False)
        for share in enabled.order_by("pin_id"):
            share.token = None
            share.save(update_fields=["token"])
            _audit(actor, share.pin_id, False)
