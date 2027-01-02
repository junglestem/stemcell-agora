"""One generation: question + the chosen integration -> a validated, rendered-ready dashboard.

    1. the viewer must be allowed to read the integration (its domain) and the model must be configured;
    2. the model is given the schema and the question (no tools, no data) and answers with queries and a dashboard;
    3. the queries are checked against the schema and the dashboard against the queries' fields; a reply that fails is sent back once with the problems named;
    4. the queries run through the adapter's `read` over its staged facts, except an integration query whose explicit end asks for a day before the shared 12-month barrier: that one query is read from the source and is not staged. The rows, trimmed to the selected fields, go to the canvas with the schema's field metadata. Before they do, the
       rows are held to the declared shape contract (#362, WS1): a field the dashboard binds that the staged rows do not carry, or carry as the wrong type, is a broken visual, and the answer
       is refused plainly instead (`ShapeDrift`; the model is not asked again, since nothing it wrote is wrong).

Nothing is written at any step (no fact, no usage record, no cache). A source read does not stage what it polled. A generation is a pure read, so it can be repeated or abandoned freely."""
from __future__ import annotations

import copy
import json
import logging
from contextlib import nullcontext
from dataclasses import dataclass, field, replace

from ..query_protection import QueryBudgetExceeded, read_budget
from .. import composer_client as composer
from apps.core.services import utcnow

from ..scope import Scope
from ..share_payload import aggregate_demands, prepare_aggregates
from ..components import services as registry

from . import contract, prompt, query
from .. import integrations as services
from ..read_models.live import read as read_live
from .read_route import SOURCE, choose
from .schema import Entity

logger = logging.getLogger(__name__)

ATTEMPTS = 2  # the first reply, and one repair that names what was wrong
ASSISTED_OUTPUT_TOKENS = 8000  # headroom for reasoning and the visible board (#320)
MAX_QUESTION = 500
MAX_CORRECTION = 500


@dataclass
class Generation:
    integration: services.Integration | None = None  # the integration read; for a question over several (#285) the first selected, with all of them in `integrations`
    integrations: list[services.Integration] = field(default_factory=list)  # the selection the answer was made over (one entry for the single-integration path)
    needs_selection: list[services.Integration] = field(default_factory=list)  # integrations the question points at that are not selected: named in the refusal, never read
    ok: bool = False
    refusal: str = ""  # plain words for the viewer when not ok
    lang: str = ""
    summary: str = ""  # the model's one-sentence reading; shown beside the validated structure, never in place of it
    queries: list[query.Query] = field(default_factory=list)
    datasets: dict = field(default_factory=dict)  # query id -> its staged rows; after a pick in a widget (#362, WS9) also "<query id>|<field>": that query with the pick left off, which the picking widget reads so it keeps showing every choice
    options: dict = field(default_factory=dict)  # {query id: {field: [values]}}: the choices of the view's equality filters (a SelectFilter), read from the same snapshot as the datasets (#362, WS9)
    layout: list = field(default_factory=list)  # the viewer's layout edits (#362, WS10) this board was drawn with: ops over the saved board's Lang, in order
    layout_words: list = field(default_factory=list)  # the same edits as sentences a person reads back ("Removed “By visibility”")
    layout_note: str = ""  # why the viewer's saved layout could not be applied (the board is then drawn as it was saved), in words
    usage: dict = field(default_factory=dict)
    graduated: bool = False  # the dashboard is the BOARD form of the Stack the view was saved as (#362, WS11): the saved Lang is untouched, the board is derived when it is opened
    outcome: str = ""  # unsupported or unavailable on a refusal; a successful read's outcome is derived in payload
    budget_degraded: bool = False
    assist_applied: bool = False  # this board came from an assisted ask; a literal ask, a Lang profile, or a failed assisted ask stays false


def refuse(integration, text: str, **more) -> Generation:
    more.setdefault("outcome", "unsupported")
    return Generation(integration=integration, refusal=text, **more)


def _selected(key, scope: Scope) -> list[services.Integration] | None:
    """The integrations a question is scoped to, in the order given and without repeats, or None when any of them is unknown or not the viewer's (the same answer either way). `key` is one
    integration's key or a list of them (#285); the selection is exactly what the viewer switched on, and nothing here adds to it."""
    keys = [key] if isinstance(key, str) else list(key) if isinstance(key, (list, tuple)) else []
    found, seen = [], set()
    for k in keys:
        integration = services.get(k) if isinstance(k, str) else None
        if integration is None or not services.readable(integration, scope):
            return None
        if k not in seen:
            seen.add(k)
            found.append(integration)
    return services.connection_labels(found, scope) if found else None


def _over_cap(selected: list) -> bool:
    cap = services.selection_cap()
    return bool(cap) and len(selected) > cap


