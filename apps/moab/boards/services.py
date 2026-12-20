import json

from django.db import router, transaction

from .models import SavedBoardState, Pin


MAX_UNPINNED_STATES = 40  # a conversation's boards leave state behind; the oldest of the ones nobody pinned are pruned past this
STATE_BODY_LIMIT = 20000  # characters of JSON a board's state may hold: it is a handful of choices and edits, never data


def board_state(sub: str, key: str) -> tuple[dict, list]:
    """(params, layout) this user has kept for the board `key`, or ({}, []): the choices on its controls and the layout edits the conversation made. Per user: only their own row is read."""
    row = SavedBoardState.objects.filter(owner_sub=sub, key=key).first() if sub and key else None
    return (dict(row.params), list(row.layout)) if row is not None else ({}, [])


def clear_board_state(sub: str, key: str) -> bool:
    """Drop this user's saved state for the board `key`. Nothing saved is no row, the same write as saving a state with nothing in it."""
    return save_board_state(sub, key, {}, [])


def save_board_state(sub: str, key: str, params: dict, layout: list) -> bool:
    """Keep the board `key`'s state for this user: a state with nothing in it is no row (the board as saved). The caller has validated both (the server accepted the params, the layout passed the
    board's gate): this only bounds them. Rewriting the same state writes nothing, so a live refresh that re-sends what is kept is not a write. Returns whether the stored state changed."""
    if not sub or not key:
        return False
    params = {k: v for k, v in (params or {}).items() if v}
    layout = list(layout or [])
    if len(json.dumps([params, layout])) > STATE_BODY_LIMIT:
        raise ValueError("a board's state is a few choices and edits, not data")
    with transaction.atomic(using=router.db_for_write(SavedBoardState)):
        row = SavedBoardState.objects.select_for_update().filter(owner_sub=sub, key=key).first()
        if not params and not layout:
            return bool(row and row.delete())
        if row is not None:
            if row.params == params and row.layout == layout:
                return False
            row.params, row.layout = params, layout
            row.save()
            return True
        SavedBoardState.objects.create(owner_sub=sub, key=key, params=params, layout=layout)
        pinned = set(Pin.objects.filter(owner_sub=sub).exclude(spec_key="").values_list("spec_key", flat=True))
        loose = list(SavedBoardState.objects.filter(owner_sub=sub).exclude(key__in=pinned).order_by("-updated_at", "-id").values_list("pk", flat=True))
        SavedBoardState.objects.filter(pk__in=loose[MAX_UNPINNED_STATES:]).delete()
    return True
