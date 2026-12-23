"""The read-only feedback export the daily docs sweep pulls.

One record per answer that holds a vote or a miss explanation. The shape matches the Moab export
(`GET /feedback/export`, stemcell-moab PR #146): a bearer token, a `<changed_at>_<id>` cursor, and
records of `vote`, `miss`, `answer`, `cache`, and `integration`.

ABOS records the vote on `AnswerVote` through the signed answer handle (`query_views.answer_token`).
There is no usage fact and no interpretation cache on this path, so `answer.usage_id` is the answer
key, `cache` is null, and `integration` is the spec the handle already carried (keys and query ids).
The question text, the served Lang, and the rater are not stored on the row and are not exported.

Records changed within `SETTLE_SECONDS` are held back, and so is everything after them, so a cursor
never passes a write that has not committed.
"""
import hmac
import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.http import JsonResponse
from django.utils.dateparse import parse_datetime
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import AnswerVote

logger = logging.getLogger(__name__)

MISS_CATEGORIES = (
    ("wrong_scope", "Wrong scope"),
    ("wrong_data", "Wrong data"),
    ("wrong_presentation", "Wrong presentation"),
    ("data_missing", "Data missing"),
)
CATEGORY_VALUES = tuple(value for value, _label in MISS_CATEGORIES)
MAX_EXPLANATION_CHARS = 2000

SCHEMA = 1
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
SETTLE_SECONDS = 5
EVENT_KINDS = ("vote", "explanation")

_closed_warned = False


class ExportRequestError(ValueError):
    """The request names a watermark or limit the export cannot read. The message is safe to return."""


def _stamp(moment) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _aware(raw):
    moment = parse_datetime(raw) if isinstance(raw, str) else None
    return moment if moment is not None and moment.tzinfo is not None else None


def parse_cursor(raw: str) -> tuple:
    """`<changed_at>_<id>` back to (datetime, int)."""
    stamp, _, ident = (raw or "").rpartition("_")
    moment = _aware(stamp)
    if moment is None or not ident.isdigit():
        raise ExportRequestError("after must be a cursor returned by this export.")
    return moment, int(ident)


def cursor_of(moment, ident: int) -> str:
    return f"{_stamp(moment)}_{ident}"


def clean_categories(raw) -> list[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, (list, tuple)) or not all(isinstance(item, str) for item in raw):
        raise ExportRequestError("Categories must be a list.")
    if any(item not in CATEGORY_VALUES for item in raw):
        raise ExportRequestError("Unknown category.")
    return [value for value in CATEGORY_VALUES if value in raw]


def clean_explanation(raw) -> str:
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        raise ExportRequestError("The explanation must be words.")
    text = raw.strip()
    if len(text) > MAX_EXPLANATION_CHARS:
        raise ExportRequestError(f"Keep the explanation under {MAX_EXPLANATION_CHARS} characters.")
    return text


def binding_from_token(token, *, served_at) -> dict:
    """The export identity of an answer, taken from the handle the vote already verified.

    The question and the Lang stay out of the row. Query ids are the schema names the digest names.
    """
    spec = token.get("spec") if isinstance(token.get("spec"), dict) else {}
    keys = spec.get("keys")
    if isinstance(keys, str):
        keys = [keys]
    keys = [key for key in keys if isinstance(key, str) and key] if isinstance(keys, list) else []
    names = []
    queries = spec.get("queries")
    if isinstance(queries, list):
        for query in queries:
            if isinstance(query, str) and query:
                names.append(query)
            elif isinstance(query, dict) and isinstance(query.get("id"), str) and query["id"]:
                names.append(query["id"])
    integration = None
    if keys or names:
        integration = {"key": keys[0] if keys else None, "queries": names, "model": None, "valid": True}
        if len(keys) > 1:
            integration["keys"] = keys
    return {
        "source": "integration",
        "refs": [],
        "entities": [],
        "served_at": _stamp(served_at),
        "integration": integration,
    }


def _events(row) -> list[dict]:
    """Vote and explanation events. A stored vote whose trail is still empty is revision 1 of that vote."""
    out = []
    for entry in row.history or []:
        if isinstance(entry, dict) and entry.get("kind") in EVENT_KINDS and _aware(entry.get("at")) is not None:
            out.append(entry)
    if out:
        return out
    if row.vote in ("up", "down"):
        moment = row.changed_at or row.updated_at
        return [{"kind": "vote", "from": "", "vote": row.vote, "at": _stamp(moment)}]
    return []


