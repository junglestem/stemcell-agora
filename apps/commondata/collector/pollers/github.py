"""Stage GitHub repository data across all pages visible to the collector token."""
from collections import Counter, defaultdict
from itertools import chain
from urllib.parse import quote

from apps.commondata.collector.errors import PollError, propagate_throttle
from apps.commondata.collector.http import status_error
from apps.commondata.collector.scope import scope_values
from apps.commondata.collector.stage import Outcome, Record

from .common import require_credentials

API = "https://api.github.com"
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
    "branch",
    "commit",
    "workflow_run",
    "check_run",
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
    failures = {}

    def failed_read(dataset, exc):
        propagate_throttle(exc)
        failures[dataset] = exc.error_class

    base = f"/repos/{repo}"
    pull_headers = {**headers, "Accept": "application/vnd.github.full+json"}
    open_pulls = _collect(
        records, failures, slug, PULL_DATASET,
        _pages(http, pull_headers, f"{base}/pulls", "number", state="open"), failed_read,
    )
    records.append(_summary(OPEN_COUNT_DATASET, slug, {"number": len(open_pulls)}, failures.get(PULL_DATASET)))
    closed_pulls = _collect(
        records, failures, slug, PULL_DATASET,
        _pages(http, pull_headers, f"{base}/pulls", "number", state="closed"), failed_read,
    )
    merged = sum(
        bool(pull.get("merged_at")) and (pull.get("base") or {}).get("ref") == branch
        for pull in closed_pulls.values()
    )
    records.append(_summary(MERGES_DATASET, slug, {"count": min(merged, RECENT_MERGES)}, failures.get(PULL_DATASET)))

    branches = _collect(
        records, failures, slug, "branch",
        _branches(http, headers, repo, failed_read), failed_read,
    )
    branch_heads = {name: (row.get("commit") or {}).get("sha") for name, row in branches.items()}
    commits = _collect(
        records, failures, slug, "commit",
        _commits(http, headers, repo, branch_heads.values(), failed_read), failed_read,
    )
    runs = _collect(
        records, failures, slug, "workflow_run",
        _pages(http, headers, f"{base}/actions/runs", "id", envelope="workflow_runs"), failed_read,
    )
    jobs = _collect(
        records, failures, slug, WORKFLOW_JOB_DATASET,
        _workflow_jobs(http, headers, repo, runs, failed_read), failed_read,
    )
    pull_heads = [(pull.get("head") or {}).get("sha") for pull in chain(open_pulls.values(), closed_pulls.values())]
    run_heads = (run.get("head_sha") for run in runs.values())
    refs = dict.fromkeys(filter(None, chain(commits, branch_heads.values(), pull_heads, run_heads)))
    _collect(
        records, failures, slug, "check_run",
        _check_runs(http, headers, repo, refs, failed_read), failed_read,
    )

    if checks:
        latest_by_sha = defaultdict(list)
        for job in sorted(jobs.values(), key=lambda row: (row.get("run_id", 0), row["id"])):
            latest_by_sha[job.get("head_sha")].append(job)
        summary_inputs = (PULL_DATASET, "branch", "workflow_run", WORKFLOW_JOB_DATASET)
        error = next((failures[key] for key in summary_inputs if key in failures), None)
        for check, state in _required(latest_by_sha, open_pulls.values(), checks).items():
            records.append(_summary(GATE_DATASET, f"{slug}:{check}", {"check": check, "pulls": state}, error))
        records.append(_summary(MAIN_CI_DATASET, slug, _main_ci(latest_by_sha.get(branch_heads.get(branch), [])), error))

    # A pull can close between the two listings. The later read wins.
    records = list({(record.dataset, record.source_record): record for record in records}.values())
    _assign_scope(records, repo, repository)
    return records, bool(failures), next(iter(failures.values()), None)


def _collect(records, failures, slug, dataset, rows, failed_read):
    staged = {}
    try:
        for key, payload in rows:
            staged[key] = payload
    except PollError as exc:
        failed_read(dataset, exc)
    if dataset in failures:
        records.append(_summary(dataset, slug, None, failures[dataset]))
    records.extend(
        Record(dataset, f"{slug}{'#' if dataset == PULL_DATASET else ':'}{key}", payload, snapshot=True)
        for key, payload in staged.items()
    )
    return staged


