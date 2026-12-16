"""Documents as data sources (#321): how a stored document becomes an `Integration` the integration seam can check, read and render like an adapter's.

An adapter registers ONE integration for the life of the process (`AppConfig.ready`, a fixed schema over rows a poller stages for everyone). A document is the opposite: it exists for one person,
appears when they upload it and is gone when they delete it, and its schema is whatever the file holds. So documents are not registered; the `PROVIDER` below is registered once, and it builds the
document's `Integration` on demand from the staged tables (`get`, `list`). Everything after that is the integration path unchanged: the model is given the schema (never a row), proposes read-only
queries that are checked against it, and the rows are read through `read(entity, scope)`, here from the document's own staged tables.

Readability is the document's own (`can_read`), not a domain scope: the owner reads their document. On a public-only scope the only eligible documents are the demo identity's
(`DEMO_OWNER`, #406, #517). #395 removed the per-document public/private switch, so there is no flag to consult; nobody else reads a document, whatever their role. A signed-in person
viewing as the public role sees that demo set."""
from __future__ import annotations

import re

from apps.core.services import utcnow

from ..scope import Scope
from .. import integrations

from . import extract
from .models import Document, DocumentTable

PREFIX = "doc-"
DOMAIN = "documents"
_KEY = re.compile(r"doc-(\d{1,12})")


def key_of(document: Document) -> str:
    return f"{PREFIX}{document.pk}"


def id_of(key) -> int | None:
    found = _KEY.fullmatch(key) if isinstance(key, str) else None
    return int(found.group(1)) if found else None


def readable_by(document: Document, scope: Scope) -> bool:
    """The owner, when they are not viewing through a public-only role. On a public-only scope, only a document whose `owner_sub` is the demo identity (`DEMO_OWNER`, #517). There is no per-document flag (#395)."""
    if scope.public_only:
        from .services import DEMO_OWNER

        return document.owner_sub == DEMO_OWNER
    return bool(scope.owner_sub) and scope.owner_sub == document.owner_sub


def _entity(table: DocumentTable) -> integrations.Entity:
    where = "The text of the file, split into passages: read them in order, or search with contains." if table.name == extract.PASSAGE else f"'{table.label}' from the file: one row per row of the table."
    return integrations.Entity(
        table.name, where + (" Only the first rows are staged." if table.truncated else ""),
        tuple(integrations.Field(c["name"], c["type"], c.get("label") or c["name"]) for c in table.columns),
    )


def schema_for(document: Document, tables: list[DocumentTable]) -> integrations.Schema:
    notes = [
        f"This is a file the person uploaded ({document.name}), staged when they uploaded it; it does not change until they upload it again. It is not a live system.",
        "Only what is in the file is here: nothing is known about anything it does not contain, and a blank cell is missing, not zero.",
        *document.notes,
    ]
    return integrations.Schema(entities=tuple(_entity(t) for t in tables), notes=tuple(notes))


def _source(document: Document, entity: str) -> dict:
    """Where a part came from, for the canvas's provenance line: an UPLOADED document (mode `document`, which the canvas words as "uploaded ... ago"), settled the moment it was staged, never stale
    (a file does not go off like a poll does)."""
    age = max(0, int((utcnow() - document.created_at).total_seconds()))
    return {
        "ref": f"documents.{document.pk}.{entity}", "system": document.name, "mode": "document", "state": "settled", "observed_at": document.created_at.isoformat(), "age_seconds": age,
        "cadence_seconds": 0, "stale": False, "error": "",
    }


def build(document: Document, tables: list[DocumentTable] | None = None) -> integrations.Integration:
    tables = tables if tables is not None else list(document.tables.all())

    def read(entity: str, scope: Scope) -> integrations.EntityRead:
        if not readable_by(document, scope):
            return integrations.EntityRead(rows=[], source=None)
        table = DocumentTable.objects.filter(document_id=document.pk, name=entity).first()  # the rows are read now: a document deleted meanwhile reads as nothing
        return integrations.EntityRead(rows=list(table.rows) if table else [], source=_source(document, entity) if table else None)

    return integrations.Integration(
        key=key_of(document), display_name=document.name, domain=DOMAIN, description=f"An uploaded file ({document.extension.lstrip('.').upper()}).", schema=schema_for(document, tables), read=read,
        public=True, kind=integrations.DOCUMENT, can_read=lambda scope: readable_by(document, scope),
    )


class Provider:
    """The integration seam's view of documents: resolve a key, list what a viewer may read."""

    def get(self, key: str) -> integrations.Integration | None:
        pk = id_of(key)
        document = Document.objects.defer("content").filter(pk=pk).first() if pk is not None else None
        return build(document) if document is not None else None

    def list(self, scope: Scope) -> list[integrations.Integration]:
        from .services import DEMO_OWNER

        mine = Document.objects.defer("content").order_by("id")
        if scope.public_only:
            found = mine.filter(owner_sub=DEMO_OWNER)
        elif scope.owner_sub:
            found = mine.filter(owner_sub=scope.owner_sub)
        else:
            found = mine.none()
        return [build(d) for d in found]


PROVIDER = Provider()