def _note_usage(usage: dict, completion) -> None:
    """Add one completion to this generation's own usage."""
    reported = completion.cost_usd
    known = usage["cost_known"] and isinstance(reported, (int, float)) and not isinstance(reported, bool)
    usage["calls"] += 1
    usage["tokens_in"] += completion.tokens_in
    usage["tokens_out"] += completion.tokens_out
    usage["model"] = completion.model
    if known:
        usage["cost"] = float(usage["cost"]) + float(reported)
    else:
        usage["cost"] = None
        usage["cost_known"] = False


def _ref(i: services.Integration) -> dict:
    """How an answer names a source: its key and friendly name, and (#321) `kind` when it is an uploaded document, so a label can say whose data a part is (a file, not an adapter's feed)."""
    return {"key": i.key, "display_name": i.display_name, **({"kind": i.kind} if i.kind != services.INTEGRATION else {})}


def _many(integration) -> list[services.Integration]:
    return list(integration) if isinstance(integration, (list, tuple)) else [integration]


def _object(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _entity(integration, q: query.Query) -> Entity:
    """The entity a query reads: in the one integration's schema, or (several selected) in the schema of the integration the query names."""
    chosen = {i.key: i for i in _many(integration)}[q.integration] if q.integration else _many(integration)[0]
    return chosen.schema.entity(q.entity)


def _columns(queries: list[query.Query], integration) -> dict[str, dict[str, str]]:
    """Per query id, {field: type} for the fields it selects: the only fields the dashboard may name from it."""
    out = {}
    for q in queries:
        entity = _entity(integration, q)
        out[q.id] = {name: entity.field(name).type for name in q.select}
    return out


def _check(reply: dict, integration, scope: Scope, *, compose: bool = True, allow_trailing_evidence: bool = False) -> tuple[list[query.Query], str, list[str]]:
    """(queries, lang, problems) for one model reply. Nothing runs here: it is only checked. `integration` is the one integration, or the list of the selected ones (#285: each query then
    names its integration and is checked against that one's schema). `compose` holds the dashboard to the composition rules (#253): on for a model's reply, off for a stored one.
    `allow_trailing_evidence` is an assisted ask: a chart appended after the requested records is kept, so the repair does not move it in front of them."""
    selected = _many(integration)
    try:
        queries = query.parse(reply.get("queries"), {i.key: i.schema for i in selected} if isinstance(integration, (list, tuple)) else integration.schema,
                              **({"max_queries": query.MULTI_MAX_QUERIES} if isinstance(integration, (list, tuple)) else {}))
    except query.QueryError as exc:
        return [], "", exc.problems
    lang = reply.get("lang")
    if not isinstance(lang, str) or not lang.strip():
        return queries, "", ["`lang` must be the dashboard as OpenUI Lang"]
    result = registry.validate(
        lang.strip() + "\n", scope=scope, surface="integration", datasets=_columns(queries, integration), compose=compose,
        row_limits={q.id: q.limit for q in queries}, allow_trailing_evidence=allow_trailing_evidence,
    )
    return queries, lang.strip() + "\n", [f"dashboard: {e}" for e in result.errors]


def _fields_of(entity: Entity, names) -> list[dict]:
    return [
        {"name": n, "type": entity.field(n).type, "description": entity.field(n).description, **({"values": list(entity.field(n).values)} if entity.field(n).values else {})}
        for n in names
    ]


def _failed_dataset(q: query.Query, owner: services.Integration, entity: Entity, cause: str) -> dict:
    """One dataset whose read or filter raised. The other datasets of the answer still run."""
    return {
        **({"integration": _ref(owner)} if q.integration else {}),
        "entity": q.entity,
        "fields": _fields_of(entity, q.select),
        "currency_field": "",
        "rows": [], "total": 0, "truncated": False,
        "source": {
            "ref": f"{owner.key}.{q.entity}", "system": owner.key, "mode": "polled",
            "state": "unavailable", "outcome": "unavailable", "error": cause,
        },
    }


def _execute(queries: list[query.Query], integration, scope: Scope, reads: dict | None = None, *, lang: str = "") -> dict:
    """Run validated queries. An integration query whose explicit end asks for a day before the barrier is read from the source. Every other query reads staged rows.

    A read or a filter that raises is that dataset unavailable, with the exception's class and not its message. ShapeDrift still refuses the whole answer: the declared shape is wrong."""
    reads = {} if reads is None else reads
    datasets = {}
    aggregates = aggregate_demands(lang)
    by_key = {i.key: i for i in _many(integration)}
    for q in queries:
        entity: Entity = _entity(integration, q)
        owner = by_key[q.integration] if q.integration else _many(integration)[0]
        # Currency travels with selected amounts, including through projected reads.
        currency = entity.currency_field if any(entity.field(n).type == "decimal" for n in q.select) else ""
        carried = replace(q, select=(*q.select, currency)) if currency and currency not in q.select else q
        reductions = aggregates.get(q.id)
        if reductions:
            carried = replace(carried, limit=None)
        now = utcnow()
        route_source = owner.kind == services.INTEGRATION and choose(carried, entity, now=now) == SOURCE
        read_key = (owner.key, q.entity)
        if owner.read_query or route_source:
            compiled = carried.compiled()
            del compiled["id"]
            read_key += (json.dumps(compiled, sort_keys=True),)
        if read_key not in reads:
            try:
                if route_source:
                    reads[read_key] = read_live(owner, carried, entity, scope, now=now)
                else:
                    reads[read_key] = owner.read_query(carried, scope) if owner.read_query else owner.read(q.entity, scope)
            except contract.ShapeDrift:
                raise
            except Exception as exc:
                logger.exception("integrations: read failed for %s.%s", owner.key, q.entity)
                reads[read_key] = exc
        read = reads[read_key]
        if isinstance(read, Exception):
            datasets[q.id] = _failed_dataset(q, owner, entity, f"{owner.display_name} could not be read ({type(read).__name__}).")
            if isinstance(read, QueryBudgetExceeded):
                read.degraded = True
            continue
        bad = contract.bound_problems(entity, read.rows, carried.select)  # the replay on real data: what is staged must be what the visual binds
        if bad:
            raise contract.ShapeDrift([f"{owner.display_name}: {p}" for p in bad])
        try:
            rows, total = (query.run(carried, entity, read.rows) if read.total is None
                           else (read.rows, read.total))
        except contract.ShapeDrift:
            raise
        except Exception as exc:
            logger.exception("integrations: query failed for %s.%s", owner.key, q.entity)
            datasets[q.id] = _failed_dataset(q, owner, entity, f"{owner.display_name} could not be read ({type(exc).__name__}).")
            continue
        source = read.source or {}
        if reductions and (total > len(rows) or source.get("partial") or source.get("outcome") == "stated"):
            reason = source.get("statement") or "The complete population could not be read."
            datasets[q.id] = _failed_dataset(q, owner, entity, reason)
            continue
        datasets[q.id] = {
            **({"integration": _ref(owner)} if q.integration else {}),  # a question over several sources: each part says whose data it is
            "entity": q.entity,
            "fields": _fields_of(entity, q.select),
            "currency_field": currency,
            "rows": rows[:q.limit], "total": total,
            "truncated": total > min(len(rows), q.limit), "source": read.source,
        }
        if reductions:
            datasets[q.id].update(prepare_aggregates({**datasets[q.id], "rows": rows}, reductions))
    return datasets


@dataclass(frozen=True)
class Frame:
    """Which layer supplies the form of a generation (#294, #310).

    A Lang profile (`template`) is exact. A prompt profile (`policy`) is one generation:
    the ask, the fixed divider, then the policy. No profile is the literal board.
    """

    source: str
    lang: str | None = None
    directive: str = ""  # the generation-policy block for a literal or assisted ask


def _directive(policy: str | None, question: str) -> str:
    """Smart Board off is the literal policy alone. On, the ask, the fixed divider, and the policy."""
    if not policy:
        return prompt.LITERAL_POLICY
    return prompt.assisted(question, policy)


def generation_frame(*, question: str, template: dict | None, policy: str | None, explicit: bool = False) -> Frame:
    """Lang stays exact under either toggle. An explicit ask does not rewrite it.

    A prompt assists in the same generation as a literal ask. The policy block states the
    question, then the fixed divider, then the Smart Board policy. No prompt is literal."""
    del explicit
    asked = question.strip()[:MAX_QUESTION]
    lang_source = template.get("lang") if isinstance(template, dict) else None
    if isinstance(lang_source, str) and lang_source.strip():
        return Frame("template", lang_source)
    if policy:
        return Frame("assist", directive=_directive(policy, asked))
    return Frame("literal", directive=_directive(None, asked))


def _apply_template(template: dict, scope: Scope) -> Generation:
    """Fill data inside the template's layout. The model is not called, and the layout is the template's lang."""
    spec = template.get("spec") if isinstance(template, dict) else None
    lang = template.get("lang") if isinstance(template, dict) else ""
    if not isinstance(spec, dict) or not isinstance(lang, str) or not lang.strip():
        return refuse(None, "That template has no layout to apply.", outcome="unavailable")
    keys = spec.get("keys") or []
    if not keys:
        return refuse(None, "Choose a dataset for this template.")
    result = reopen(keys, spec.get("queries") or [], lang, spec.get("summary") or "", scope, execute=True, board=False)
    if result.ok:
        result.lang = lang if lang.endswith("\n") else lang.rstrip() + "\n"
    return result


def generate(question: str, key, scope: Scope, *, correction: str = "", previous: str = "", policy: str | None = None, template: dict | None = None, explicit: bool = False, budgeted: bool = False) -> Generation:
    """`key` is the one integration's key, or the list of keys the viewer has selected (#285). One key is the single-integration path exactly as it always was; two or more answer across
    all of them, each query naming the integration it reads. A failure while reading is a source-unavailable answer, not an uncaught error.

    A Lang `template` is drawn exactly, and the toggle does not rewrite it. A prompt `policy` is the same
    single run as a literal ask: the prompt states the question, the fixed divider, then the policy.
    The board is registry-validated in that run. `explicit` does not replace a Lang profile."""
    try:
        frame = generation_frame(question=question, template=template, policy=policy, explicit=explicit)
        if frame.source == "template":
            with read_budget() if budgeted else nullcontext() as budget:
                generated = _apply_template(template, scope)
            generated.budget_degraded = budget is not None and budget.degraded
            return generated
        return _generate(question, key, scope, correction=correction, previous=previous, directive=frame.directive, assisted=frame.source == "assist", budgeted=budgeted)
    except QueryBudgetExceeded:
        raise
    except Exception as exc:
        logger.exception("integrations: ask failed")
        return refuse(None, f"The source could not be read ({type(exc).__name__}).", outcome="unavailable")


def _net_board(integration, question: str) -> tuple[list[dict], str] | None:
    """Recognize a standalone catalog metric without overriding filters or compound asks."""
    if integration.net_metric is None:
        return None
    title, alias, entity, measure = integration.net_metric
    asked = " ".join(question.casefold().rstrip("?! .").split())
    name = title.casefold()
    if asked not in {name, f"show {name}", f"show me {name}", f"what is {name}"}:
        return None
    spec = {
        "id": alias,
        "entity": entity,
        "select": [measure, "currency"],
        "where": [{"field": measure, "op": "not_null"}],
        "limit": query.MAX_LIMIT,
    }
    lang = (
        'root = Dashboard([section])\n'
        f'section = Section("{title}", [kpis])\n'
        'kpis = Kpis([tile])\n'
        f'tile = Kpi("{title}", "{alias}", "sum", "{measure}")\n'
    )
    return [spec], lang


def _generate(question: str, key, scope: Scope, *, correction: str = "", previous: str = "", directive: str | None = None, assisted: bool = False, budgeted: bool = False) -> Generation:
    selected = _selected(key, scope)
    if selected is None:
        # The same answer whether it does not exist or is not the viewer's: a viewer cannot learn what is registered outside their scope.
        return refuse(None, "That integration is not available to you.", outcome="unavailable")
    if _over_cap(selected):
        cap = services.selection_cap()
        return refuse(selected[0], f"At most {cap} data source{'s' if cap != 1 else ''} can be selected for a question; turn the others off in the data source panel.", integrations=selected)
    many = len(selected) > 1
    integration = selected[0]
    label = " + ".join(i.display_name for i in selected)
    question = question.strip()[:MAX_QUESTION]
    if not question:
        return refuse(integration, "Ask a question about " + ("these integrations' data." if many else "this integration's data."), integrations=selected)
    if not (many or correction.strip() or previous.strip()):
        net = _net_board(integration, question)
        if net is not None:
            queries, lang = net
            with read_budget() if budgeted else nullcontext() as budget:
                result = reopen(integration.key, queries, lang, "", scope)
            result.budget_degraded = budget is not None and budget.degraded
            return result
    model = composer.model_for_integration(None if many else integration.key)
    if not composer.configured(model):
        return refuse(integration, "The composer is not configured on this deployment, so a dashboard cannot be generated.", integrations=selected, outcome="unavailable")
    manifest = registry.manifest_for(scope, surface="integration")
    if many:
        others = [i for i in services.catalog(scope, dynamic=True) if i.key not in {s.key for s in selected}]
        system = prompt.system_multi(selected, others, manifest, today=utcnow().date(), max_queries=query.MULTI_MAX_QUERIES, assisted=assisted)
    else:
        system = prompt.system(integration.display_name, integration.schema, manifest, today=utcnow().date(), sample=integration.sample, assisted=assisted)
    block = prompt.LITERAL_POLICY if directive is None else directive
    messages = [
        {"role": "system", "content": f"{system}\n\n## Generation policy\n{block}"},
        {"role": "user", "content": prompt.user(question, correction=correction.strip()[:MAX_CORRECTION], previous=previous.strip()[:MAX_CORRECTION])},
    ]
    usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "model": None, "cost": 0.0, "cost_known": True}
    problems: list[str] = []
    attempts = 0
    output_retry = assisted
    completion_options = {"max_tokens": ASSISTED_OUTPUT_TOKENS} if assisted else {}
    while attempts < ATTEMPTS:
        try:
            completion = composer.complete(messages, model=model, **completion_options)  # no tools are offered: the model can only answer in text
        except composer.ProviderError as exc:
            logger.warning("integrations: the model provider did not answer (%s, %s)", exc.detail, exc.cause)
            return refuse(integration, "The model did not answer. Try again shortly.", usage=usage, integrations=selected, outcome="unavailable")
        _note_usage(usage, completion)
        reply = _object(completion.text)
        if assisted:
            incomplete = reply is None and (
                not completion.text.strip() or completion.finish_reason == "length"
                or completion.tokens_out >= ASSISTED_OUTPUT_TOKENS
            )
            log = logger.warning if incomplete else logger.info
            log(
                "integrations: assisted completion %s call=%d finish_reason=%s reply_chars=%d tokens_out=%d incomplete=%s",
                [i.key for i in selected], usage["calls"], completion.finish_reason, len(completion.text), completion.tokens_out, incomplete,
            )
            if incomplete:
                if output_retry:
                    output_retry = False
                    continue  # repeat the transcript without feeding back an incomplete reply
                return refuse(integration, "The model did not finish the dashboard. Try again shortly.",
                              usage=usage, integrations=selected, outcome="unavailable")
        attempts += 1
        if reply is None:
            problems = ["the reply was not a single JSON object"]
        elif many and isinstance(reply.get("needs_selection"), list):
            return _needs_selection(reply["needs_selection"], selected, scope, usage)
        elif isinstance(reply.get("cannot_answer"), str) and reply["cannot_answer"].strip():
            return refuse(integration, reply["cannot_answer"].strip()[:300], usage=usage, integrations=selected)
        else:
            queries, lang, problems = _check(reply, selected if many else integration, scope, allow_trailing_evidence=assisted)
            if not problems:
                queries = query.relativize(queries, selected if many else integration, utcnow().date(), question)
                try:
                    with read_budget() if budgeted else nullcontext() as budget:
                        datasets = _execute(queries, selected if many else integration, scope, lang=lang)
                except contract.ShapeDrift as exc:
                    return _drifted(exc, integration, selected, usage)
                return Generation(
                    integration=integration, integrations=selected, ok=True, lang=lang, queries=queries, usage=usage,
                    summary=str(reply.get("interpretation") or "").strip()[:300], datasets=datasets,
                    assist_applied=assisted, budget_degraded=budget is not None and budget.degraded,
                )
        messages += [{"role": "assistant", "content": completion.text}, {"role": "user", "content": prompt.repair(problems)}]
    logger.info("integrations: no valid dashboard for %s after %d tries: %s", [i.key for i in selected], ATTEMPTS, problems[:3])
    return refuse(integration, ("I could not build a dashboard from these integrations' schemas for that question. Try rephrasing it." if many
                                else "I could not build a dashboard from this integration's schema for that question. Try rephrasing it."), usage=usage, integrations=selected)


