"""Certify every enabled collector integration against live staged data.

The integration list is the enabled rows of ``collector_integration``. Staging
uses the capture-health verdict (#288). Exposure uses the emission catalog
(#277). Both Analytics reads ask ``Show data`` through ``integrations.generate``.
The mode is selected in-process: ``generation_policy`` resolves the prompt for
an explicit assisted flag. A read is assisted only when that generation merged
the enrichment into the result. A literal fallback, including an enrichment
that fails after the literal rows were read, does not. The owner's preference
row is not read or written.
"""
import hashlib
from dataclasses import dataclass

from apps.access import services as access
from apps.commondata.services import list_capture_health

from . import document_views, integrations, smart_board
from .read_models.exposure import coverage_map, exposure_problems

SHOW_DATA = "Show data"


class CertificationError(Exception):
    """The run could not start. ``message`` is safe to print."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool | None
    evidence: dict

    @property
    def verdict(self):
        if self.passed is None:
            return "NOT EXERCISED"
        return "PASS" if self.passed else "FAIL"


@dataclass(frozen=True)
class Certification:
    key: str
    checks: tuple

    @property
    def failed(self):
        return any(check.passed is False for check in self.checks)

    @property
    def certified(self):
        return all(check.passed for check in self.checks)


@dataclass(frozen=True)
class Report:
    owner_id: str
    owner_email: str
    rows: tuple
    disabled: int

    @property
    def failed(self):
        return sum(1 for row in self.rows if row.failed)


def certify():
    """One certification row per enabled integration."""
    owner = access.deployment_owner()
    if owner is None:
        raise CertificationError("This deployment has no active tenant owner.")
    health = list_capture_health()
    enabled = [row for row in health if row["enabled"]]
    problems = exposure_problems()
    coverage = coverage_map()
    rows = tuple(_certify_one(owner, row, problems, coverage) for row in enabled)
    email = (owner.email or "").strip() or str(owner.pk)
    return Report(str(owner.pk), email, rows, len(health) - len(enabled))


def render(report):
    """The certification table and the evidence under each verdict."""
    lines = [
        f"Owner: {report.owner_email}",
        f"Enabled: {len(report.rows)}. Disabled rows skipped: {report.disabled}.",
        f"Question: {SHOW_DATA}",
        "",
        "| Integration | Staging | Literal | Assisted | Exposure | Result |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in report.rows:
        marks = [check.verdict for check in row.checks]
        result = "FAIL" if row.failed else "CERTIFIED" if row.certified else "INCOMPLETE"
        lines.append("| " + " | ".join((row.key, *marks, result)) + " |")
    lines.append("")
    for row in report.rows:
        lines.append(f"### {row.key}")
        for check in row.checks:
            lines.append(f"- {check.name}: {check.verdict}. {_evidence(check)}")
        lines.append("")
    passed = sum(row.certified for row in report.rows)
    lines.append(f"Certified {passed} of {len(report.rows)}.")
    return "\n".join(lines).rstrip() + "\n"


def _certify_one(owner, health, problems, coverage):
    literal, assisted = _reads(owner, health["key"])
    checks = (
        _staging(health),
        literal,
        assisted,
        _exposure(health["key"], problems, coverage),
    )
    return Certification(health["key"], checks)


def _reads(owner, key):
    """Literal, then assisted. The preference row is left as the owner saved it."""
    return _ask(owner, key, assisted=False), _ask(owner, key, assisted=True)


def _ask(user, key, *, assisted):
    """One ``Show data`` ask. Assisted passes only when the result merged the enrichment."""
    name = "assisted" if assisted else "literal"
    policy = None
    try:
        if assisted:
            # Resolve the tenant prompt and audience as Analytics does,
            # with Smart Board mode explicitly selected for certification.
            policy = smart_board.generation_policy(user, assisted=True)
            if not policy or not policy.strip():
                return Check(name, None, {})
        scope = document_views.scope_for(user)
        generated = integrations.generate(SHOW_DATA, key, scope, policy=policy)
        body = integrations.payload(generated, scope)
    except Exception as exc:
        return _read_check(
            name, False, assisted=assisted, policy=policy, applied=False,
            rows=0, outcome="error", error=type(exc).__name__,
        )
    rows, counts = _row_counts(body.get("datasets"))
    refusal = body.get("refusal_text") or body.get("error") or ""
    return _read_check(
        name, rows > 0, assisted=assisted, policy=policy, applied=bool(generated.assist_applied),
        rows=rows, outcome=body.get("outcome") or "",
        datasets=counts, refusal=str(refusal).replace("\n", " ")[:200],
    )


def _read_check(name, rows_ok, *, assisted, policy, applied, **evidence):
    source = "assist" if applied else "literal"
    expects = "assist" if assisted else "literal"
    return Check(name, bool(rows_ok) and source == expects, {
        "question": SHOW_DATA,
        "smart_board": bool(policy),
        "policy_applied": applied,
        "policy_source": source,
        "policy_id": _policy_id(policy),
        **evidence,
    })


def _policy_id(policy):
    """A short identity for the policy string passed into generation, or ``literal``."""
    if not isinstance(policy, str) or not policy.strip():
        return "literal"
    return hashlib.sha256(policy.encode()).hexdigest()[:16]


def _row_counts(datasets):
    if not isinstance(datasets, dict):
        return 0, {}
    counts = {}
    for name, dataset in datasets.items():
        rows = dataset.get("rows") if isinstance(dataset, dict) else None
        counts[str(name)] = len(rows) if isinstance(rows, list) else 0
    return sum(counts.values()), counts


def _staging(health):
    """Connected is the capture-health verdict: every expected dataset is present and fresh."""
    badge = next((item for item in health["badges"] if item["slug"] == "api"), None)
    status = badge["value"] if badge else "unmeasured"
    latest = health["latest_capture_at"]
    issues = list(health["dataset_issues"])
    return Check("staging", status == "Connected", {
        "api": status,
        "records": health["records_n"],
        "history": health["history_n"],
        "latest_capture_at": latest.isoformat() if latest is not None else None,
        "dataset_issues": issues,
    })


def _exposure(key, problems, coverage):
    own = [item for item in problems if item.startswith(f"{key}.") or item.startswith(f"{key}:")]
    pair = coverage.get(key)
    if pair is None:
        own = own or [f"{key}: no emission catalog"]
        staged = exposed = None
    else:
        staged, exposed = pair
    return Check("exposure", pair is not None and not own, {
        "staged": staged, "exposed": exposed, "problems": own,
    })


def _evidence(check):
    evidence = check.evidence
    if check.name == "staging":
        issues = ", ".join(evidence["dataset_issues"]) or "none"
        latest = evidence["latest_capture_at"] or "none"
        return (
            f"API {evidence['api']}. Records {_count(evidence['records'])}. "
            f"History {_count(evidence['history'])}. Latest capture {latest}. Dataset issues: {issues}."
        )
    if check.passed is None:
        return "No policy configured for the owner's assisted read."
    if check.name in ("literal", "assisted"):
        mode = "on" if evidence["smart_board"] else "off"
        policy_id = evidence["policy_id"]
        shown = "literal" if policy_id == "literal" else f"assist {policy_id}"
        if policy_id != "literal" and not evidence["policy_applied"]:
            shown += " (enrichment not applied)"
        counts = evidence.get("datasets") or {}
        detail = ", ".join(f"{name}={count}" for name, count in counts.items()) or "none"
        extra = ""
        if evidence.get("error"):
            extra = f" Error {evidence['error']}."
        elif evidence.get("refusal"):
            extra = f" Refusal: {evidence['refusal']}."
        return (
            f"Rows {evidence['rows']}. Outcome {evidence['outcome']}. Smart Board {mode}. "
            f"Policy {shown}. Datasets: {detail}.{extra}"
        )
    problems = ", ".join(evidence["problems"]) or "none"
    return (
        f"Staged datasets {_count(evidence['staged'])}. Exposed {_count(evidence['exposed'])}. "
        f"Problems: {problems}."
    )


def _count(value):
    if value is None:
        return "none"
    return f"{int(value):,}"
