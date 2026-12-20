"""The Analytics context one viewer last left, keyed like QueryHistory.

One row per viewer (`owner_sub`, the same id query history uses). Absent row: the board
opens on ABOS. A stored row is that viewer's context on every entry that does not name a source.
"""
from django.db import router, transaction

from . import integrations
from .documents.models import Document
from .documents.sources import id_of, key_of
from .models import SelectedContext
from .query_history import BASELINE
from .services import INTEGRATION_NAMES


class Rejected(Exception):
    """The posted sources are not a context this viewer can open."""


def read(owner_sub):
    """The stored source keys, or None when this viewer has never selected a context."""
    if not owner_sub:
        return None
    found = SelectedContext.objects.filter(owner_sub=owner_sub).values_list("sources", flat=True).first()
    return list(found) if found is not None else None


def remember(scope, sources):
    """Replace this viewer's context. Returns the stored keys. Raises Rejected for a context they cannot open."""
    if not scope.owner_sub:
        return None
    cleaned = _clean(scope, sources)
    alias = router.db_for_write(SelectedContext)
    with transaction.atomic(using=alias):
        row, created = SelectedContext.objects.select_for_update().get_or_create(
            owner_sub=scope.owner_sub, defaults={"sources": cleaned},
        )
        if not created and row.sources != cleaned:
            row.sources = cleaned
            row.save(update_fields=["sources"])
    return cleaned


def _clean(scope, sources):
    if (not isinstance(sources, list) or len(sources) > 40
            or not all(isinstance(key, str) and key and len(key) <= 64 for key in sources)):
        raise Rejected
    if not sources or sources == [BASELINE]:
        return [BASELINE]
    if BASELINE in sources:
        raise Rejected
    ready = {item["key"] for item in integrations.available(scope)}
    document_ids = {pk for key in sources if (pk := id_of(key)) is not None}
    owned = set()
    if document_ids:
        found = Document.objects.filter(owner_sub=scope.owner_sub, pk__in=document_ids).only("id")
        owned = {key_of(document) for document in found}
    cleaned = []
    for key in sources:
        if key in cleaned:
            continue
        if id_of(key) is not None:
            if key not in owned:
                raise Rejected
        elif key not in ready or key not in scope.integration_keys or key not in INTEGRATION_NAMES:
            raise Rejected
        cleaned.append(key)
    return cleaned