def _drifted(exc: contract.ShapeDrift, integration, selected: list[services.Integration], usage: dict | None = None) -> Generation:
    """The staged rows are not the shape the adapter declares (#362, WS1), so a visual drawn from them would be broken and is not rendered. Said plainly, and logged for whoever keeps the adapter:
    this is the data's fault, not the question's, so there is nothing to rephrase and the model is not asked again."""
    logger.error("integrations: staged rows do not match the declared shape of %s: %s", [i.key for i in selected], exc.problems[:5])
    names = _names([i.display_name for i in selected])
    return refuse(integration, f"The staged {names} data is not in the shape it declares, so I will not draw it from a visual that could be wrong. This is a problem with the data, not your question; it has been logged.",
                  usage=usage or {}, integrations=selected, outcome="unavailable")


def _needs_selection(raw: list, selected: list[services.Integration], scope: Scope, usage: dict) -> Generation:
    """The model says the question points at integrations that are not selected. They are NAMED, never read and never added to the selection: the person turns them on (the data source panel)
    and asks again. Only keys of integrations this viewer may read and has not selected count (the model cannot name what the viewer cannot see); none of those is a plain refusal."""
    chosen = {i.key for i in selected}
    named, seen = [], set()
    for k in raw:
        found = services.get(k) if isinstance(k, str) else None
        if found is not None and found.key not in chosen and found.key not in seen and services.readable(found, scope):
            seen.add(found.key)
            named.append(found)
    if not named:
        return refuse(selected[0], "I could not tell which data source that question is about. Try rephrasing it, or select the data source it needs.", usage=usage, integrations=selected)
    named = services.connection_labels(named, scope)
    names = _names([i.display_name for i in named])
    return refuse(
        selected[0], f"That question points at {names}, which {'is' if len(named) == 1 else 'are'} not selected. Select {'it' if len(named) == 1 else 'them'} in the data source panel, then ask again. Your selection is unchanged.",
        usage=usage, integrations=selected, needs_selection=named,
    )


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _as_board(lang: str, raw_queries, target, scope: Scope) -> tuple[str, bool]:
    """(the Lang to draw, whether it is the board form) for a saved view (#362, WS11: a pin becomes a board by default). A Stack the board library has a counterpart for in every part
    (`registry.graduate`) is drawn as a Dashboard; it must pass the checks a fresh board passes (the schema, the viewer's scope, the board rules), with the standard furniture of the
    board first and without it second, and when it does not the view keeps the shape it was saved with. A board is already a board: it is returned as it is."""
    queries, checked, problems = _check({"queries": raw_queries, "lang": lang}, target, scope, compose=False)
    if problems or registry.shape_of(checked) != "stack":
        return lang, False
    for columns in (_columns(queries, target), None):
        candidate = registry.graduate(checked, columns)
        if candidate is not None and not _check({"queries": raw_queries, "lang": candidate}, target, scope)[2]:
            return candidate, True
    return lang, False


