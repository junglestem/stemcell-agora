"""The frozen integration query and board renderer on Moab's local sources."""
import hashlib
import json
import logging
from datetime import datetime, timedelta
from secrets import token_urlsafe
from time import perf_counter

from django.core import signing
from django.db import DatabaseError, IntegrityError, router, transaction
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe

from apps.console import services as console

from . import dashboard_templates as templates
from . import feedback_export, integrations, model_registry, query_history, query_snapshot, smart_board
from .boards import services as boards, sharing
from .boards.models import Pin
from .document_views import scope_for
from .services import INTEGRATION_NAMES, integration_names
from .models import AnswerVote
from .query_protection import QueryBudgetExceeded, admission, read_budget

logger = logging.getLogger(__name__)

SALT = "moab.integration-answer"


def _body(request, *, encoded=None):
    try:
        parsed = json.loads(request.body[:20000] if encoded is None else encoded[:20000])
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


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


def _ask_shape(body):
    """Question and source checks that ran before the scope read."""
    question = body.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > 500:
        return JsonResponse({"error": "Enter a question of up to 500 characters."}, status=400), None, None, None
    keys = body.get("integrations", body.get("integration"))
    has_source = "integrations" in body or "integration" in body
    # Help submissions carry the current scope in selection instead.
    selected = keys if has_source else body.get("selection", [])
    if isinstance(selected, str):
        selected = [selected]
    if not (isinstance(selected, list) and len(selected) <= 40
            and all(isinstance(key, str) and key for key in selected)):
        return JsonResponse({"error": "Choose a data source to ask about."}, status=400), None, None, None
    return None, keys, has_source, selected


def _source_unavailable(keys, exc):
    logger.exception("ask failed")
    selected = [keys] if isinstance(keys, str) else keys
    source_keys = [key for key in selected if key in INTEGRATION_NAMES]
    try:
        labels = integration_names(source_keys)
    except DatabaseError:
        labels = {key: INTEGRATION_NAMES[key] for key in source_keys}
    names = ", ".join(dict.fromkeys(labels.values()))
    text = f"{names or 'The selected source'} could not be read ({type(exc).__name__})."
    return JsonResponse({
        "outcome": "unavailable", "error": text, "refusal_text": text, "datasets": {}, "title": "",
        "source": "integration",
        "lang": 'root = Stack([n])\nn = NoteCard("' + text.replace("\\", " ").replace('"', "'") + '", "refusal")\n',
    })


@require_POST
def ask(request):
    body = _body(request)
    # Admission is keyed by the viewer, so the scope read happens before the lock.
    # A failed scope read stays the named unavailable answer.
    rejection, keys, _, _ = _ask_shape(body)
    if rejection is not None:
        return rejection
    try:
        scope = scope_for(request.user)
    except Http404:
        raise
    except Exception as exc:
        return _source_unavailable(keys, exc)
    if not scope.owner_sub:
        return _ask(request, body, scope)
    # The composer is a context, while a steer targets a specific signed board.
    binding = body.get("steer")
    key = "composer"
    if isinstance(binding, dict):
        try:
            key = (_owned_pin(scope.owner_sub, binding["pin"]).spec_key if "pin" in binding
                   else _board_identity(_answer(binding, scope.owner_sub)["spec"]))
        except Http404:
            pass
    with admission(scope.owner_sub, key) as acquired:
        if not acquired:
            return JsonResponse({"state": "running"}, status=202)
        if body.get("status_only") is True:
            return JsonResponse({"state": "idle"})
        return _ask(request, body, scope)


