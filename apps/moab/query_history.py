"""Personal Analytics question recall, keyed by viewer and source."""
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


def record(scope, sources, question):
    """Append the question text and keep the newest ``LIMIT`` entries."""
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
            row.questions = (list(row.questions or []) + [question])[-LIMIT:]
            row.save(update_fields=["questions"])
