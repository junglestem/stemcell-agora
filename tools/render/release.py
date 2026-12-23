"""Deploy the checked commit only after its isolated Render migration job passes."""
import json
import os
import re
import time
from urllib.request import Request, urlopen


def render(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(f"https://api.render.com/v1{path}", data=data, headers={
        "Authorization": f"Bearer {os.environ['RENDER_API_KEY']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def wait(path, success, pending, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resource = render(path)
        status = resource["status"]
        if status == success:
            return resource
        if status not in pending:
            raise SystemExit(f"Render {path} ended with {status}")
        time.sleep(10)
    raise SystemExit(f"Timed out waiting for Render {path}")


def deploy(service, payload, timeout=900):
    path = f"/services/{service}/deploys"
    deploy_id = render(path, payload)["id"]
    return wait(f"{path}/{deploy_id}", "live", {
        "created", "queued", "build_in_progress", "update_in_progress", "pre_deploy_in_progress",
    }, timeout)


def migration_job_command(commit, *, provision=False):
    """One-off command for the migration base's release artifact.

    The base build writes ``RENDER_GIT_COMMIT`` to ``.migration-build-sha``.
    The job runs as that service's ``DATABASE_URL``, the ``agora_migrate`` login,
    and only when the artifact is the commit about to roll out to web.
    """
    command = f"""test "$(cat .migration-build-sha)" = '{commit}' && """
    if provision:
        command += "python manage.py provision_db_roles && "
    command += "python manage.py migrate_agora"
    return command


def release_plan(environ):
    """The migration base, then the services deployed after its job succeeds.

    Web deploys pin ``RELEASE_SHA``. Cron deploys cannot pin a commit, so the
    plan leaves their payload empty and the caller checks the built commit.
    The migration job applies schema as ``agora_migrate`` before web starts.
    The web process runs a tune. This deployment has no bakeoff cron.
    """
    commit = environ.get("RELEASE_SHA", "")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise SystemExit("Expected a full release commit SHA")
    base = environ.get("RENDER_MIGRATION_BASE_ID", "")
    web = environ.get("RENDER_WEB_ID", "")
    if not base.startswith("crn-") or not web.startswith("srv-"):
        raise SystemExit("Configure the Render migration base and web service IDs")
    deploys = [("RENDER_WEB_ID", web, {"commitId": commit})]
    if outbox := environ.get("RENDER_OUTBOX_ID"):
        deploys.append(("RENDER_OUTBOX_ID", outbox, {}))
    return base, deploys


def main():
    commit = os.environ["RELEASE_SHA"]
    base, deploys = release_plan(os.environ)
    # Cron deploys build the latest main commit. Verify the completed build before using it.
    artifact = deploy(base, {})
    if artifact.get("commit", {}).get("id") != commit:
        raise SystemExit("Migration base built a different commit. Release the current main SHA after its CI passes.")
    command = migration_job_command(commit, provision=os.environ.get("PROVISION_DATABASE") == "true")
    path = f"/services/{base}/jobs"
    job_id = render(path, {"startCommand": command})["id"]
    print(f"Render migration job {job_id}", flush=True)
    wait(f"{path}/{job_id}", "succeeded", {"pending", "running"})

    for variable, service, payload in deploys:
        # A cron command checks the schema before it runs. Its API cannot pin a commit.
        deployed = deploy(service, payload)
        if deployed.get("commit", {}).get("id") != commit:
            raise SystemExit(f"Render {variable} deployed a different commit")


if __name__ == "__main__":
    main()
