"""One operator command for the migration handoff and the shipped bakeoff.

Run it from a clean checkout of the release commit, with jungleSTEM's Render
API key in the environment::

    RENDER_API_KEY=... python3 tools/render/verify_handoff.py

The key is the only secret this command reads from the environment. It deploys
that commit to ``agora-migration-base``, runs the guarded ``migrate_agora`` job
as ``agora_migrate``, then runs ``manage.py verify_deployed_tunes``. That
command is a one-off on ``agora-web`` when this commit already contains the
commit web is serving. Cron deploys cannot pin a commit, so the migration base
is pointed at this branch, built, and checked. When this commit does not
contain the live web commit, web is left on that commit. The tune then runs on
a temporary cron that inherits the web service's composer settings and staged
reader. Those values are not printed. The temporary cron is deleted afterward.

Plaid and Home Assistant scores are the HANDOFF_RESULT lines from that tune.
This command does not invent them. It reads those lines from the current job
only, and it requires the first-enable entry plus the Plaid and Home Assistant
entries. Service-wide logs are not evidence. A missing service or a missing
web setting stops the command and names the gap.
"""
import json
import os
import re
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TUNE_SERVICE = "agora-tune-verify"
REPO = "https://github.com/junglestem/stemcell-agora"
VERIFY_COMMAND = "python manage.py verify_deployed_tunes"
MARKER = "HANDOFF_RESULT "
NAMED = ("agora-web", "agora-migration-base", TUNE_SERVICE)
ALLOWED_ENV = (
    "DJANGO_SECRET_KEY",
    "AGORA_ISSUER",
    "AGORA_INSTANCE_NAME",
    "AGORA_APP_DATABASE_URL",
    "MOAB_RO_DATABASE_URL",
    "MOAB_APP_DATABASE_URL",
    "CANOPY_APP_DATABASE_URL",
    "COMPOSER_API_KEY",
    "COMPOSER_MODEL",
    "COLLECTOR_VAULT_KEY",
)
REQUIRED_ENV = (
    "DJANGO_SECRET_KEY",
    "AGORA_ISSUER",
    "AGORA_APP_DATABASE_URL",
    "MOAB_RO_DATABASE_URL",
    "COMPOSER_API_KEY",
    "COMPOSER_MODEL",
)
DEPLOY_DONE = {
    "live", "canceled", "deactivated", "build_failed", "update_failed", "pre_deploy_failed",
}
JOB_DONE = {"succeeded", "failed", "canceled", "cancelled"}
MISSING_BASE = (
    "agora-migration-base is not in this Render workspace. Create that cron from "
    "render.yaml with auto-deploy off. Its build must write RENDER_GIT_COMMIT to "
    ".migration-build-sha and its start command is true. Set DATABASE_URL to the "
    "agora_migrate login. Then run this command again."
)
MISSING_WEB = (
    "agora-web is not in this Render workspace. The tune uses that service's "
    "composer settings and staged reader."
)


def release_module():
    """Load the release helper without putting this directory on the import path."""
    import importlib.util

    name = "agora_render_release_runtime"
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "release.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def handoff_plan(*, release_sha, branch, services, live_web_sha, web_contains_live, present_env_keys):
    """The ordered Render actions. Payloads and env key names only; no secret values."""
    if "agora-migration-base" not in services:
        return [{"action": "missing", "service": "agora-migration-base"}]
    if "agora-web" not in services:
        return [{"action": "missing", "service": "agora-web"}]
    base = services["agora-migration-base"]
    steps = []
    if base.get("branch") != branch:
        steps.append({"action": "set_branch", "service": "agora-migration-base", "branch": branch})
    steps.append({
        "action": "deploy", "service": "agora-migration-base", "payload": {},
        "expect": release_sha, "timeout": 1200,
    })
    steps.append({
        "action": "job", "service": "agora-migration-base",
        "command": release_module().migration_job_command(release_sha), "timeout": 900,
    })
    if base.get("branch") not in {branch, ""}:
        steps.append({
            "action": "restore_branch", "service": "agora-migration-base", "branch": base["branch"],
        })
    contained = bool(web_contains_live or not live_web_sha or live_web_sha == release_sha)
    if contained:
        steps.append({
            "action": "deploy", "service": "agora-web", "payload": {"commitId": release_sha},
            "expect": release_sha, "timeout": 1200,
        })
        steps.append({
            "action": "job", "service": "agora-web", "command": VERIFY_COMMAND, "timeout": 2700,
        })
        return steps
    steps.append({
        "action": "skip_web_deploy", "live": live_web_sha,
        "reason": "release does not contain the commit agora-web is serving",
    })
    missing = [key for key in REQUIRED_ENV if key not in present_env_keys]
    if missing:
        steps.append({"action": "missing_env", "keys": missing})
        return steps
    steps.append({
        "action": "create_tune_service", "name": TUNE_SERVICE, "branch": branch,
        "env_keys": [key for key in ALLOWED_ENV if key in present_env_keys],
    })
    steps.append({
        "action": "deploy", "service": TUNE_SERVICE, "payload": {},
        "expect": release_sha, "timeout": 1200,
    })
    steps.append({"action": "job", "service": TUNE_SERVICE, "command": VERIFY_COMMAND, "timeout": 2700})
    steps.append({"action": "delete_service", "service": TUNE_SERVICE})
    return steps


