"""Synchronize durable collector flags to the factory's GitHub issue queue."""

import json

from .http import Http, read_json

GITHUB_ISSUES = "https://api.github.com/repos/junglestem/stemcell-agora/issues"
CREDENTIAL_ENV = "COLLECTOR_CONFORMANCE_GITHUB_TOKEN"


def issue_marker(integration, dataset, defect, measurement):
    event = measurement.get("event_started_at")
    identity = f"{defect}/{event}" if event else defect
    return f"<!-- agora-conformance:v1:{integration}/{dataset}/{identity} -->"


def issue_document(integration, dataset, defect, classification, measurement):
    # A correction marker admits this request to the factory's normal review
    # road. A decision waits for the owner. The collector only files and measures.
    title = "Declaration conformance"
    action = (
        "The guard detects absence and collapse. It cannot judge whether a present "
        "field is semantically the right field. Closure requires a conforming re-measurement."
    )
    if classification == "widening":
        title = "Documentation update"
        action = "Extend the catalog, Data Dictionary, and integration semantics pack to cover the staged addition."
    elif classification == "broken-api":
        title = "Broken API"
        action = (
            "**Owner decision required.** Decide how to handle the lost offering, including "
            "its impact on existing boards, pins, and reads."
        )
    return {
        "title": f"{title}: {integration}/{dataset} · {defect}"[:240],
        "body": (
            f"{issue_marker(integration, dataset, defect, measurement)}\n"
            f"<!-- conformance-classification: {classification} -->\n\n"
            f"Classification: **{classification}**\n\n"
            f"\x60\x60\x60json\n{json.dumps(measurement, indent=2, sort_keys=True)}\n\x60\x60\x60\n\n"
            f"{action}"
        ),
    }


class IssueSink:
    def __init__(self, credential, *, transport=None):
        self.http = Http(transport=transport, timeout=10)
        self.headers = {
            "Authorization": f"Bearer {credential}",
            "Accept": "application/vnd.github+json",
        }
        self.existing = None

    def _request(self, method, suffix="", **kwargs):
        return read_json(self.http, method, GITHUB_ISSUES + suffix, headers=self.headers, **kwargs)

    def _index(self):
        """Recover a successful POST whose acknowledgement never reached the database."""
        if self.existing is not None:
            return self.existing
        existing = {}
        for issue in self.list_issues(state="all"):
            first_line = (issue.get("body") or "").partition("\n")[0]
            if first_line.startswith("<!-- agora-conformance:v1:"):
                existing.setdefault(first_line, issue["number"])
        self.existing = existing
        return existing

    def list_issues(self, *, state):
        page = 1
        while True:
            batch = self._request("GET", params={"state": state, "per_page": 100, "page": page})
            yield from (issue for issue in batch if "pull_request" not in issue)
            if len(batch) < 100:
                return
            page += 1

    def create(self, document):
        return self._request("POST", ok=(201,), json=document)["number"]

    def update(self, number, document):
        self._request("PATCH", f"/{number}", json=document)

    def sync(self, integration, dataset, defect, classification, measurement, *, number, closed):
        marker = issue_marker(integration, dataset, defect, measurement)
        if number is None:
            number = self._index().get(marker)
        state = "closed" if closed else "open"
        if number is None and closed and classification not in {"widening", "broken-api"}:
            return None
        document = issue_document(integration, dataset, defect, classification, measurement)
        if number is None:
            number = self.create(document)
            self.existing[marker] = number
            if not closed:
                return number
        self.update(number, {**document, "state": state})
        return number
