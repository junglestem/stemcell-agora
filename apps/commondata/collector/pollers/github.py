"""Read-only GitHub poll for every repository the token can access.

The token is listed each cycle (``/user/repos``, every page). That list is the only set polled.
Named checks apply to the factory repositories that declare them; every other repository is read
with no named-check set. Check state comes from the Actions jobs API. ``/check-runs`` is never
called. A repository that fails is recorded on its own; the others are still staged. Open pulls
are one page. Closed pulls are walked until the ten newest merges are proven or ten pages are
read. Every row is bound to the owner in the repository path. A payload ``owner.login`` that
names someone else is rejected.
"""
from collections import Counter

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.scope import scope_values
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials

API = "https://api.github.com"
MERGE_PAGES = 10
RECENT_MERGES = 10
REPO_PAGE = 100
FACTORY_FIVE = ("contracts", "tests", "sec-gitleaks", "sec-pip-audit", "sec-semgrep")
# Check names for the two factory repositories that declare them. Not a list of what is polled.
NAMED_CHECKS = {
    "junglestem/stemcell-canopy": FACTORY_FIVE,
    "junglestem/stemcell-moab": FACTORY_FIVE,
}
REPOSITORY_DATASET = "repository"
PULL_DATASET = "pull"
OPEN_COUNT_DATASET = "open_count"
WORKFLOW_JOB_DATASET = "workflow_job"
GATE_DATASET = "gate"
MAIN_CI_DATASET = "main_ci"
MERGES_DATASET = "merges"

DATASETS = (
    REPOSITORY_DATASET,
    PULL_DATASET,
    OPEN_COUNT_DATASET,
    WORKFLOW_JOB_DATASET,
    GATE_DATASET,
    MAIN_CI_DATASET,
    MERGES_DATASET,
)


def poll(credentials, settings, *, now, timeout, state_cursor, http, sleep=None, prober=None, target_scope=None):
    require_credentials(credentials, "GITHUB_TOKEN")
    headers = {
        "Authorization": f"Bearer {credentials['GITHUB_TOKEN']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "agora-collector/1",
    }
    records = []
    failed = False
    error_class = None
    repos = _accessible_repos(http, headers)
    accounts = set(scope_values(target_scope, "account"))
    slugs = Counter(
        name for owner, name in (repo.split("/", 1) for repo in repos)
        if not accounts or owner in accounts
    )
    for repo in repos:
        owner, name = repo.split("/", 1)
        # Keep the existing slug where it identifies one repository in the publication scope.
        source = repo if slugs[name] > 1 or (accounts and owner not in accounts) else name
        try:
            repo_records, repo_failed, repo_error = _repo(http, headers, repo, source, NAMED_CHECKS.get(repo, ()))
        except PollError as exc:
            propagate_throttle(exc)
            records.append(Record(
                REPOSITORY_DATASET, source, state="failed", error_class=exc.error_class, scope={"account": owner},
            ))
            failed, error_class = True, exc.error_class
            continue
        records.extend(repo_records)
        if repo_failed:
            failed, error_class = True, repo_error or error_class
    return Outcome(records, failed=failed, error_class=error_class)


def _accessible_repos(http, headers):
    """Every repository this token can read, across every page of ``/user/repos``."""
    found = []
    seen = set()
    page = 1
    while True:
        batch = _get(
            http, headers, "/user/repos",
            per_page=REPO_PAGE, page=page, affiliation="owner,collaborator,organization_member",
            sort="full_name", direction="asc",
        )
        if not isinstance(batch, list):
            raise PollError("invalid_response")
        fresh = []
        for item in batch:
            name = _full_name(item)
            if name in seen:
                continue
            seen.add(name)
            fresh.append(name)
        if batch and not fresh:
            raise PollError("invalid_response")
        found.extend(fresh)
        if len(batch) < REPO_PAGE:
            return found
        page += 1