def _changed(events) -> object:
    return max(_aware(event["at"]) for event in events)


def _record(row, events) -> dict:
    changed = _changed(events)
    explanations = [
        {"at": event["at"], "vote": event.get("vote", ""), "categories": list(event.get("categories") or []), "text": event.get("text", "")}
        for event in events if event.get("kind") == "explanation"
    ]
    binding = row.binding if isinstance(row.binding, dict) else {}
    served_at = binding.get("served_at") or _stamp(row.updated_at)
    return {
        "id": row.id,
        "revision": len(events),
        "changed_at": _stamp(changed),
        "interaction": row.interaction or "",
        "answer": {
            "usage_id": row.answer_key,
            "source": binding.get("source") or "integration",
            "refs": list(binding.get("refs") or []),
            "entities": list(binding.get("entities") or []),
            "served_at": served_at,
        },
        "vote": {
            "current": row.vote if row.vote in ("up", "down") else "",
            "events": [{"at": event["at"], "from": event.get("from", ""), "vote": event.get("vote", "")} for event in events if event.get("kind") == "vote"],
        },
        "miss": {
            "categories": list(row.categories or []),
            "explanation": row.explanation or "",
            "explanations": explanations,
        },
        "cache": None,
        "integration": binding.get("integration"),
        "_cursor": cursor_of(changed, row.id),
    }


def export(*, after: str | None = None, since: str | None = None, limit=None, now=None) -> dict:
    """The page of feedback records after the watermark. `after` is a cursor, `since` a timestamp. Neither means from the beginning."""
    if after and since:
        raise ExportRequestError("Give after or since, not both.")
    try:
        size = DEFAULT_LIMIT if limit in (None, "") else int(limit)
    except (TypeError, ValueError):
        raise ExportRequestError("limit must be a whole number.") from None
    if isinstance(limit, bool) or not 1 <= size <= MAX_LIMIT:
        raise ExportRequestError(f"limit must be between 1 and {MAX_LIMIT}.")
    floor = None
    if after:
        floor = parse_cursor(after)
    elif since:
        moment = _aware(since)
        if moment is None:
            raise ExportRequestError("since must be an ISO 8601 timestamp with a time zone, such as 2026-12-07T00:00:00Z.")
        floor = (moment, float("inf"))
    now = now or timezone.now()
    settled = now - timedelta(seconds=SETTLE_SECONDS)

    rows = AnswerVote.objects.all()
    if floor is not None:
        rows = rows.filter(Q(changed_at__gte=floor[0]) | Q(changed_at__isnull=True, updated_at__gte=floor[0]))
    candidates = []
    for row in rows:
        events = _events(row)
        if not events:
            continue
        changed = _changed(events)
        if floor is not None and (changed, row.id) <= floor:
            continue
        candidates.append((changed, row.id, row, events))
    candidates.sort(key=lambda item: item[:2])
    ready = []
    for item in candidates:
        if item[0] > settled:
            break
        ready.append(item)
    page = ready[:size]
    records = [_record(row, events) for _, _, row, events in page]
    cursor = records[-1]["_cursor"] if records else (after or None)
    for record in records:
        del record["_cursor"]
    return {
        "schema": SCHEMA,
        "generated_at": _stamp(now),
        "count": len(records),
        "more": len(ready) > len(page),
        "next": cursor,
        "records": records,
    }


def _bearer(request) -> bytes:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip().encode() if scheme.lower() == "bearer" else b""


@require_safe
@never_cache
def feedback_export(request):
    """Machine access only. A signed-in session does not authorize this, and a token in the query string is not read."""
    global _closed_warned
    expected = settings.FEEDBACK_EXPORT_TOKEN.encode()
    supplied = _bearer(request)
    if not expected and not _closed_warned:
        logger.warning("feedback export refused: FEEDBACK_EXPORT_TOKEN is not set")
        _closed_warned = True
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        refused = JsonResponse({"error": "unauthorized"}, status=401)
        refused["WWW-Authenticate"] = "Bearer"
        return refused
    try:
        page = export(after=request.GET.get("after"), since=request.GET.get("since"), limit=request.GET.get("limit"))
    except ExportRequestError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(page)