def _ask(request, body, scope):
    started = perf_counter()
    rejection, keys, has_source, selected = _ask_shape(body)
    if rejection is not None:
        return rejection
    question = body.get("question")
    try:
        pin = templates.current_by_label(question)
        label_frame = templates.frame_for(request.user, pin.template_key) if pin is not None else None
        template, explicit = (label_frame, False) if label_frame else _applied_template(request, body)
        if template is None and has_source and not selected:
            return JsonResponse({"error": "Choose a data source to ask about."}, status=400)
        if template:
            keys = template["spec"]["keys"]
        amendment = body.get("amendment", "") if isinstance(body.get("amendment"), str) else ""
        previous = body.get("previous", "") if isinstance(body.get("previous"), str) else ""
        # A template is already a structure, and an amendment changes the compile.
        # Neither is served from, or written into, the plain-question snapshot.
        plain = template is None and not amendment.strip() and not previous.strip()
        cacheable = plain and has_source and scope.owner_sub
        plan_key = query_snapshot.plan_key(question, selected) if cacheable else None
        query_history.record(scope, keys if template else selected, question)
        if not has_source and not template:
            return JsonResponse({"error": "Choose a data source to ask about."}, status=400)
        binding = body.get("steer")
        if label_frame is None and isinstance(binding, dict) and scope.owner_sub:
            changed = _steer(scope, question, binding, selected if has_source else keys)
            if changed is not None:
                return changed
        version = query_snapshot.schema_version(selected, scope) if plan_key else None
        stored = query_snapshot.find(scope.owner_sub, plan_key, version) if version else None
        # On a hit the token and the board identity stay the stored artifact, including
        # the key order it was compiled with, rather than the order of this request.
        generated = None
        if stored is not None:
            with read_budget() as budget:
                generated = query_snapshot.execute(stored, scope)
            generated.budget_degraded = budget.degraded
        if generated is None or (not generated.budget_degraded and not query_snapshot.has_rows(generated)):
            stored = None
            generated = integrations.generate(
                question, keys, scope, policy=smart_board.generation_policy(request.user),
                correction=amendment, previous=previous, template=template, explicit=explicit, budgeted=True,
            )
        replayed = None
        if version and generated.ok and generated.queries:
            replayed = stored if stored is not None else query_snapshot.spec_of(keys, generated)
            if stored is None and query_snapshot.has_rows(generated):
                query_snapshot.keep(scope.owner_sub, plan_key, version, replayed)
        payload = integrations.payload(generated, scope)
        if generated.ok and scope.owner_sub:
            spec = replayed if replayed is not None else {
                "keys": keys, "queries": [query.describe() for query in generated.queries],
                "lang": generated.lang, "summary": generated.summary,
            }
            if not generated.budget_degraded:
                saved, layout = boards.board_state(scope.owner_sub, _board_identity(spec))
                if payload.get("shape") == "board" and (saved or layout):
                    with read_budget():
                        _, state, _ = _render(spec, scope, params=saved, layout=layout)
                    payload = {**state, "usage": payload.get("usage", {})}
            payload["feedback_token"] = answer_token(
                scope, spec, question, body.get("interaction"), from_cache=stored is not None,
            )
            payload["pin"] = _offer(scope.owner_sub, spec, from_cache=stored is not None)
        model = (generated.usage or {}).get("model")
        if stored is not None and generated.ok:
            payload["provenance"] = f"served in {perf_counter() - started:.1f}s from cache"
        elif model:
            label = next((item.label for item in model_registry.registered_specs() if item.id == model), model)
            payload["provenance"] = f"served in {perf_counter() - started:.1f}s by {label}"
    except QueryBudgetExceeded:
        return _timed_out()
    except Http404:
        raise
    except Exception as exc:
        return _source_unavailable(keys, exc)
    return JsonResponse(payload)


@require_POST
def rerun(request):
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to use a view's controls."}, status=403)
    if request.headers.get("HX-Request") == "true" and request.content_type == "application/x-www-form-urlencoded":
        body = {**_body(request, encoded=request.POST.get("payload", "")), "refresh": True}
    else:
        body = _body(request)
    saved_pin = _owned_pin(scope.owner_sub, body["pin"]) if "pin" in body else None
    spec = saved_pin.spec if saved_pin else _answer(body, scope.owner_sub)["spec"]
    key = saved_pin.spec_key if saved_pin else _board_identity(spec)
    with admission(scope.owner_sub, key) as acquired:
        if not acquired:
            return JsonResponse({"state": "running"}, status=202)
        if body.get("status_only") is True:
            return JsonResponse({"state": "idle"})
        return _run_board(request, body, scope, spec, key)


def _run_board(request, body, scope, spec, key):
    saved, layout = boards.board_state(scope.owner_sub, key)
    try:
        with read_budget():
            result, payload, accepted = _render(
                spec, scope, params=body.get("params", saved), layout=layout,
                board="pin" in body or body.get("board") is True,
            )
    except QueryBudgetExceeded:
        return _timed_out()
    if result.integration is None:
        raise Http404
    if not result.ok:
        return JsonResponse({"error": result.refusal, "state": "refused"}, status=400)
    if payload.get("shape") == "board" and "params" in body and body.get("refresh") is not True:
        boards.save_board_state(scope.owner_sub, key, accepted, layout)
    response = JsonResponse(payload)
    response.headers["X-ABOS-Section-Scope"] = console.section_scope(request)
    return response


