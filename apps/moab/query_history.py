"""Personal Analytics question recall, keyed by the existing scope objects.

An entry is the submitted text, or a hidden snapshot of a compiled ask
(``{"text", "hash", "snapshot"}``). ``read`` returns only the text. A snapshot
lives and dies with that history entry; nothing here evicts them on their own.
"""
from django.db import router, transaction

from .documents.models import Document
from .documents.sources import id_of, key_of
from .models import QueryHistory

BASELINE = "abos"
LIMIT = 25


def _text(entry) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and isinstance(entry.get("text"), str):
        return entry["text"]
    return ""


def read(owner_sub, sources):
    stored = QueryHistory.objects.filter(
        owner_sub=owner_sub, source__in=sources,
    ).values_list("source", "questions")
    return {source: [_text(entry) for entry in questions] for source, questions in stored}


def _sources(scope, sources):
    if not scope.owner_sub:
        return set()
    if sources:
        allowed = set(scope.integration_keys).intersection(sources)
        document_ids = {pk for key in sources if (pk := id_of(key)) is not None}
        if document_ids:
            owned = Document.objects.filter(owner_sub=scope.owner_sub, pk__in=document_ids).only("id")
            allowed.update(key_of(document) for document in owned)
        return allowed
    return {BASELINE}


def record(scope, sources, question, *, fingerprint=None, snapshot=None):
    """Append ``question`` and keep the newest ``LIMIT`` entries.

    A snapshot passed in is written on that new entry in the same update that
    trims. Recalling the oldest compiled question can then drop the old copy
    without losing the structure.
    """
    entry = question
    if fingerprint and isinstance(snapshot, dict):
        entry = {"text": question, "hash": fingerprint, "snapshot": snapshot}
    _update(scope, sources, lambda questions: (list(questions) + [entry])[-LIMIT:])


def attach(scope, sources, question, fingerprint, snapshot):
    """Replace the history entry just recorded for ``question`` with its snapshot.

    Does not append. The entry ``record`` added is the last one whose text matches.
    """
    entry = {"text": question, "hash": fingerprint, "snapshot": snapshot}

    def replace(questions):
        updated = list(questions)
        for index in range(len(updated) - 1, -1, -1):
            if _text(updated[index]) == question:
                updated[index] = entry
                break
        return updated

    _update(scope, sources, replace)


def _update(scope, sources, change):
    allowed = _sources(scope, sources)
    if not allowed:
        return
    alias = router.db_for_write(QueryHistory)
    with transaction.atomic(using=alias):
        # Lock in the same order for questions spanning overlapping sources.
        for source in sorted(allowed):
            row, _ = QueryHistory.objects.select_for_update().get_or_create(
                owner_sub=scope.owner_sub, source=source,
            )
            row.questions = change(row.questions or [])
            row.save(update_fields=["questions"])