def reopen(key, raw_queries, lang: str, summary: str, scope: Scope, *, execute: bool = True, reads: dict | None = None, board: bool = False) -> Generation:
    """A saved view (#229) opened again: the validated read-only queries and the dashboard it was saved with, checked against the schema NOW for THIS viewer, and (with `execute`) run over
    the current staged rows. No model is called and nothing is written: the same checks a fresh generation passes, so a view saved before the schema changed says it no longer resolves
    rather than rendering something the checks would refuse. `integration` is None when the viewer may not read it (it does not exist for them). `key` is one integration's key or, for a view
    saved from a question over several (#285), the list of them: the viewer must still be allowed to read every one."""
    selected = _selected(key, scope)
    if selected is None:
        return refuse(None, "That integration is not available to you.", outcome="unavailable")
    if _over_cap(selected):
        return refuse(selected[0], "This saved view spans more data sources than a question may be asked across now.", integrations=selected)
    target = selected if len(selected) > 1 else selected[0]
    graduated = False
    if board:
        lang, graduated = _as_board(lang, raw_queries, target, scope)  # `board`: draw it as a board where it can be (a pin opened, an answer expanded)
    queries, checked, problems = _check({"queries": raw_queries, "lang": lang}, target, scope, compose=False)  # a stored view is not a model's answer: a composition rule added later never breaks it (#362)
    if problems:
        return refuse(selected[0], "This saved view no longer passes the checks a fresh question does.", integrations=selected)
    try:
        datasets = _execute(queries, target, scope, reads, lang=checked) if execute else {}
    except contract.ShapeDrift as exc:
        return _drifted(exc, selected[0], selected)
    return Generation(integration=selected[0], integrations=selected, ok=True, lang=checked, queries=queries, summary=(summary or "").strip()[:300] if isinstance(summary, str) else "",
                      datasets=datasets, graduated=graduated)