def _timed_out():
    return JsonResponse({"state": "timed_out", "error": "The query reached its time limit."}, status=504)


@require_POST
def clear_board(request):
    sub = scope_for(request.user).owner_sub
    if not sub:
        raise Http404
    binding = _body(request)
    if "pin" in binding:
        key = _owned_pin(sub, binding["pin"]).spec_key
    else:
        key = _board_identity(_answer(binding, sub)["spec"])
    boards.save_board_state(sub, key, {}, [])
    return JsonResponse({"cleared": True})


def _applied_template(request, body):
    """The template constraining this ask, and whether the viewer's ask outranks it.

    No `template` in the body leaves both empty, so generation is the path it was before templates.
    A template the viewer may not load is a 404, raised here as Http404.
    """
    named = body.get("template")
    if not isinstance(named, str) or not named:
        return None, False
    frame = templates.frame_for(request.user, named)
    if frame is None:
        raise Http404
    # A named Lang profile stays exact. The ask does not replace it, on either toggle.
    explicit = body.get("override") is True
    return frame, explicit


def _answer_key(token):
    material = {"interaction": token.get("interaction"), "spec": token.get("spec"), "question": token.get("question")}
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def _lock_answer_vote(owner_sub, answer_key, *, create):
    """The viewer's row for this answer, locked for the event append.

    Two first votes can both see no row. The insert that loses `one_vote_per_user_per_answer` rolls back to the
    savepoint and locks the row the other vote stored, and the event is appended there.
    """

    def locked():
        return (
            AnswerVote.objects.select_for_update()
            .filter(owner_sub=owner_sub, answer_key=answer_key)
            .first()
        )

    row = locked()
    if row is not None or not create:
        return row
    alias = router.db_for_write(AnswerVote)
    try:
        with transaction.atomic(using=alias):
            return AnswerVote.objects.create(owner_sub=owner_sub, answer_key=answer_key)
    except IntegrityError:
        row = locked()
        if row is None:
            raise
        return row


def _with_stored_vote(row, history):
    """A vote stored before `history` existed is revision 1. Copy it in before the next event.

    The export reports that vote as revision 1 while the trail is empty. The sweep keeps the highest revision per
    record, so the next change has to export as a higher revision and still carry the original vote.
    """
    if row.vote not in ("up", "down"):
        return history
    if any(isinstance(entry, dict) and entry.get("kind") == "vote" for entry in history):
        return history
    moment = row.changed_at or row.updated_at
    if moment is None:
        return history
    return [{"kind": "vote", "from": "", "vote": row.vote, "at": feedback_export._stamp(moment)}, *history]


def _event_moment(history, row):
    """The time of this revision, strictly after the export watermark.

    The caller holds the row lock, including after a conflicting insert retries.
    The export cursor is the newest event time. A stamp taken before the lock can
    sit behind a revision that already committed, and a pull after that cursor
    misses this one. A clock behind the stored revision still moves by one
    microsecond, which Postgres orders later.
    """
    moment = timezone.now()
    stored = [row.changed_at] if row.changed_at is not None else []
    for entry in history:
        if not isinstance(entry, dict) or entry.get("kind") not in feedback_export.EVENT_KINDS:
            continue
        stamped = feedback_export._aware(entry.get("at"))
        if stamped is not None:
            stored.append(stamped)
    if stored:
        watermark = max(stored)
        if moment <= watermark:
            moment = watermark + timedelta(microseconds=1)
    return moment


