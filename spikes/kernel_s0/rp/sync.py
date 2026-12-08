"""Pull the identity feed into the cache. Runs ONLY in the sync worker process, whose database role is the only
one allowed to write the cache tables."""
import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import CachedUser, SyncState

T = 5


def _bearer():
    r = requests.post(
        settings.S0_ISSUER_INTERNAL + "/token/",
        data={"grant_type": "client_credentials", "scope": "sync:read sync:credentials"},
        auth=(settings.S0_SYNC_CLIENT_ID, settings.S0_SYNC_CLIENT_SECRET),
        timeout=T,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def run_once():
    """Apply every change after the cursor, page by page; the cursor moves in the same transaction as the rows
    (so a crash replays a page, never skips one). Never deletes (users are deactivated, never deleted: ruling 6)."""
    state, _ = SyncState.objects.get_or_create(pk=1)
    try:
        token = _bearer()
        applied = 0
        while True:
            r = requests.get(
                settings.S0_ISSUER_INTERNAL + "/sync/v1/identity",
                params={"after": state.cursor, "limit": 200},
                headers={"Authorization": f"Bearer {token}"},
                timeout=T,
            )
            r.raise_for_status()
            rows = r.json()["users"]
            if not rows:
                break
            with transaction.atomic():
                for u in rows:
                    CachedUser.objects.update_or_create(
                        sub=u["sub"],
                        defaults={
                            "email": u["email"].lower(),
                            "name": u["name"],
                            "is_active": u["is_active"],
                            "claims": u["claims"],
                            "password_hash": u["password_hash"],
                            "seq": u["seq"],
                        },
                    )
                state.cursor = rows[-1]["seq"]
                state.save(update_fields=["cursor"])
            applied += len(rows)
        state.last_ok_at, state.last_error = timezone.now(), ""
        state.save(update_fields=["last_ok_at", "last_error"])
        return applied
    except Exception as e:  # outage / partition: keep serving the last good cache, record why
        state.last_error = f"{type(e).__name__}: {e}"[:500]
        state.save(update_fields=["last_error"])
        raise