def _full_name(item):
    if not isinstance(item, dict):
        raise PollError("invalid_response")
    name = item.get("full_name")
    if not isinstance(name, str) or name.count("/") != 1:
        raise PollError("invalid_response")
    owner, repo = name.split("/", 1)
    if not owner or not repo or not owner.strip(".") or not repo.strip("."):
        raise PollError("invalid_response")
    if any(character in name for character in "\\?#% \t\r\n"):
        raise PollError("invalid_response")
    return name


def _repo(http, headers, repo, slug, checks):
    repository = _get(http, headers, f"/repos/{repo}")
    if not isinstance(repository, dict) or not repository.get("default_branch"):
        raise PollError("invalid_response")
    branch = repository["default_branch"]
    records = [Record(REPOSITORY_DATASET, slug, repository, snapshot=True)]
    pulls = _get(http, headers, f"/repos/{repo}/pulls", state="open", per_page=50)
    if not isinstance(pulls, list):
        raise PollError("invalid_response")
    pull_rows = {pull["number"]: pull for pull in pulls if isinstance(pull, dict) and pull.get("number") is not None}
    records.append(Record(OPEN_COUNT_DATASET, slug, {"number": len(pulls)}, snapshot=True))
    failed = False
    error_class = None
    try:
        jobs_by_sha = {}
        for pull in pulls:
            if checks and isinstance(pull, dict):
                sha = (pull.get("head") or {}).get("sha")
                if sha and sha not in jobs_by_sha:
                    jobs_by_sha[sha] = _jobs(http, headers, repo, sha)
        head = _branch_head(http, headers, repo, branch)
        main_jobs = jobs_by_sha.get(head)
        if main_jobs is None:
            main_jobs = _jobs(http, headers, repo, head) if head else []
        for sha, jobs in {**jobs_by_sha, head: main_jobs}.items():
            for index, job in enumerate(jobs):
                records.append(Record(WORKFLOW_JOB_DATASET, f"{slug}:{sha}:{(job or {}).get('id', index)}", job, snapshot=True))
        if checks:
            for check, state in _required(jobs_by_sha, pulls, checks).items():
                records.append(Record(GATE_DATASET, f"{slug}:{check}", {"check": check, "pulls": state}, snapshot=True))
            records.append(Record(MAIN_CI_DATASET, slug, _main_ci(main_jobs), snapshot=True))
    except PollError as exc:
        propagate_throttle(exc)
        failed, error_class = True, exc.error_class
        for check in checks:
            records.append(Record(GATE_DATASET, f"{slug}:{check}", state="failed", error_class=exc.error_class))
        records.append(Record(MAIN_CI_DATASET, slug, state="failed", error_class=exc.error_class))
    try:
        merged = _merged(http, headers, repo, branch)
        pull_rows.update((pull["number"], pull) for pull in merged)
        records.append(Record(MERGES_DATASET, slug, {"count": len(merged)}, snapshot=True))
    except PollError as exc:
        if exc.error_class != "MergeSearchExhausted":
            raise
        records.append(Record(MERGES_DATASET, slug, state="failed", error_class="MergeSearchExhausted"))
        failed, error_class = True, "MergeSearchExhausted"
    records.extend(Record(PULL_DATASET, f"{slug}#{number}", pull, snapshot=True) for number, pull in pull_rows.items())
    _assign_scope(records, repo, repository)
    return records, failed, error_class


def _assign_scope(records, repo, repository):
    """Bind every row from this repository to its owner. A transferred repo is a conflict."""
    owner = repo.split("/", 1)[0]
    if isinstance(repository, dict):
        named = repository.get("owner")
        login = named.get("login") if isinstance(named, dict) else None
        if login not in (None, "") and str(login) != owner:
            raise PollError("conflicting_scope")
    scope = {"account": owner}
    for record in records:
        record.scope = scope


