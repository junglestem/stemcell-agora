import json

from django.db import router, transaction

from .models import SavedBoardState, Pin


MAX_UNPINNED_STATES = 40  # a conversation's boards leave state behind; the oldest of the ones nobody pinned are pruned past this
STATE_BODY_LIMIT = 20000  # characters of JSON a board's state may hold: it is a handful of choices and edits, never data


def board_state(sub: str, key: str) -> tuple[dict, list]:
    """(params, layout) this user has kept for the board `key`, or ({}, []): the choices on its controls and the layout edits the conversation made. Per user: only their own row is read.

    An empty row is a clear that is still holding its revision, so it reads the same as no row."""
    row = SavedBoardState.objects.filter(owner_sub=sub, key=key).first() if sub and key else None
    if row is None or (not row.params and not row.layout):
        return ({}, [])
    return (dict(row.params), list(row.layout))


def clear_board_state(sub: str, key: str, revision: int = 0) -> bool:
    """Drop this user's saved state for the board `key`. The clear keeps the row when it has a revision, so an older write still in flight cannot create the filters again."""
    return save_board_state(sub, key, {}, [], revision)


def _older_write(stored: int, incoming: int) -> bool:
    """True when `incoming` must not replace what is already stored.

    A caller that sent no revision writes 0, and two such writes still update each other. Any numbered write
    lands only when it is newer, so a clear that arrived first wins over the steer that was already running.
    """
    if incoming > stored:
        return False
    return not (incoming == 0 and stored == 0)


def _prune(sub: str) -> None:
    """The newest unpinned states stay. Empty clears stay on their own budget, so a clear does not push a board the viewer kept off the list."""
    pinned = set(Pin.objects.filter(owner_sub=sub).exclude(spec_key="").values_list("spec_key", flat=True))
    loose = SavedBoardState.objects.filter(owner_sub=sub).exclude(key__in=pinned)
    filled = list(loose.exclude(params={}, layout=[]).order_by("-updated_at", "-id").values_list("pk", flat=True))
    empty = list(loose.filter(params={}, layout=[]).order_by("-updated_at", "-id").values_list("pk", flat=True))
    drop = [*filled[MAX_UNPINNED_STATES:], *empty[MAX_UNPINNED_STATES:]]
    if drop:
        SavedBoardState.objects.filter(pk__in=drop).delete()


def save_board_state(sub: str, key: str, params: dict, layout: list, revision: int = 0) -> bool:
    """Keep the board `key`'s state for this user. The caller has validated both (the server accepted the params, the layout passed the
    board's gate): this only bounds them. Rewriting the same state writes nothing, so a live refresh that re-sends what is kept is not a write.

    `revision` orders this write against a clear. An older one does not land. A clear with nothing saved yet still records the revision,
    and the row stays empty so the late write finds it. Returns whether the stored filters or layout changed."""
    if not sub or not key:
        return False
    params = {k: v for k, v in (params or {}).items() if v}
    layout = list(layout or [])
    revision = int(revision or 0)
    if len(json.dumps([params, layout])) > STATE_BODY_LIMIT:
        raise ValueError("a board's state is a few choices and edits, not data")
    with transaction.atomic(using=router.db_for_write(SavedBoardState)):
        row = SavedBoardState.objects.select_for_update().filter(owner_sub=sub, key=key).first()
        if row is not None and _older_write(row.revision, revision):
            return False
        if not params and not layout:
            if row is None:
                if revision <= 0:
                    return False
                SavedBoardState.objects.create(owner_sub=sub, key=key, params={}, layout=[], revision=revision)
                _prune(sub)
                return False
            changed = bool(row.params or row.layout)
            if not changed and revision <= row.revision:
                return False
            row.params, row.layout = {}, []
            if revision > row.revision:
                row.revision = revision
            row.save()
            return changed
        if row is not None:
            same = row.params == params and row.layout == layout
            if same and revision <= row.revision:
                return False
            if not same:
                row.params, row.layout = params, layout
            if revision > row.revision:
                row.revision = revision
            row.save()
            return not same
        SavedBoardState.objects.create(owner_sub=sub, key=key, params=params, layout=layout, revision=revision)
        _prune(sub)
    return True