def parse_results(lines):
    found = []
    for line in lines:
        if MARKER not in line:
            continue
        try:
            payload = json.loads(line.split(MARKER, 1)[1].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("kind"):
            found.append(payload)
    return found


def missing_entries(results):
    """Entry records a finished tune job has to print. One of them is not enough."""
    entries = [item for item in results if isinstance(item, dict) and item.get("kind") == "entry"]
    missing = []
    if not any(item.get("entry") == "first_enable" for item in entries):
        missing.append("first_enable")
    for key in ("plaid", "homeassistant"):
        if not any(item.get("entry") == "auto_tune" and item.get("integration") == key for item in entries):
            missing.append(f"auto_tune {key}")
    return missing


def execute(steps, *, services, client, sha):
    """Run a plan. Secret values stay inside the client. Returns the public events."""
    events = []
    created = None
    deleted = False
    restore = None
    error = None
    try:
        for step in steps:
            action = step["action"]
            if action == "missing":
                raise SystemExit(MISSING_BASE if step["service"] == "agora-migration-base" else MISSING_WEB)
            if action == "missing_env":
                raise SystemExit(
                    "agora-web has no value for "
                    + ", ".join(step["keys"])
                    + ". The tune needs those settings on agora-web."
                )
            if action == "set_branch":
                previous = services[step["service"]]["branch"]
                if previous:
                    restore = (services[step["service"]]["id"], previous)
                client.set_branch(services[step["service"]]["id"], step["branch"])
            elif action == "restore_branch":
                client.set_branch(services[step["service"]]["id"], step["branch"])
                restore = None
            elif action == "skip_web_deploy":
                pass
            elif action == "create_tune_service":
                created = client.create_tune(services["agora-web"], step["branch"], sha)
                client.settle(created)
            elif action == "deploy":
                service_id = created if step["service"] == TUNE_SERVICE else services[step["service"]]["id"]
                if client.live_commit(service_id) != step["expect"]:
                    resource = client.deploy(service_id, step["payload"], step.get("timeout", 900))
                    built = (resource.get("commit") or {}).get("id")
                    if built != step["expect"]:
                        raise SystemExit(f"{step['service']} built {built}, not {sha}")
                    if resource.get("status") != "live":
                        raise SystemExit(f"{step['service']} deploy ended {resource.get('status')}")
            elif action == "job":
                service_id = created if step["service"] == TUNE_SERVICE else services[step["service"]]["id"]
                resource = client.job(service_id, step["command"], step.get("timeout", 900))
                events.append({"action": "job", "service": step["service"], "id": resource.get("id"), "status": resource.get("status")})
                _show(events[-1])
                if step["command"] == VERIFY_COMMAND or "verify_deployed_tunes" in step["command"]:
                    results = parse_results(client.logs(
                        services["agora-web"]["ownerId"], resource.get("id"),
                    ))
                    events.extend(results)
                    for result in results:
                        _show(result)
                    if resource.get("status") != "succeeded":
                        raise SystemExit(f"{step['service']} job ended {resource.get('status')}")
                    missing = missing_entries(results)
                    if missing:
                        raise SystemExit(
                            "incomplete evidence from the current job: missing " + ", ".join(missing)
                        )
                elif resource.get("status") != "succeeded":
                    raise SystemExit(f"{step['service']} job ended {resource.get('status')}")
                continue
            elif action == "delete_service":
                if step["service"] != TUNE_SERVICE or not created:
                    raise SystemExit("refusing to delete a service other than the temporary tune runner")
                client.delete(created)
                deleted = True
            else:
                raise SystemExit(f"unknown handoff action {action}")
            events.append({key: value for key, value in step.items() if key != "timeout"})
            _show(events[-1])
    except SystemExit as exc:
        error = exc
    finally:
        cleanup = []
        if restore is not None:
            try:
                client.set_branch(restore[0], restore[1])
            except SystemExit as exc:
                cleanup.append(str(exc))
        if created and not deleted:
            try:
                client.delete(created)
            except SystemExit as exc:
                cleanup.append(str(exc))
    if error is not None:
        extra = " ".join(cleanup)
        raise SystemExit(f"{error} {extra}".strip()) from None
    if cleanup:
        raise SystemExit(" ".join(cleanup))
    return events


def _show(event):
    print(json.dumps(event, sort_keys=True), flush=True)


def _public_render_error(raw, payload):
    """A Render error message, when it cannot carry a copied env value."""
    try:
        message = json.loads(raw).get("message") or ""
    except (json.JSONDecodeError, AttributeError, TypeError, UnicodeError):
        return ""
    if not isinstance(message, str):
        return ""
    secrets = []
    if isinstance(payload, dict):
        for item in payload.get("envVars") or []:
            if isinstance(item, dict) and item.get("value"):
                secrets.append(str(item["value"]))
        for value in payload.values():
            if isinstance(value, str) and value:
                secrets.append(value)
    if any(secret and secret in message for secret in secrets):
        return ""
    if "://" in message:
        return ""
    return " ".join(message.split())[:240]


class RenderClient:
    """Render API calls. Response bodies that may contain env values are not printed."""

    def __init__(self, opener=None):
        self.key = os.environ["RENDER_API_KEY"]
        self.opener = opener or urlopen

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"https://api.render.com/v1{path}", data=data, method=method,
            headers={
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self.opener(request, timeout=60) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = _public_render_error(exc.read(), payload)
            target = path.split("?", 1)[0]
            message = f"Render {method} {target} returned HTTP {exc.code}"
            if detail:
                message = f"{message}: {detail}"
            raise SystemExit(message) from None
        if not raw:
            return None
        return json.loads(raw)

    def list_services(self):
        found = []
        cursor = ""
        while True:
            query = urlencode([("limit", "100")] + ([("cursor", cursor)] if cursor else []))
            page = self.request("GET", f"/services?{query}") or []
            if isinstance(page, dict):
                page = page.get("items") or page.get("services") or []
            for item in page:
                service = item.get("service", item)
                found.append(service)
                cursor = item.get("cursor") or ""
            if not page or not cursor or len(page) < 100:
                break
        return found

    def deploys(self, service_id):
        page = self.request("GET", f"/services/{service_id}/deploys?limit=20") or []
        if isinstance(page, dict):
            page = [page]
        return page

    def live_commit(self, service_id):
        for item in self.deploys(service_id):
            deploy = item.get("deploy", item)
            if deploy.get("status") == "live":
                return (deploy.get("commit") or {}).get("id") or ""
        return ""

    def env_values(self, service_id):
        page = self.request("GET", f"/services/{service_id}/env-vars?limit=100") or []
        values = {}
        for item in page:
            env = item.get("envVar", item)
            key = env.get("key")
            if key:
                values[key] = env.get("value") or ""
        return values

    def set_branch(self, service_id, branch):
        self.request("PATCH", f"/services/{service_id}", {"branch": branch})

    def deploy(self, service_id, payload, timeout):
        path = f"/services/{service_id}/deploys"
        deploy_id = self.request("POST", path, payload)["id"]
        return self._wait(f"{path}/{deploy_id}", DEPLOY_DONE, timeout)

    def job(self, service_id, command, timeout):
        path = f"/services/{service_id}/jobs"
        job_id = self.request("POST", path, {"startCommand": command})["id"]
        print(json.dumps({"action": "job_started", "id": job_id, "service": service_id}), flush=True)
        return self._wait(f"{path}/{job_id}", JOB_DONE, timeout)

    def create_tune(self, web, branch, sha):
        if not re.fullmatch(r"[a-f0-9]{40}", sha or ""):
            raise SystemExit("the tune service needs the release commit")
        existing = next((service for service in self.list_services() if service.get("name") == TUNE_SERVICE), None)
        if existing:
            if existing.get("name") != TUNE_SERVICE:
                raise SystemExit("refusing to delete a service other than the temporary tune runner")
            self.delete(existing["id"])
        values = {
            key: value for key, value in self.env_values(web["id"]).items()
            if key in ALLOWED_ENV and value
        }
        values["PYTHON_VERSION"] = values.get("PYTHON_VERSION") or "3.12.12"
        created = self.request("POST", "/services", {
            "type": "cron_job",
            "name": TUNE_SERVICE,
            "ownerId": web["ownerId"],
            "repo": web.get("repo") or REPO,
            "branch": branch,
            "autoDeployTrigger": "off",
            "envVars": [{"key": key, "value": value} for key, value in sorted(values.items())],
            "serviceDetails": {
                "runtime": "python",
                "plan": "starter",
                "region": web.get("region") or "ohio",
                "schedule": "0 0 1 * *",
                "envSpecificDetails": {
                    "buildCommand": "pip install -r requirements.txt",
                    "startCommand": "true",
                },
            },
        })
        service = created.get("service", created) if isinstance(created, dict) else {}
        service_id = service.get("id") if isinstance(service, dict) else None
        if not service_id:
            leftover = next((item for item in self.list_services() if item.get("name") == TUNE_SERVICE), None)
            if leftover and leftover.get("id"):
                self.delete(leftover["id"])
            raise SystemExit("Render did not return the temporary tune service")
        return service_id

    def settle(self, service_id):
        """Wait out a deploy that creating the service already started."""
        page = self.deploys(service_id)
        if not page:
            return
        deploy = page[0].get("deploy", page[0])
        if deploy.get("status") in DEPLOY_DONE or not deploy.get("id"):
            return
        self._wait(f"/services/{service_id}/deploys/{deploy['id']}", DEPLOY_DONE, 1200)

    def delete(self, service_id):
        self.request("DELETE", f"/services/{service_id}")

    def logs(self, owner_id, job_id):
        """Poll this job until its first-enable, Plaid, and Home Assistant lines are all present.

        Render lists logs by resource, and a job id is a resource. The service id
        is not: service-wide logs include older runs. An empty or partial page is
        incomplete evidence, not a success.
        """
        if not job_id or not owner_id:
            return []
        collected = []
        for attempt in range(6):
            for message in self._job_messages(owner_id, job_id):
                if MARKER in message and message not in collected:
                    collected.append(message)
            if not missing_entries(parse_results(collected)):
                return collected
            if attempt < 5:
                time.sleep(10)
        return collected

    def _job_messages(self, owner_id, job_id):
        messages = []
        start = end = None
        for _page in range(20):
            query = [
                ("ownerId", owner_id), ("resource", job_id),
                ("direction", "backward"), ("limit", "100"),
                ("text", "HANDOFF_RESULT"),
            ]
            if start:
                query.append(("startTime", start))
            if end:
                query.append(("endTime", end))
            try:
                payload = self.request("GET", "/logs?" + urlencode(query)) or {}
            except SystemExit:
                break
            if not isinstance(payload, dict):
                break
            for item in payload.get("logs") or []:
                if not isinstance(item, dict):
                    continue
                message = item.get("message") or item.get("text") or ""
                if message:
                    messages.append(message)
            if not payload.get("hasMore"):
                break
            start = payload.get("nextStartTime") or ""
            end = payload.get("nextEndTime") or ""
            if not start and not end:
                break
        return messages

    def _wait(self, path, done, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            resource = self.request("GET", path)
            if resource.get("status") in done:
                return resource
            time.sleep(10)
        raise SystemExit(f"timed out waiting for Render {path}")


def services_by_name(raw):
    found = {}
    for service in raw:
        name = service.get("name")
        if name not in NAMED:
            continue
        if name in found:
            raise SystemExit(f"more than one Render service is named {name}")
        details = service.get("serviceDetails") or {}
        found[name] = {
            "id": service["id"],
            "branch": service.get("branch") or "",
            "region": details.get("region") or "ohio",
            "repo": service.get("repo") or REPO,
            "ownerId": service.get("ownerId") or "",
            "type": service.get("type") or "",
        }
    return found


def release_checkout():
    branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], text=True).strip()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if branch == "HEAD":
        raise SystemExit("checkout the release branch; this command will not run from a detached HEAD")
    if subprocess.check_output(["git", "status", "--porcelain"], text=True).strip():
        raise SystemExit("the release checkout has uncommitted changes")
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise SystemExit("HEAD is not a full commit SHA")
    remote = subprocess.check_output(["git", "ls-remote", "origin", f"refs/heads/{branch}"], text=True).strip()
    remote_sha = remote.split()[0] if remote else ""
    if remote_sha != sha:
        raise SystemExit(f"origin/{branch} is {remote_sha or 'missing'}; push {sha} before this command")
    return branch, sha


def web_contains(live, sha):
    if not live or live == sha:
        return True
    if subprocess.run(["git", "cat-file", "-e", f"{live}^{{commit}}"], capture_output=True).returncode != 0:
        subprocess.run(["git", "fetch", "--quiet", "origin", live], check=False)
    return subprocess.run(["git", "merge-base", "--is-ancestor", live, sha], capture_output=True).returncode == 0


def main():
    if not os.environ.get("RENDER_API_KEY"):
        raise SystemExit(
            "RENDER_API_KEY is not set. Set jungleSTEM's Render API key and run this command again."
        )
    branch, sha = release_checkout()
    client = RenderClient()
    services = services_by_name(client.list_services())
    live = ""
    present = set()
    if "agora-web" in services:
        live = client.live_commit(services["agora-web"]["id"])
        present = {
            key for key, value in client.env_values(services["agora-web"]["id"]).items()
            if key in ALLOWED_ENV and value
        }
    steps = handoff_plan(
        release_sha=sha, branch=branch, services=services, live_web_sha=live,
        web_contains_live=web_contains(live, sha), present_env_keys=present,
    )
    execute(steps, services=services, client=client, sha=sha)


if __name__ == "__main__":
    main()
