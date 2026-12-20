"""The frozen integration query and board renderer on Moab's local sources."""
import hashlib
import json
import logging

from django.core import signing
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_POST, require_safe

from . import integrations, query_history, smart_board
from .boards import services as boards
from .boards.models import Pin
from .document_views import scope_for
from .services import INTEGRATION_NAMES
from .models import AnswerVote

logger = logging.getLogger(__name__)

SALT = "moab.integration-answer"
BOARD_REF_SALT = "moab.board-ref"
# One Clear post stays inside both of these. The shell reads the same numbers off the board page and splits the batch.
CLEAR_BOARD_LIMIT = 40
CLEAR_BODY_BYTES = 20000
_WRITE_SEQ_MAX = 9_007_199_254_740_991  # the largest integer JSON keeps exact; the shell's Date.now() sequence fits


def _body(request):
    try:
        parsed = json.loads(request.body[:CLEAR_BODY_BYTES])
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _write_revision(body):
    """The client write order, or 0 when this request did not send one. None when it sent a value that is not a sequence."""
    if "write_seq" not in body:
        return 0
    value = body.get("write_seq")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > _WRITE_SEQ_MAX:
        return None
    return value


def _board_identity(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _render(spec, scope, *, params=None, layout=None, board=False):
    result, accepted = integrations.rerun(
        spec["keys"], spec["queries"], spec["lang"], spec["summary"], params,
        scope, layout=layout, board=board,
    )
    payload = integrations.payload(result, scope)
    if result.ok:
        payload["controls"] = {**payload.get("controls", {}), "params": accepted}
    return result, payload, accepted


@require_POST
def ask(request):
    body = _body(request)
    question = body.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > 500:
        return JsonResponse({"error": "Enter a question of up to 500 characters."}, status=400)
    keys = body.get("integrations", body.get("integration"))
    has_source = "integrations" in body or "integration" in body
    # Help submissions carry the current scope in selection instead.
    selected = keys if has_source else body.get("selection", [])
    if isinstance(selected, str):
        selected = [selected]
    if not (isinstance(selected, list) and len(selected) <= 40
            and (selected or not has_source)
            and all(isinstance(key, str) and key for key in selected)):
        return JsonResponse({"error": "Choose a data source to ask about."}, status=400)
    try:
        scope = scope_for(request.user)
        query_history.record(scope, selected, question)
        if not has_source:
            return JsonResponse({"error": "Choose a data source to ask about."}, status=400)
        binding = body.get("steer")
        if isinstance(binding, dict) and scope.owner_sub:
            changed = _steer(scope, question, binding, _write_revision(body))
            if changed is not None:
                return changed
        generated = integrations.generate(
            question, keys, scope, policy=smart_board.generation_policy(request.user),
            correction=body.get("amendment", "") if isinstance(body.get("amendment"), str) else "",
            previous=body.get("previous", "") if isinstance(body.get("previous"), str) else "",
        )
        payload = integrations.payload(generated, scope)
        if generated.ok and scope.owner_sub:
            spec = {
                "keys": keys, "queries": [query.describe() for query in generated.queries],
                "lang": generated.lang, "summary": generated.summary,
            }
            saved, layout = boards.board_state(scope.owner_sub, _board_identity(spec))
            if payload.get("shape") == "board" and (saved or layout):
                drawn, state, _ = _render(spec, scope, params=saved, layout=layout)
                if drawn.ok:
                    payload = {**state, "usage": payload.get("usage", {})}
            payload["feedback_token"] = signing.dumps({
                "sub": scope.owner_sub, "interaction": body.get("interaction"), "spec": spec, "question": question,
            }, salt=SALT, compress=True)
            payload["board_ref"] = _board_reference(scope.owner_sub, spec)
            payload["pin"] = _offer(scope.owner_sub, _board_identity(spec))
    except Exception as exc:
        logger.exception("ask failed")
        selected = [keys] if isinstance(keys, str) else keys
        names = ", ".join(dict.fromkeys(INTEGRATION_NAMES[key] for key in selected if key in INTEGRATION_NAMES))
        text = f"{names or 'The selected source'} could not be read ({type(exc).__name__})."
        return JsonResponse({
            "outcome": "unavailable", "error": text, "refusal_text": text, "datasets": {}, "title": "",
            "source": "integration",
            "lang": 'root = Stack([n])\nn = NoteCard("' + text.replace("\\", " ").replace('"', "'") + '", "refusal")\n',
        })
    return JsonResponse(payload)


@require_POST
def clear_board(request):
    """Drop saved state for the boards Clear just removed. The viewer's selected sources are a different store and stay."""
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to clear a board."}, status=403)
    body = _body(request)
    items = body.get("boards")
    revision = _write_revision(body)
    if revision is None or not isinstance(items, list) or len(items) > CLEAR_BOARD_LIMIT or any(not isinstance(item, dict) for item in items):
        return JsonResponse({"error": "Send the cleared boards."}, status=400)
    cleared = 0
    seen = set()
    for item in items:
        key = _cleared_key(scope.owner_sub, item)
        if key is None or key in seen:
            continue
        seen.add(key)
        if boards.clear_board_state(scope.owner_sub, key, revision):
            cleared += 1
    return JsonResponse({"cleared": cleared})


def _board_reference(sub, spec):
    """A clear handle for this viewer's board. It does not expire: a board left on screen stays clearable.

    The answer handle expires after an hour, so Clear cannot be named with it. This one only names the board
    for its owner. The signature stops another viewer from clearing it, and it carries no spec to re-run.
    """
    return signing.dumps({"sub": sub, "key": _board_identity(spec)}, salt=BOARD_REF_SALT)


def _owned_board_key(sub, token):
    """The board key a clear handle names, when the handle is this viewer's. No max age: the tab may stay open."""
    try:
        loaded = signing.loads(token, salt=BOARD_REF_SALT)
    except (signing.BadSignature, TypeError, AttributeError):
        raise Http404 from None
    if not isinstance(loaded, dict):
        raise Http404
    key = loaded.get("key")
    if loaded.get("sub") != sub or not isinstance(key, str) or not key or len(key) > 64:
        raise Http404
    return key


def _cleared_key(sub, item):
    """The board a Clear binding names, or None when it is not this viewer's."""
    try:
        if isinstance(item.get("board"), str):
            return _owned_board_key(sub, item["board"])
        if "answer" in item:
            return _board_identity(_answer(item, sub)["spec"])
        if "pin" in item:
            return _board_identity(_owned_pin(sub, item["pin"]).spec)
    except (Http404, TypeError):
        return None
    return None


@require_POST
def rerun(request):
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to use a view's controls."}, status=403)
    body = _body(request)
    spec = _owned_pin(scope.owner_sub, body["pin"]).spec if "pin" in body else _answer(body, scope.owner_sub)["spec"]
    key = _board_identity(spec)
    saved, layout = boards.board_state(scope.owner_sub, key)
    result, payload, accepted = _render(
        spec, scope, params=body.get("params", saved), layout=layout, board="pin" in body or body.get("board") is True,
    )
    if result.integration is None:
        raise Http404
    if not result.ok:
        return JsonResponse({"error": result.refusal, "state": "refused"}, status=400)
    revision = _write_revision(body)
    if payload.get("shape") == "board" and "params" in body and body.get("refresh") is not True and revision is not None:
        boards.save_board_state(scope.owner_sub, key, accepted, layout, revision)
    return JsonResponse(payload)



def _answer_key(token):
    material = {"interaction": token.get("interaction"), "spec": token.get("spec"), "question": token.get("question")}
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


@require_POST
def vote(request):
    """Record, change, withdraw, or read back this viewer's vote on one answer."""
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to vote on an answer."}, status=403)
    body = _body(request)
    token = _answer(body, scope.owner_sub)
    key = _answer_key(token)
    stored_qs = AnswerVote.objects.filter(owner_sub=scope.owner_sub, answer_key=key)
    if "vote" not in body:
        return JsonResponse({"vote": stored_qs.values_list("vote", flat=True).first() or ""})
    choice = body.get("vote")
    if choice in ("up", "down"):
        AnswerVote.objects.update_or_create(
            owner_sub=scope.owner_sub, answer_key=key, defaults={"vote": choice},
        )
        stored = choice
    elif choice == "":
        stored_qs.delete()
        stored = ""
    else:
        return JsonResponse({"error": "A vote is up, down, or withdrawn."}, status=400)
    return JsonResponse({"vote": stored})


def _answer(body, sub):
    try:
        token = signing.loads(body.get("answer", ""), salt=SALT, max_age=3600)
    except (signing.BadSignature, TypeError, AttributeError):
        raise Http404 from None
    if token["sub"] != sub or token["interaction"] != body.get("interaction"):
        raise Http404
    return token


def _owned_pin(sub, pk):
    try:
        found = Pin.objects.filter(pk=pk, owner_sub=sub, kind=Pin.INTEGRATION).first() if sub else None
    except (TypeError, ValueError, OverflowError):
        found = None
    if found is None:
        raise Http404
    return found


def _offer(sub, key):
    pk = Pin.objects.filter(owner_sub=sub, spec_key=key).values_list("pk", flat=True).first()
    return {"pinnable": True, "id": pk}


def shelf(sub):
    if not sub:
        return []
    return [
        {"id": pin.pk, "title": pin.title, "kind": pin.kind, "state": "ready", "sources": pin.sources}
        for pin in Pin.objects.filter(owner_sub=sub, kind=Pin.INTEGRATION)
    ]


@require_POST
def pin_create(request):
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to pin a view."}, status=403)
    token = _answer(_body(request), scope.owner_sub)
    spec = token["spec"]
    checked = integrations.reopen(spec["keys"], spec["queries"], spec["lang"], spec["summary"], scope, execute=False)
    if not checked.ok:
        raise Http404
    title = token["question"][:120]
    pin, created = Pin.objects.get_or_create(owner_sub=scope.owner_sub, spec_key=_board_identity(spec), defaults={
        "title": title, "question": token["question"], "lang": spec["lang"], "kind": Pin.INTEGRATION,
        "spec": spec, "sources": [item.key for item in checked.integrations], "claimed": False,
    })
    return JsonResponse({
        "pin": {"id": pin.pk, "title": pin.title, "kind": pin.kind},
        "created": created, "pins": shelf(scope.owner_sub),
    }, status=201 if created else 200)


@require_safe
def pin(request, pk):
    scope = scope_for(request.user)
    saved = _owned_pin(scope.owner_sub, pk)
    params, layout = boards.board_state(scope.owner_sub, saved.spec_key)
    generation, payload, _ = _render(saved.spec, scope, params=params, layout=layout, board=True)
    if generation.integration is None:
        raise Http404
    if not generation.ok:
        return JsonResponse({"error": generation.refusal, "state": "refused"}, status=410)
    return JsonResponse({**payload, "source": "pin", "title": saved.title, "pin": {"pinnable": True, "id": pk}})


@require_POST
def pin_rename(request, pk):
    sub = scope_for(request.user).owner_sub
    saved = _owned_pin(sub, pk)
    title = _body(request).get("title")
    title = " ".join(title.split()) if isinstance(title, str) else ""
    if not title or len(title) > 120:
        return JsonResponse({"error": "A name is one to 120 characters."}, status=400)
    saved.title = title
    saved.save(update_fields=["title"])
    return JsonResponse({"renamed": pk, "pins": shelf(sub)})


@require_POST
def pin_remove(request, pk):
    sub = scope_for(request.user).owner_sub
    _owned_pin(sub, pk).delete()
    return JsonResponse({"removed": pk, "pins": shelf(sub)})



def _steer(scope, question, binding, revision):
    try:
        spec = _owned_pin(scope.owner_sub, binding["pin"]).spec if "pin" in binding else _answer(binding, scope.owner_sub)["spec"]
    except Http404:
        return None
    key = _board_identity(spec)
    params, layout = boards.board_state(scope.owner_sub, key)
    result = integrations.steer(question, spec["keys"], spec["queries"], spec["lang"], spec["summary"], params, layout, scope)
    if result.status == "not_for_board":
        return None
    reply = {"status": result.status, "reply": result.reply, "changes": result.changes}
    if result.status != "steered":
        return JsonResponse({"steer": reply})
    # A clear that landed while this steer was running holds a newer revision. Saving here would put the filters back.
    if revision is not None:
        boards.save_board_state(scope.owner_sub, key, result.accepted, result.layout, revision)
    payload = integrations.payload(result.generation, scope)
    payload["controls"] = {**payload.get("controls", {}), "params": result.accepted}
    return JsonResponse({**payload, "steer": reply})