def _laid_out(lang: str, layout, raw_queries, target, scope: Scope) -> tuple[str, list, str]:
    """(Lang, the ops applied, a problem in words) for the saved board with the viewer's layout edits (#362, WS10) applied. The edited board is held to the gate any board passes (the board rules,
    the queries' fields, the viewer's scope): a layout that fails it is not drawn, and the caller decides whether that is a refusal (a change being made) or a note (a saved layout the data has
    since outgrown, where the board is drawn as it was saved)."""
    if not layout or registry.shape_of(lang) != "board":  # layout edits are a board's: a Stack drawn as a Stack (the same view before it graduated) has none to replay
        return lang, [], ""
    edited = registry.layout.apply(lang, layout)
    if not edited.ok:
        return lang, [], "; ".join(edited.problems[:3])
    _, _, problems = _check({"queries": raw_queries, "lang": edited.lang}, target, scope)
    if problems:
        return lang, [], "; ".join(problems[:3])
    return edited.lang, list(layout), ""


def rerun(key, raw_queries, lang: str, summary: str, params, scope: Scope, *, layout=None, board: bool = False) -> tuple[Generation, dict]:
    """A saved view re-run with the viewer's control choices (#238). The binding (`raw_queries`, `lang`) is the saved view's and stays the one copy of the query: the choices are PARAMETERS of it.
    A table filter or a SelectFilter adds one equality condition, a period or a date range adds date conditions, a value picked in a widget (a bar, a slice, a ranking row) adds one equality
    condition on its category (#362, WS9): the condition lands on the query it names AND on every other query of the board over the same entity, so a choice narrows every widget, which is what
    cross-filtering is. The result goes through `reopen`, so it is a fresh composed answer: the conditions are checked against the schema's field types, the dashboard against the queries'
    selected fields and the viewer's scope, and the rows are the staged ones, each entity read ONCE for the whole result (one snapshot: the widgets, the pickers' choices and the picking widget's
    own view all come from that one read). With `board` a Stack is re-run in its board form (`_as_board`), whose controls are the board's; the saved view is untouched. No model call, no live source query, nothing written. Returns the generation and the parameters accepted ({} with a refused generation when a choice
    is not one the view's controls offer).

    `layout` (#362, WS10) is the viewer's own edits to the board's layout, ops over the saved Lang (`registry.layout`), applied before the controls: a card they removed is not drawn and a pick in it
    is dropped with it. A layout that no longer passes validation is left off, and the board is drawn as saved
    with a `layout_note` explaining why."""
    selected = _selected(key, scope)
    if selected is None:
        return refuse(None, "That integration is not available to you.", outcome="unavailable"), {}
    if _over_cap(selected):
        return refuse(selected[0], "This saved view spans more data sources than a question may be asked across now."), {}
    target = selected if len(selected) > 1 else selected[0]
    graduated = False
    if board:
        lang, graduated = _as_board(lang, raw_queries, target, scope)
    saved = lang  # the layout edits are ops over the board as drawn (a graduated pin's board form included)
    lang, ops, why = _laid_out(lang, layout, raw_queries, target, scope)
    if ops:
        params = registry.controls.without_gone_picks(lang, params)
    applied = registry.apply_controls(lang, params)
    if not applied.ok:
        return refuse(selected[0], "That change is not one this view offers: " + "; ".join(applied.problems[:3]), integrations=selected), {}
    conditions = _conditions(selected, raw_queries, applied, utcnow().date())
    clash = _clash(raw_queries, conditions)
    if clash:
        return refuse(selected[0], "That change is not one this view offers: " + clash, integrations=selected), {}
    queries = _narrowed(raw_queries, conditions)
    _, _, problems = _check({"queries": queries, "lang": applied.lang}, target, scope, compose=False)  # same contract as reopen: a stored view is not re-judged by a later composition rule (#391, #392)
    if problems:
        return refuse(selected[0], "That change is not one this view offers: " + "; ".join(problems[:3]), integrations=selected), {}
    reads: dict = {}
    result = reopen(key, queries, applied.lang, summary, scope, reads=reads)
    result.graduated = graduated
    if not result.ok:
        return result, applied.params
    result.layout, result.layout_words = ops, registry.layout.describe_all(saved, ops)
    result.layout_note = "" if ops or not layout else "Your saved layout changes no longer fit this board, so its layout is shown as it was saved: " + why
    tags = {tag for tag, _alias, _cond in conditions}

    def without(tag, alias: str) -> dict | None:
        """The query `alias` as it reads with one choice left off (every other choice kept), from the same snapshot: None when that does not pass the checks."""
        if tag not in tags:
            return result.datasets.get(alias)
        variant, _, bad = _check({"queries": _narrowed(raw_queries, conditions, skip=tag), "lang": applied.lang}, target, scope, compose=False)
        one = [q for q in variant if q.id == alias]
        return None if bad or not one else _execute(one, target, scope, reads, lang=applied.lang)[alias]

    for alias, name, _value in applied.selects:  # the widget a value was picked in keeps every choice on show, with the pick marked: it reads the query without that pick
        own = without(("pick", alias, name), alias)
        if own is not None:
            result.datasets[f"{alias}|{name}"] = own
    for alias, name in registry.controls.filter_fields(applied.lang):  # a picker lists what the other choices leave, so choosing one value never hides the rest
        own = without(("filter", alias, name), alias)
        if own is not None:
            result.options.setdefault(alias, {})[name] = _choices(own, name)
    return result, applied.params


