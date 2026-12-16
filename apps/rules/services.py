"""The rules engine's one cross-app surface (spec §4). Other apps call these plain functions and import nothing else from `apps.rules`.

    evaluate(key, version, context, *, trace=False) -> Decision     one decision, fail closed, returns the evidence shape
    replay(evidence) -> Decision                                    re-evaluate a recorded decision; raise if it does not reproduce
    lint(jdm) -> list[str]                                          JDM problems (workflow lint calls this too)
    import_definition(key, jdm) -> DecisionDefinition               store a new draft version, lint-gated
    publish(key, version, publisher) -> DecisionDefinition          freeze a draft, supersede the previous published version

**Fail closed.** `evaluate` raises `RulesError` (a subclass) for every way a decision could fail to be a decision: an unknown or
untrusted definition, an input that is not the declared shape, an engine fault, an empty or unmatched result, a result with no outcome.
It never returns a default. The engine itself fails open on bad input (E0 finding 2), so the shape check here is the fix, and it runs
before the engine is called.

**The evidence.** `Decision.evidence()` is the record a decision event carries (spec §4): key, version, content hash, engine version,
the full input, the full output, the outcome, and the SDK trace when asked. Writing it as a `WorkflowEvent` is the workflow app's job
(E3); this module returns it and writes nothing.

**Outcome convention.** Every decision's result carries an `outcome` string (for example `pass`, `hold`, `fail`); `Decision.outcome`
is that field and `output` is the whole result (outcome, reasons, applied limits, whatever the graph produces). A result without one
is a failure, not a pass.
"""
import json
from dataclasses import dataclass
from importlib import metadata

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import jdm, loader
from .loader import DecisionNotFound, DefinitionInvalid, RulesError, sha256_hex
from .models import KEY_PATTERN, DecisionDefinition  # noqa: F401  (KEY_PATTERN: consumers validate keys the same way)

__all__ = [
    "Decision", "RulesError", "DecisionNotFound", "DefinitionInvalid", "DefinitionNotPublished", "InvalidInput", "NoMatch", "BadOutput",
    "EvaluationFailed", "LintFailed", "ReplayMismatch", "evaluate", "replay", "lint", "import_definition", "publish", "engine_version",
]


class DefinitionNotPublished(RulesError):
    pass


class InvalidInput(RulesError):
    def __init__(self, ref, problems):
        self.problems = problems
        super().__init__(f"{ref}: the input is not the shape the decision declares: " + "; ".join(problems))


class NoMatch(RulesError):
    """The engine returned an empty result: no rule matched. Never a pass."""


class BadOutput(RulesError):
    """The engine returned a result with no usable `outcome`."""


class EvaluationFailed(RulesError):
    """The engine raised."""


class LintFailed(RulesError):
    def __init__(self, problems):
        self.problems = problems
        super().__init__("; ".join(problems))


class ReplayMismatch(RulesError):
    """A recorded decision did not reproduce against its pinned definition."""


def engine_version() -> str:
    return metadata.version("zen-engine")


@dataclass(frozen=True)
class Decision:
    key: str
    version: int
    content_hash: str
    engine_version: str
    input: dict  # the full input as evaluated: JSON-native, a private copy
    outcome: str
    output: dict  # the full result of the graph (includes `outcome`)
    trace: dict | None = None  # the SDK's per-node trace, only when requested

    def evidence(self) -> dict:
        """The JSON-serializable record a decision event stores (spec §4)."""
        return {
            "key": self.key, "version": self.version, "content_hash": self.content_hash, "engine_version": self.engine_version,
            "input": self.input, "outcome": self.outcome, "output": self.output, "trace": self.trace,
        }


def lint(text: str) -> list[str]:
    return jdm.lint(text)