def _summary(dataset, slug, payload, error):
    if error:
        return Record(dataset, slug, state="failed", error_class=error)
    return Record(dataset, slug, payload, snapshot=True)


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
        record.set_scope(scope)


def _get(http, headers, path, **params):
    return _response(http, headers, path, params).json()


def _response(http, headers, path, params):
    response = http.request("GET", API + path, headers=headers, params=params or None)
    if response.status_code != 200:
        raise status_error(response)
    return response


def _pages(http, headers, path, key, *, envelope=None, **params):
    seen = set()
    page = 1
    expected = 0
    while True:
        response = _response(http, headers, path, {**params, "per_page": 100, "page": page})
        body = response.json()
        if envelope:
            if not isinstance(body, dict) or not isinstance(body.get("total_count"), int):
                raise PollError("invalid_response")
            expected = body["total_count"]
            body = body.get(envelope)
        if not isinstance(body, list):
            raise PollError("invalid_response")
        previous = len(seen)
        for row in body:
            if not isinstance(row, dict) or not isinstance(row.get(key), (int, str)) or not row[key]:
                raise PollError("invalid_response")
            if row[key] not in seen:
                seen.add(row[key])
                yield row[key], row
        if body and previous == len(seen):
            raise PollError("invalid_response")
        link = next((value for name, value in response.headers.items() if name.lower() == "link"), "")
        has_next = 'rel="next"' in link if link else len(body) == 100
        if not has_next:
            if len(seen) < expected:
                raise PollError("incomplete_github_listing")
            return
        page += 1


def _branches(http, headers, repo, failed_read):
    """Name branches from the list, then stage each reachable branch's detail.

    The staged payload is the ``GET /repos/{owner}/{repo}/branches/{branch}``
    body, which carries the tip commit and the branch protection object. A
    failed detail read records the branch dataset failure and leaves that name
    unstaged.
    """
    for name, _listed in _pages(http, headers, f"/repos/{repo}/branches", "name"):
        if not isinstance(name, str):
            raise PollError("invalid_response")
        try:
            detail = _get(http, headers, f"/repos/{repo}/branches/{quote(name, safe='')}")
            if _branch_sha(detail) is None:
                raise PollError("invalid_response")
        except PollError as exc:
            failed_read("branch", exc)
            continue
        yield name, detail


def _branch_sha(detail):
    commit = detail.get("commit") if isinstance(detail, dict) else None
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if isinstance(sha, str) and sha:
        return sha
    return None


def _commits(http, headers, repo, heads, failed_read):
    for sha in dict.fromkeys(filter(None, heads)):
        try:
            yield from _pages(http, headers, f"/repos/{repo}/commits", "sha", sha=sha)
        except PollError as exc:
            failed_read("commit", exc)


def _workflow_jobs(http, headers, repo, runs, failed_read):
    for run_id, run in runs.items():
        path = f"/repos/{repo}/actions/runs/{run_id}/jobs"
        try:
            for job_id, job in _pages(http, headers, path, "id", envelope="jobs", filter="all"):
                sha = run.get("head_sha") or job.get("head_sha")
                yield f"{sha}:{job_id}", {**job, "head_sha": sha, "run_id": run_id}
        except PollError as exc:
            failed_read(WORKFLOW_JOB_DATASET, exc)


def _check_runs(http, headers, repo, refs, failed_read):
    for sha in refs:
        path = f"/repos/{repo}/commits/{quote(sha, safe='')}"
        try:
            yield from _ref_check_runs(http, headers, repo, path, failed_read)
        except PollError as exc:
            failed_read("check_run", exc)


def _ref_check_runs(http, headers, repo, path, failed_read):
    # GitHub's ref endpoint only includes the newest 1,000 check suites.
    suites = _get(http, headers, f"{path}/check-suites", per_page=1)
    if not isinstance(suites, dict) or not isinstance(suites.get("total_count"), int):
        raise PollError("invalid_response")
    count = suites["total_count"]
    if 0 < count <= 1000:
        yield from _pages(http, headers, f"{path}/check-runs", "id", envelope="check_runs", filter="all")
    elif count > 1000:
        for suite_id, _ in _pages(http, headers, f"{path}/check-suites", "id", envelope="check_suites"):
            runs_path = f"/repos/{repo}/check-suites/{suite_id}/check-runs"
            try:
                yield from _pages(http, headers, runs_path, "id", envelope="check_runs", filter="all")
            except PollError as exc:
                failed_read("check_run", exc)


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