@require_POST
def vote(request):
    """Record, change, withdraw, or read back this viewer's vote on one answer.

    A thumbs-down may carry a miss explanation (categories and words). An explanation sent on its own
    is not a vote. Under the row lock it is written only while that downvote still applies, so a thumb
    that landed first is not set back to down. Withdrawing keeps the row so the export still has the
    trail. Anonymous capture is not this path: a viewer with no owner is refused, and the route itself
    requires a signed-in entry.
    """
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to vote on an answer."}, status=403)
    body = _body(request)
    token = _answer(body, scope.owner_sub)
    key = _answer_key(token)
    # Send posts categories and words with no vote. A body with neither is the read-back.
    explaining = "vote" not in body and ("categories" in body or "text" in body)
    if "vote" not in body and not explaining:
        stored = AnswerVote.objects.filter(owner_sub=scope.owner_sub, answer_key=key).values_list("vote", flat=True).first() or ""
        return JsonResponse({"vote": stored})
    try:
        categories = feedback_export.clean_categories(body.get("categories"))
        explanation = feedback_export.clean_explanation(body.get("text", ""))
    except feedback_export.ExportRequestError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    if explaining:
        if not categories and not explanation:
            return JsonResponse({"error": "Choose a category or write a few words, or skip."}, status=400)
        choice = None
    else:
        choice = body.get("vote")
        if choice not in ("up", "down", ""):
            return JsonResponse({"error": "A vote is up, down, or withdrawn."}, status=400)
        if (categories or explanation) and choice != "down":
            return JsonResponse({"error": "Only a thumbs-down carries an explanation."}, status=400)
    alias = router.db_for_write(AnswerVote)
    with transaction.atomic(using=alias):
        row = _lock_answer_vote(scope.owner_sub, key, create=choice in ("up", "down"))
        if row is None:
            return JsonResponse({"vote": ""})
        # The thumb request can take this lock first. Applying the explanation then would
        # vote down again after an upvote or a withdrawal the browser already showed.
        if explaining and row.vote != "down":
            stored = row.vote
        else:
            if not row.interaction:
                row.interaction = str(token.get("interaction") or "")
            history = list(row.history) if isinstance(row.history, list) else []
            changed = (not explaining) and choice != row.vote
            if changed or categories or explanation:
                history = _with_stored_vote(row, history)
                moment = _event_moment(history, row)
                stamp = feedback_export._stamp(moment)
                if not row.binding:
                    row.binding = feedback_export.binding_from_token(token, served_at=moment)
                if changed:
                    history.append({"kind": "vote", "from": row.vote, "vote": choice, "at": stamp})
                    row.vote = choice
                if categories or explanation:
                    history.append({
                        "kind": "explanation", "vote": "down", "categories": categories, "text": explanation, "at": stamp,
                    })
                    row.categories = categories
                    row.explanation = explanation
                row.history = history
                row.changed_at = moment
                row.save()
            stored = row.vote
    return JsonResponse({"vote": stored})


def _answer(body, sub):
    try:
        token = signing.loads(body.get("answer", ""), salt=SALT, max_age=3600)
    except (signing.BadSignature, TypeError, AttributeError):
        raise Http404 from None
    if token["sub"] != sub or token["interaction"] != body.get("interaction"):
        raise Http404
    return token


def _owned_pin(sub, pk, *, lock=False):
    pins = Pin.objects.select_for_update() if lock else Pin.objects
    try:
        found = pins.filter(pk=pk, owner_sub=sub, kind=Pin.INTEGRATION).first() if sub else None
    except (TypeError, ValueError, OverflowError):
        found = None
    if found is None:
        raise Http404
    return found


def answer_token(scope, spec, question, interaction=None, *, from_cache=False):
    return signing.dumps({
        "sub": scope.owner_sub, "interaction": interaction, "spec": spec, "question": question, "from_cache": from_cache,
    }, salt=SALT, compress=True)


def _offer(sub, spec, *, from_cache=False):
    pk = Pin.objects.filter(owner_sub=sub, spec_key=_board_identity(spec)).values_list("pk", flat=True).first()
    if pk is None:
        try:
            templates.pin_spec(spec, from_cache=from_cache)
        except templates.TemplateError:
            return {"pinnable": False, "id": None}
    return {"pinnable": True, "id": pk}


def shelf(sub, user=None):
    """The viewer's own saved views, then system boards assigned to an audience they belong to."""
    rows = []
    if sub:
        rows.extend(
            {"id": pin.pk, "title": pin.title, "kind": pin.kind, "state": "ready", "sources": pin.sources, "removable": True}
            for pin in Pin.objects.filter(owner_sub=sub, kind=Pin.INTEGRATION)
        )
    if user is not None and getattr(user, "is_authenticated", False):
        from . import dashboard_templates as templates
        for item in templates.library(user):
            rows.append({
                "id": item["id"], "title": item["title"], "kind": "system", "system": True, "label": "System",
                "state": item["state"], "sources": item["sources"], "removable": False,
                "load_label": item.get("load_label") or "Load this template",
            })
    return rows