MAX_CHOICES = 50  # the values a SelectFilter lists


def _choices(dataset: dict, name: str) -> list[str]:
    """The distinct values of one field of a dataset, as a picker lists them: the schema's own order for an enum, otherwise alphabetical; a missing value is not a choice."""
    spec = next((f for f in dataset.get("fields", []) if f["name"] == name), None)
    present = {row.get(name) for row in dataset.get("rows", []) if isinstance(row.get(name), str) and row.get(name)}
    declared = [v for v in (spec or {}).get("values", []) if v in present]
    return (declared + sorted(present - set(declared), key=str.lower))[:MAX_CHOICES]


def _first_options(g: Generation) -> dict:
    """The choices of a view's equality filters for an answer no choice has been made on yet: its datasets are the whole snapshot, so they are the choices."""
    out: dict = {}
    for alias, name in registry.controls.filter_fields(g.lang):
        if alias in g.datasets:
            out.setdefault(alias, {})[name] = _choices(g.datasets[alias], name)
    return out


def _spec(queries, alias: str) -> dict:
    return next((s for s in queries if isinstance(s, dict) and s.get("id") == alias), {}) if isinstance(queries, list) else {}


def _conditions(selected: list[services.Integration], queries, applied, today) -> list[tuple[tuple, str, dict]]:
    """Every condition a re-run adds, as (tag, the query it was chosen on, the condition). The tag says which choice it is (`filter`, `pick`, `period`, `range`, with the query and field), so a
    variant of the board can be read with that one choice left off."""
    def typed(alias: str, name: str, value: str):
        spec = _spec(queries, alias)
        owner = next((i for i in selected if i.key == spec.get("integration")), selected[0])
        return _typed_value(owner, spec.get("entity"), name, value)

    out = []
    for alias, name, value in applied.filters:
        out.append((("filter", alias, name), alias, {"field": name, "op": "eq", "value": typed(alias, name, value)}))
    for alias, name, period in applied.periods:  # a board's period picker (#362): a trailing period is one `gte` condition on the date field, counted back from today
        out.append((("period", alias, name), alias, {"field": name, "op": "gte", "value": registry.controls.period_start(period, today).isoformat()}))
    for alias, name, first, last in applied.ranges:  # a date range (#362, WS9): the days from and to, inclusive
        out.extend((("range", alias, name), alias, {"field": name, "op": op, "value": day}) for op, day in (("gte", first), ("lte", last)) if day)
    for alias, name, value in applied.selects:  # a value picked in a widget (#362, WS9)
        out.append((("pick", alias, name), alias, {"field": name, "op": "eq", "value": typed(alias, name, value)}))
    return out