def _get(http, headers, path, **params):
    if "check-runs" in path:
        raise PollError("refused_path")
    response = http.request("GET", API + path, headers=headers, params=params or None)
    if response.status_code != 200:
        raise status_error(response)
    return response.json()


def _branch_head(http, headers, repo, branch):
    response = http.request("GET", f"{API}/repos/{repo}/branches/{branch}", headers=headers)
    if response.status_code in (404, 409) and _empty(http, headers, repo):
        return None
    if response.status_code != 200:
        raise status_error(response)
    body = response.json()
    sha = ((body or {}).get("commit") or {}).get("sha") if isinstance(body, dict) else None
    if not sha:
        raise PollError("invalid_response")
    return sha


def _empty(http, headers, repo):
    response = http.request("GET", f"{API}/repos/{repo}/commits", headers=headers, params={"per_page": 1})
    return response.status_code == 409


def _jobs(http, headers, repo, sha):
    listed = _get(http, headers, f"/repos/{repo}/actions/runs", head_sha=sha, per_page=100)
    if not isinstance(listed, dict):
        raise PollError("invalid_response")
    runs = listed.get("workflow_runs") or []
    if listed.get("total_count", len(runs)) > len(runs):
        raise PollError("ChecksTruncated")
    jobs = []
    for run in runs:
        if not isinstance(run, dict) or run.get("id") is None:
            raise PollError("invalid_response")
        page = _get(http, headers, f"/repos/{repo}/actions/runs/{run['id']}/jobs", filter="latest", per_page=100)
        batch = page.get("jobs") if isinstance(page, dict) else None
        if not isinstance(batch, list) or page.get("total_count", len(batch)) > len(batch):
            raise PollError("ChecksTruncated")
        jobs.extend(batch)
    return jobs


def _merged(http, headers, repo, branch):
    found = {}
    for page in range(1, MERGE_PAGES + 1):
        batch = _get(
            http, headers, f"/repos/{repo}/pulls", state="closed", base=branch, sort="updated", direction="desc", per_page=100, page=page,
        )
        if not isinstance(batch, list):
            raise PollError("invalid_response")
        for pull in batch:
            if isinstance(pull, dict) and pull.get("merged_at") and pull.get("number") is not None:
                found.setdefault(pull["number"], pull)
        if len(batch) < 100:
            return _newest(found)
        newest = sorted((pull["merged_at"] for pull in found.values()), reverse=True)[:RECENT_MERGES]
        if len(newest) == RECENT_MERGES and newest[-1] >= (batch[-1].get("updated_at") or ""):
            return _newest(found)
    raise PollError("MergeSearchExhausted")


def _newest(found):
    return sorted(found.values(), key=lambda pull: pull["merged_at"], reverse=True)[:RECENT_MERGES]


def _state(job):
    if not isinstance(job, dict) or job.get("status") != "completed":
        return "pending"
    return "success" if job.get("conclusion") in ("success", "neutral", "skipped") else "failure"


def _required(jobs_by_sha, pulls, checks):
    out = {}
    for check in checks:
        states = []
        for pull in pulls:
            sha = ((pull or {}).get("head") or {}).get("sha") if isinstance(pull, dict) else None
            jobs = jobs_by_sha.get(sha) or []
            match = [job for job in jobs if isinstance(job, dict) and job.get("name") == check]
            states.append(_state(match[-1]) if match else "missing")
        out[check] = states
    return out


def _main_ci(jobs):
    latest = {}
    for job in jobs:
        if isinstance(job, dict) and job.get("name"):
            latest[job["name"]] = job
    states = {name: _state(job) for name, job in latest.items()}
    failing = sorted(name for name, state in states.items() if state == "failure")
    pending = sorted(name for name, state in states.items() if state == "pending")
    if failing:
        conclusion = "failure"
    elif pending:
        conclusion = "pending"
    elif states:
        conclusion = "success"
    else:
        conclusion = "none"
    return {"conclusion": conclusion, "total": len(states), "failing_names": failing, "pending_names": pending}