def evaluate(key: str, version: int, context, *, trace: bool = False, allow_draft: bool = False) -> Decision:
    """Evaluate decision `key@version` on `context`. Call it inside the transaction that consumes the answer (spec §4).

    `allow_draft` is for fixture tests of a draft before it is published; instances only ever pin published versions."""
    ref = f"{key}@{version}"
    definition = loader.load(key, version)
    if definition.status == DecisionDefinition.DRAFT and not allow_draft:
        raise DefinitionNotPublished(f"{ref} is a draft; only a published version is evaluated")
    snapshot = _snapshot(ref, context)
    if problems := jdm.validate_input(definition.schema, snapshot):
        raise InvalidInput(ref, problems)
    try:
        response = loader.engine().evaluate(ref, snapshot, {"trace": bool(trace)})
    except Exception as exc:  # the engine raises RuntimeError; anything it raises is a failed decision
        raise EvaluationFailed(f"{ref}: {exc}") from exc
    output = response.get("result")
    if not isinstance(output, dict) or not output:
        raise NoMatch(f"{ref}: no rule matched this input (an unmatched decision is a failure, never a pass)")
    outcome = output.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        raise BadOutput(f"{ref}: the result has no `outcome`")
    return Decision(
        key=key, version=version, content_hash=definition.content_hash, engine_version=engine_version(), input=snapshot,
        outcome=outcome, output=output, trace=response.get("trace") if trace else None,
    )


def _snapshot(ref: str, context) -> dict:
    """A private, JSON-native copy of the input. What is recorded is exactly what was evaluated, and later mutation by the caller
    cannot change either. Anything JSON cannot carry (a Decimal, a set, NaN) is refused rather than coerced."""
    if not isinstance(context, dict):
        raise InvalidInput(ref, ["input: expected an object"])
    try:
        return json.loads(json.dumps(context, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise InvalidInput(ref, [f"input: not plain JSON data ({exc})"]) from exc


def replay(evidence: dict) -> Decision:
    """Re-evaluate a recorded decision's inputs against the definition it names, and require the same outcome and output.

    The definition must still hash to the recorded `content_hash` (it is immutable, so it does); a different engine version is
    reported on the returned Decision but is not itself a mismatch: an engine upgrade's job is to reproduce (spec §8, upgrade gate)."""
    decision = evaluate(evidence["key"], evidence["version"], evidence["input"], trace=evidence.get("trace") is not None)
    ref = f"{decision.key}@{decision.version}"
    if decision.content_hash != evidence["content_hash"]:
        raise ReplayMismatch(f"{ref}: the definition is not the one the decision was made with")
    if decision.output != evidence["output"] or decision.outcome != evidence["outcome"]:
        raise ReplayMismatch(f"{ref}: the recorded inputs no longer produce the recorded output")
    return decision


def import_definition(key: str, text: str | bytes) -> DecisionDefinition:
    """Store a new DRAFT version of `key` (the next version number). The document is linted and refused with `LintFailed` if it has
    problems. The bytes are stored as given, and the hash is over exactly those bytes. Concurrent imports of one key race on the
    unique (key, version) constraint; the loser gets an IntegrityError and retries."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LintFailed([f"the document is not UTF-8 text: {exc}"]) from exc
    if problems := jdm.lint(text):
        raise LintFailed(problems)
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        latest = DecisionDefinition.objects.filter(key=key).order_by("-version").values_list("version", flat=True).first()
        return DecisionDefinition.objects.create(key=key, version=(latest or 0) + 1, jdm=text, content_hash=sha256_hex(text))


def publish(key: str, version: int, publisher) -> DecisionDefinition:
    """Freeze a draft as published, attributed to `publisher`, and mark the previously published version of `key` superseded.
    Who may publish (and the two-person rule for QC-bearing definitions) is the caller's check: this is the state change."""
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        try:
            row = DecisionDefinition.objects.select_for_update().get(key=key, version=version)
        except DecisionDefinition.DoesNotExist:
            raise DecisionNotFound(f"no decision definition {key}@{version}") from None
        if row.status != DecisionDefinition.DRAFT:
            raise RulesError(f"{row.ref} is already {row.status}")
        if problems := jdm.lint(row.jdm):
            raise LintFailed(problems)
        now = timezone.now()
        DecisionDefinition.objects.filter(key=key, status=DecisionDefinition.PUBLISHED).update(status=DecisionDefinition.SUPERSEDED, updated_at=now)
        row.status, row.publisher, row.published_at, row.updated_at = DecisionDefinition.PUBLISHED, publisher, now, now
        row.save(update_fields=["status", "publisher", "published_at", "updated_at"])
        return row