def _narrowed(queries, conditions, skip=None):
    """The saved queries with the choices added to their `where` (never edited in place). A choice made on one query narrows every query of the board over the same entity of the same source,
    so every widget answers the same question (#362, WS9); `skip` leaves one choice off."""
    out = copy.deepcopy(queries)
    for tag, alias, condition in conditions:
        base = _spec(out, alias)
        if tag == skip or not base:
            continue
        for spec in out:
            if isinstance(spec, dict) and spec.get("entity") == base.get("entity") and spec.get("integration") == base.get("integration"):
                spec["where"] = [*(spec.get("where") or []), dict(condition)]
    return out


def _clash(queries, conditions) -> str:
    """Words for a field chosen two different ways at once on one entity (a SelectFilter says one client and a picked bar another), which would match nothing whichever the viewer chose last; '' when none."""
    seen: dict[tuple, object] = {}
    for _tag, alias, condition in conditions:
        base = _spec(queries, alias)
        group = (base.get("integration"), base.get("entity"), condition["field"])
        if condition["op"] == "eq" and group in seen and seen[group] != condition["value"]:
            return f"`{condition['field']}` is chosen as both {seen[group]!r} and {condition['value']!r}; clear one first"
        if condition["op"] == "eq":
            seen[group] = condition["value"]
    return ""


