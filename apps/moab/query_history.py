"""Personal Analytics question recall, keyed by the existing scope objects."""
from django.db import router, transaction

from .documents.models import Document
from .documents.sources import id_of, key_of
from .models import QueryHistory

BASELINE = "abos"
LIMIT = 25


def read(owner_sub, sources):
    return dict(QueryHistory.objects.filter(
        owner_sub=owner_sub, source__in=sources,
    ).values_list("source", "questions"))


def record(scope, sources, question):
    if not scope.owner_sub:
        return
    if sources:
        allowed = scope.integration_keys.intersection(sources)
        document_ids = {pk for key in sources if (pk := id_of(key)) is not None}
        if document_ids:
            owned = Document.objects.filter(owner_sub=scope.owner_sub, pk__in=document_ids).only("id")
            allowed = allowed.union(key_of(document) for document in owned)
    else:
        allowed = {BASELINE}

    alias = router.db_for_write(QueryHistory)
    with transaction.atomic(using=alias):
        # Lock in the same order for questions spanning overlapping sources.
        for source in sorted(allowed):
            row, _ = QueryHistory.objects.select_for_update().get_or_create(
                owner_sub=scope.owner_sub, source=source,
            )
            row.questions = (row.questions + [question])[-LIMIT:]
            row.save(update_fields=["questions"])