@require_POST
def pin_create(request):
    scope = scope_for(request.user)
    if not scope.owner_sub:
        return JsonResponse({"error": "Sign in to pin a view."}, status=403)
    token = _answer(_body(request), scope.owner_sub)
    spec = token["spec"]
    try:
        pinned_spec = templates.pin_spec(spec, from_cache=token.get("from_cache", False))
    except templates.TemplateError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)
    checked = integrations.reopen(
        pinned_spec["keys"], pinned_spec["queries"], pinned_spec["lang"], pinned_spec["summary"], scope, execute=False,
    )
    if not checked.ok:
        raise Http404
    title = token["question"][:120]
    pin, created = Pin.objects.get_or_create(owner_sub=scope.owner_sub, spec_key=_board_identity(spec), defaults={
        "title": title, "question": token["question"], "lang": spec["lang"], "kind": Pin.INTEGRATION,
        "spec": pinned_spec, "sources": pinned_spec["keys"], "binding": templates.EXACT,
        "claimed": False,
    })
    return JsonResponse({
        "pin": {"id": pin.pk, "title": pin.title, "kind": pin.kind},
        "created": created, "pins": shelf(scope.owner_sub, request.user),
    }, status=201 if created else 200)


def render_pin(saved, scope):
    params, layout = boards.board_state(scope.owner_sub, saved.spec_key)
    generation, payload, _ = _render(saved.spec, scope, params=params, layout=layout, board=True)
    return generation, payload


@require_safe
def pin(request, pk):
    scope = scope_for(request.user)
    saved = _owned_pin(scope.owner_sub, pk)
    generation, payload = render_pin(saved, scope)
    if generation.integration is None:
        raise Http404
    if not generation.ok:
        return JsonResponse({"error": generation.refusal, "state": "refused"}, status=410)
    return JsonResponse({
        **payload, "source": "pin", "sources": saved.spec["keys"],
        "title": saved.title, "pin": {"pinnable": True, "id": pk},
    })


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
    return JsonResponse({"renamed": pk, "pins": shelf(sub, request.user)})


@require_POST
def pin_remove(request, pk):
    sub = scope_for(request.user).owner_sub
    undo = _body(request).get("undo")
    removals = request.session.get("pin_removals", {})
    if undo:
        saved = removals.get(str(pk))
        if not saved or saved["token"] != undo or saved["snapshot"]["owner_sub"] != sub:
            raise Http404
        snapshot = saved["snapshot"]
        if timezone.now() - datetime.fromisoformat(saved["at"]) > timedelta(minutes=5):
            raise Http404
        created_at = snapshot["created_at"]
        fields = {key: value for key, value in snapshot.items() if key != "created_at"}
        try:
            with transaction.atomic(using=router.db_for_write(Pin)):
                restored = Pin.objects.create(**fields)
                Pin.objects.filter(pk=restored.pk).update(created_at=created_at)
        except IntegrityError:
            return JsonResponse({"error": "That pin already exists."}, status=409)
        del removals[str(pk)]
        request.session["pin_removals"] = removals
        return JsonResponse({"restored": pk, "pins": shelf(sub, request.user)})
    with transaction.atomic(using=router.db_for_write(Pin)):
        saved = _owned_pin(sub, pk, lock=True)
        snapshot = {field.attname: getattr(saved, field.attname) for field in Pin._meta.concrete_fields}
        snapshot["created_at"] = saved.created_at.isoformat()
        title = saved.title
        saved.delete()
    sharing.revoke_removed_pins(request.user, [pk])
    token = token_urlsafe(16)
    removals[str(pk)] = {"token": token, "snapshot": snapshot, "at": timezone.now().isoformat()}
    request.session["pin_removals"] = dict(list(removals.items())[-10:])
    return JsonResponse({"removed": pk, "title": title, "undo": token, "pins": shelf(sub, request.user)})



def _steer(scope, question, binding, selected):
    try:
        saved_pin = _owned_pin(scope.owner_sub, binding["pin"]) if "pin" in binding else None
        spec = saved_pin.spec if saved_pin else _answer(binding, scope.owner_sub)["spec"]
    except Http404:
        return None
    board_keys = spec["keys"]
    if isinstance(board_keys, str):
        board_keys = [board_keys]
    if set(selected or []) != set(board_keys or []):
        return None
    key = saved_pin.spec_key if saved_pin else _board_identity(spec)
    params, layout = boards.board_state(scope.owner_sub, key)
    result = integrations.steer(question, spec["keys"], spec["queries"], spec["lang"], spec["summary"], params, layout, scope)
    if result.status == "not_for_board":
        return None
    reply = {"status": result.status, "reply": result.reply, "changes": result.changes}
    if result.status != "steered":
        return JsonResponse({"steer": reply})
    boards.save_board_state(scope.owner_sub, key, result.accepted, result.layout)
    payload = integrations.payload(result.generation, scope)
    payload["controls"] = {**payload.get("controls", {}), "params": result.accepted}
    return JsonResponse({**payload, "steer": reply})