def _typed_value(integration: services.Integration, entity: str, name: str, value: str):
    """A filter's value as the query language takes it: a boolean field's is true or false, every other offered type (string, enum) is text."""
    found = integration.schema.entity(entity) if isinstance(entity, str) else None
    spec = found.field(name) if found is not None else None
    if spec is not None and spec.type == "boolean":
        return {"true": True, "false": False}.get(value.lower(), value)
    return value


def payload(g: Generation, scope: Scope) -> dict:
    """The answer envelope the shell's canvas mounts: Lang, the integration-surface manifest, and the staged datasets. Same keys as any answer, plus `datasets` and `interpretation`."""
    base = {
        "manifest": registry.manifest_for(scope, surface="integration"), "facts": {}, "families": {}, "series": {}, "logs": {},
        "server_now": utcnow().isoformat(), "can_check_now": False, "source": "integration", "usage": {}, "shape": "stack",
    }
    if not g.ok:
        outcome = g.outcome or "unsupported"
        refused = {**base, "lang": _note(g.refusal), "title": "", "datasets": {}, "refusal_text": g.refusal, "outcome": outcome,
                   **({"needs_selection": [{"key": i.key, "display_name": i.display_name} for i in g.needs_selection]} if g.needs_selection else {})}
        if outcome == "unavailable":
            refused["error"] = g.refusal
        return refused
    many = len(g.integrations) > 1
    entities = sorted({q.entity for q in g.queries})
    schema = {}
    for q in g.queries:
        owner = next((i for i in g.integrations if i.key == q.integration), g.integration)
        schema[f"{q.integration}.{q.entity}" if many else q.entity] = [f.name for f in owner.schema.entity(q.entity).fields]
    options = g.options or _first_options(g)
    state = {"board_state": {"layout": g.layout_words, "note": g.layout_note}} if g.layout or g.layout_note else {}
    any_rows = any(dataset.get("rows") for dataset in g.datasets.values())
    any_statement = any((dataset.get("source") or {}).get("statement") for dataset in g.datasets.values())
    any_unavailable = any((dataset.get("source") or {}).get("outcome") == "unavailable" for dataset in g.datasets.values())
    if any_rows or any_statement:
        outcome = "matched"  # Keep the canvas visible for rows and source statements, including partial answers.
    elif any_unavailable:
        outcome = "unavailable"
    elif g.datasets:
        outcome = "zero"
    else:
        outcome = "matched"
    return {
        **base, **state, "outcome": outcome, "lang": g.lang, "shape": registry.shape_of(g.lang), **({"graduated": True} if g.graduated else {}), **({"controls": {"options": options}} if options else {}), "title": " + ".join(i.display_name for i in g.integrations) if many else g.integration.display_name, "datasets": g.datasets,
        "interpretation": {
            "integration": _ref(g.integration), "summary": g.summary, "entities": entities,
            **({"integrations": [_ref(i) for i in g.integrations]} if many else {}),  # a question over several selected integrations (#285)
            "queries": [q.describe() for q in g.queries],
            "schema": schema if many else {name: [f.name for f in g.integration.schema.entity(name).fields] for name in entities},
        },
    }


def _note(text: str) -> str:
    return 'root = Stack([n])\nn = NoteCard("' + text.replace("\\", " ").replace('"', "'") + '", "refusal")\n'
