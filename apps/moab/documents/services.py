"""documents seam (#321): a person's uploaded files as data sources.

Upload checks the type (by extension AND by what is inside), the size (10 MB a file, 100 MB a person), extracts and stages the content (`extract.py`) and stores a copy; list and delete are per
owner (there is no public/private switch, #395: a document is its owner's alone). On a public-only scope the only eligible documents are the demo identity's (#517). Other apps reach documents only through this module. The integration seam sees documents through `sources.PROVIDER` (registered in `AppConfig.ready`), not through here."""
from __future__ import annotations

import re
import zlib
from dataclasses import dataclass

from django.db import connections, router, transaction

from ..scope import Scope

from . import extract, kinds, sources
from .models import Document, DocumentTable

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_USER_BYTES = 100 * 1024 * 1024
MAX_NAME = 200

__all__ = ["MAX_FILE_BYTES", "MAX_USER_BYTES", "UploadError", "accept_attribute", "accepted_types", "is_document_key", "key_of", "limits", "listing", "not_accepted", "refusals", "remove", "upload", "usage"]


class UploadError(Exception):
    """An upload that is refused, with words for the person and the HTTP status the shell answers with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024 else f"{max(1, round(size / 1024))} KB" if size else "0 KB"


def size_text(size: int) -> str:
    """A byte count in the unit that fits it, KB below a megabyte, MB below a gigabyte, GB above: one decimal, dropped when it is a whole number ("100 MB", "1.5 GB")."""
    for unit, step in (("GB", 1024**3), ("MB", 1024**2)):
        if size >= step:
            return f"{size / step:.1f}".removesuffix(".0") + f" {unit}"
    return f"{max(1, round(size / 1024))} KB" if size else "0 KB"


LABEL_WIDTH, LABEL_EM, LABEL_MAX_SIZE, LABEL_MIN_SIZE = 42.0, 0.36, 12.0, 5.0  # the floppy's label: its writable width, the handwriting face's mean advance (in em) and the size range, all in the icon's 64-unit box
LABEL_MID, LABEL_LEADING = 25.8, 0.95  # the two lines are centred on this y (the label below its header band) and sit this many em apart


def first_name(display_name: str) -> str:
    """The first word of a display name, and nothing after it (#395): "Charlie Smith" is "Charlie". A bare sign-in name that is an address gives the part before the @."""
    words = re.sub(r"[\x00-\x1f\x7f\s]+", " ", display_name or "").strip().split(" ")
    return words[0].split("@")[0]


def disk_label(display_name: str) -> dict:
    """What the floppy's label says (#384, reworked by #395): two centred lines, the person's FIRST name possessive ("Charlie's") over "Docs", never a last name. Both lines are written at one size in the icon's own units,
    the largest that fits the first line on the label (capped at LABEL_MAX_SIZE), so a long first name shrinks rather than overflowing or wrapping; past the smallest legible size the name is cut with an ellipsis. `y1`
    and `y2` are the two baselines. The page draws it per person; nothing here reads anyone but the name it is given."""
    name = first_name(display_name) or "My"
    suffix = "" if name == "My" else "'s"
    most = int(LABEL_WIDTH / (LABEL_EM * LABEL_MIN_SIZE))  # the longest line that still fits at the smallest size
    first = name + suffix
    if len(first) > most:
        first = name[: most - len(suffix) - 1].rstrip() + "…" + suffix
    size = max(LABEL_MIN_SIZE, min(LABEL_MAX_SIZE, LABEL_WIDTH / (LABEL_EM * len(first))))
    leading = size * LABEL_LEADING
    y1 = LABEL_MID - leading / 2 + 0.3 * size
    return {"first": first, "second": "Docs", "size": f"{size:.2f}", "y1": f"{y1:.2f}", "y2": f"{y1 + leading:.2f}"}


def limits() -> dict:
    return {"file_bytes": MAX_FILE_BYTES, "user_bytes": MAX_USER_BYTES, "file_text": f"{MAX_FILE_BYTES // (1024 * 1024)} MB", "user_text": f"{MAX_USER_BYTES // (1024 * 1024)} MB"}


def accepted_types() -> list[dict]:
    """What may be uploaded, for the upload dialog, the docs and the generated help guide: [{extension, label, icon, family, hue}]."""
    return [{"extension": k.extension, "label": k.label, "icon": k.icon, "family": k.family, "hue": k.hue, "reading": kinds.READING[k.family], "family_title": kinds.FAMILY_TITLES[k.family]} for k in kinds.KINDS]


def refusals() -> dict[str, str]:
    """The reason for each type that is refused by name (extension -> sentence): the upload dialog says it before anything is sent, the server says the same after."""
    return dict(kinds.NOT_ACCEPTED)


def not_accepted() -> list[str]:
    """The refusals that name a type people expect to work (Access, the older PowerPoint), once each, for the docs and the generated help guide."""
    return list(dict.fromkeys(kinds.NOT_ACCEPTED.values()))


def accept_attribute() -> str:
    return kinds.accept_attribute()


def key_of(document_id: int) -> str:
    return f"{sources.PREFIX}{document_id}"


def is_document_key(key) -> bool:
    return sources.id_of(key) is not None


QUOTA_FULL = "Your document storage is full. Delete documents to make room."


DEMO_OWNER = "moab-demo"  # the shared jungleSTEM Demo identity (#406): whose documents anybody on the public demo board uploads. Not an Agora `sub` (those are never this); one quota (MAX_USER_BYTES) is shared across all demo use


def is_demo_viewer(scope: Scope, *, kiosk: bool) -> bool:
    """True for a viewer on the public demo board: the public role with nobody signed in, in a live kiosk session. `kiosk` is the caller's answer to "did this visitor enter through the kiosk door while its admin switch is on"
    (`access.in_kiosk`): the scope alone cannot say, because every anonymous request has the public scope, so without it an anonymous request that never entered the board (or whose switch was turned off) would pass. A signed-in
    person viewing as the public role is not (they stay read-only, #321)."""
    return bool(kiosk) and scope.public_only and not scope.owner_sub


def usage(owner_sub: str) -> dict:
    """A person's room, from the same `MAX_USER_BYTES` the upload enforces. Feeds the Documents drawer's capacity bar (#384, which restyled #342's gauge; #513 moved that same bar to the drawer foot): `used_percent` (0 to 100, of that maximum) is the fill, `low` is true when
    free space is under a tenth of the maximum (the fill turns warning red), and `free_text` / `limit_text` are the "X free of Y" readout, in KB, MB or GB as they grow. Drawn by the page at load and redrawn from every upload and delete reply."""
    used = sum(Document.objects.filter(owner_sub=owner_sub).values_list("size_bytes", flat=True)) if owner_sub else 0
    free = max(0, MAX_USER_BYTES - used)
    return {"used": used, "used_text": megabytes(used), "free": free, "free_text": size_text(free), "free_percent": round(100 * free / MAX_USER_BYTES, 1), "used_percent": round(100 * (MAX_USER_BYTES - free) / MAX_USER_BYTES, 1), "low": free * 10 < MAX_USER_BYTES, "limit": MAX_USER_BYTES, "limit_text": size_text(MAX_USER_BYTES), "file_limit": MAX_FILE_BYTES, "file_limit_text": limits()["file_text"]}


def _display_name(raw: str) -> str:
    name = re.split(r"[\\/]", raw or "")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[-MAX_NAME:]


def upload(owner_sub: str, filename: str, data: bytes) -> Document:
    """Stage and store one upload for its owner, or raise `UploadError`. The stored file is a copy; nothing is written to the person's original (there is no path to it here, only the bytes sent)."""
    if not owner_sub:
        raise UploadError("Sign in to upload documents.", 403)
    name = _display_name(filename)
    if not name:
        raise UploadError("That file has no name.")
    ext = kinds.extension_of(name)
    kind = kinds.kind_for(name)
    if kind is None:
        why = kinds.NOT_ACCEPTED.get(ext)
        raise UploadError(why or f"{ext or 'That kind of file'} is not accepted. Accepted types: {kinds.accepted_list()}.", 415)
    if not data:
        raise UploadError("That file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise UploadError(f"That file is {megabytes(len(data))}; the limit is {limits()['file_text']} a file.", 413)
    try:
        staged = extract.extract(kind, data)
    except extract.Rejected as exc:
        raise UploadError(exc.message, 422) from None
    alias = router.db_for_write(Document)
    with transaction.atomic(using=alias):
        with connections[alias].cursor() as cursor:  # one upload per person at a time, so two at once cannot both squeeze under the cap
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [0x646F63, zlib.crc32(owner_sub.encode()) - 2**31])
        used = sum(Document.objects.filter(owner_sub=owner_sub).values_list("size_bytes", flat=True))
        if used + len(data) > MAX_USER_BYTES:
            raise UploadError(QUOTA_FULL, 413)
        document = Document.objects.create(owner_sub=owner_sub, name=name, extension=ext, size_bytes=len(data), content=data, notes=staged.notes)
        DocumentTable.objects.bulk_create([
            DocumentTable(document=document, position=at, name=t.name, label=t.label, columns=t.columns, rows=t.rows, row_count=len(t.rows), truncated=t.truncated)
            for at, t in enumerate(staged.tables)
        ])
    return document


def listing(scope: Scope, *, kiosk: bool = False) -> list[dict]:
    """The documents this viewer sees as tiles: their own when signed in and not on a public-only role, or, on a public-only scope, only the demo identity's (`DEMO_OWNER`, #517). There is no per-document
    public/private flag (#395). Another signed-in person never sees someone else's, and a signed-in person viewing as the public role sees the demo set. `editable` is whether they may delete a document: only its owner, and not while viewing as the public role.
    The one exception (#406): on the public demo board (`kiosk`, a live kiosk session) a viewer may delete the demo identity's documents (`editable`), and only those."""
    demo = is_demo_viewer(scope, kiosk=kiosk)
    if scope.public_only:
        found = Document.objects.defer("content").filter(owner_sub=DEMO_OWNER)
    elif scope.owner_sub:
        found = Document.objects.defer("content").filter(owner_sub=scope.owner_sub)
    else:
        return []
    tiles = []
    for document in found.order_by("id").prefetch_related("tables"):
        kind = kinds.BY_EXTENSION.get(document.extension)
        tiles.append({
            "id": document.pk, "key": key_of(document.pk), "name": document.name, "extension": document.extension, "icon": kind.icon if kind else document.extension.lstrip(".").upper()[:4],
            "type": kind.label if kind else "", "family": kind.family if kind else "", "hue": kind.hue if kind else 7, "size": document.size_bytes, "size_text": megabytes(document.size_bytes),
            "uploaded_at": document.created_at.isoformat(), "editable": not scope.public_only or (demo and document.owner_sub == DEMO_OWNER), "notes": list(document.notes),
            "tables": [{"name": t.name, "label": t.label, "rows": t.row_count, "truncated": t.truncated} for t in document.tables.all()],
        })
    return tiles


def remove(owner_sub: str, document_id: int) -> str | None:
    """Delete the owner's document: the stored file and every staged row, permanently (the tables cascade with it). The key it had, or None when the owner has no such document."""
    document = Document.objects.defer("content").filter(pk=document_id, owner_sub=owner_sub).first() if owner_sub else None
    if document is None:
        return None
    key = key_of(document.pk)
    document.delete()
    return key
