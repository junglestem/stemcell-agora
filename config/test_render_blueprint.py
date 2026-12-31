"""render.yaml stub invariants: the resources it declares, one region, no previews, no credential value, no module flag, and
the kernel's deploy contract (issuer and key are dashboard-only, mail credentials live on the cron service alone).
Text-level checks (no YAML dependency in the app). Full schema validation is `tools/render/validate_blueprint.py`."""
import importlib.util
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

TEXT = (Path(__file__).resolve().parent.parent / "render.yaml").read_text()
CODE = "\n".join(line.split("#", 1)[0].rstrip() for line in TEXT.splitlines())  # comments stripped


class RenderBlueprintStubTests(SimpleTestCase):
    def test_the_file_says_it_is_a_stub(self):
        self.assertIn("*** STUB ***", TEXT)

    def test_the_expected_resources_exist(self):
        self.assertEqual(re.findall(r"^  - type: (\w+)", CODE, re.M), ["web", "worker", "keyvalue", "pserv", "cron", "cron"])
        self.assertEqual(re.findall(r"^  - name: (agora-\S+)", CODE, re.M), ["agora-shared", "agora-db"])
        self.assertIn('postgresMajorVersion: "16"', CODE)  # the version CI runs against
        self.assertIn("ipAllowList: []", CODE)  # private network only
        self.assertRegex(CODE, r"(?m)^  - type: keyvalue\n    name: agora-kv\n")
        self.assertIn("maxmemoryPolicy: noeviction", CODE)  # a queue must not drop entries when memory is tight

    def test_the_breakglass_path_is_dashboard_only(self):
        self.assertRegex(CODE, r"- key: BREAKGLASS_LOGIN_PATH\n\s+sync: false")  # never the public default, never a value in the repo

    def test_web_serves_core_and_checks_health(self):
        self.assertIn("startCommand: python manage.py migrate --check --database agora_app && gunicorn config.wsgi:application --bind 0.0.0.0:$PORT", CODE)
        self.assertIn("--logger-class config.sharelog.ShareLogger", service_block("agora-web"))
        self.assertIn("--config python:config.gunicorn", service_block("agora-web"))
        self.assertIn("healthCheckPath: /healthz", CODE)
        self.assertIn('autoDeployTrigger: "off"', service_block("agora-web"))
        self.assertRegex(CODE, r"- key: AGORA_APP_DATABASE_URL\n\s+sync: false")

    def test_one_region_and_no_previews(self):
        self.assertEqual(set(re.findall(r"^\s+region: (\S+)", CODE, re.M)), {"ohio"})
        self.assertNotRegex(CODE, r"(?m)^\s*previews:")

    def test_no_credential_values_and_no_module_flags(self):
        self.assertNotIn("postgres://", CODE)
        self.assertNotRegex(CODE, r"(sk-|ghp_|github_pat_|gho_)")
        self.assertIn("generateValue: true", CODE)
        literals = dict(re.findall(r"- key: (\w+)\n\s+value: (.+)", CODE))
        self.assertEqual(
            literals,
            {"DJANGO_DEBUG": '"false"', "PYTHON_VERSION": '"3.12.12"', "EMAIL_USE_TLS": '"0"', "EMAIL_HOST_USER": "agora", "AGORA_PROCESS_ROLE": "collector"},
        )  # (python version repeats per service; dict keeps one). The two EMAIL_ literals are public facts: the relay identity name and TLS off on the private listener. AGORA_PROCESS_ROLE names the collector process; it is not a secret.
        self.assertNotRegex(CODE.lower(), r"admin_password|default_admin|install(ed)?_apps|enable_[a-z_]*module")


def service_block(name: str) -> str:
    match = re.search(rf"(?ms)^  - type: \w+\n    name: {name}\n(.*?)(?=^  - type: |^databases:)", CODE)
    return match.group(1)


class KernelDeployContractTests(SimpleTestCase):
    def test_issuer_key_and_clients_are_dashboard_only_values(self):
        web = service_block("agora-web")
        for key in ("AGORA_ISSUER", "OIDC_RSA_PRIVATE_KEY", "OIDC_CLIENTS_FILE", "BREAKGLASS_ALERT_TO"):
            self.assertRegex(web, rf"- key: {key}[^\n]*\n\s+sync: false", key)

    def test_pre_deploy_checks_schema_and_runtime_roles_before_applying_clients(self):
        web = service_block("agora-web")
        command = re.search(r"preDeployCommand: (.+)", web).group(1)
        steps = [s.strip() for s in command.split("&&")]
        self.assertEqual(steps, ["python manage.py migrate --check --database agora_app", "python manage.py verify_db_roles --aliases", "python manage.py sync_oidc_clients --vault-only", "python manage.py check --deploy --fail-level ERROR"])

    def test_the_cron_drains_the_outbox_to_the_relay_and_alone_holds_agoras_relay_credential(self):
        cron, web = service_block("agora-outbox"), service_block("agora-web")
        self.assertIn('schedule: "* * * * *"', cron)
        self.assertIn("python manage.py send_outbox", cron)
        self.assertIn("python manage.py evaluate_thresholds", cron)
        for key in ("EMAIL_HOST", "EMAIL_PORT", "EMAIL_USE_TLS", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "EMAIL_FROM"):
            self.assertRegex(cron, rf"- key: {key}\b")
            self.assertNotIn(key, web)
        # the send target is the relay's private address, wired by Render from the relay service, never typed in
        for key in ("EMAIL_HOST", "EMAIL_PORT"):
            self.assertRegex(cron, rf"- key: {key}\n\s+fromService:\n\s+type: pserv\n\s+name: agora-relay\n\s+property: (host|port)")
        self.assertRegex(cron, r"- key: EMAIL_HOST_USER[^\n]*\n\s+value: agora\n")  # Agora's identity at the relay
        self.assertRegex(cron, r"- key: EMAIL_HOST_PASSWORD[^\n]*\n\s+sync: false")  # its own generated credential, never a value here

    def test_the_relay_is_a_private_service_in_the_worker_tier(self):
        relay = service_block("agora-relay")
        self.assertRegex(TEXT, r"(?m)^  - type: pserv\n    name: agora-relay\n")  # private: Render gives a pserv no public URL
        self.assertIn("startCommand: python -m relay", relay)
        self.assertNotRegex(relay, r"healthCheckPath|domains:|customDomain")  # nothing public is attached to it
        self.assertNotRegex(relay, r"DATABASE_URL|fromDatabase|fromGroup")  # no database, no shared env group

    def test_graph_email_is_declared_on_the_relay_only(self):
        relay = service_block("agora-relay")
        for key in ("GRAPH_EMAIL_TENANT_ID", "GRAPH_EMAIL_CLIENT_ID", "GRAPH_EMAIL_CLIENT_SECRET", "GRAPH_EMAIL_USER_ID"):
            self.assertRegex(relay, rf"- key: {key}\b[^\n]*\n\s+sync: false", key)  # dashboard/pipeline-only, never a value in the repo
        self.assertEqual(CODE.count("GRAPH_EMAIL"), 4)  # nowhere else in the file: no other service, no env group
        group = re.search(r"(?ms)^envVarGroups:\n(.*?)^services:", CODE).group(1)
        self.assertNotRegex(group, r"GRAPH_EMAIL|RELAY_CREDENTIAL")
        for name in ("agora-web", "agora-outbox"):
            self.assertNotRegex(service_block(name), r"GRAPH_EMAIL|RELAY_CREDENTIAL", name)

    def test_each_submitting_service_has_its_own_credential_variable_and_none_has_a_value(self):
        relay = service_block("agora-relay")
        for identity in ("AGORA", "CANOPY"):
            self.assertRegex(relay, rf"- key: RELAY_CREDENTIAL_{identity}\n\s+sync: false")
        self.assertNotRegex(CODE, r"RELAY_CREDENTIAL_\w+\n\s+(value|generateValue)")

    def test_the_web_process_holds_the_tune_settings_and_does_not_apply_schema(self):
        web = service_block("agora-web")
        self.assertIn("python manage.py migrate --check --database agora_app", web)
        self.assertNotIn("migrate_agora", web)
        self.assertNotIn("run_model_bakeoff", web)
        for key in ("AGORA_APP_DATABASE_URL", "MOAB_RO_DATABASE_URL", "COMPOSER_API_KEY", "COMPOSER_MODEL"):
            self.assertRegex(web, rf"- key: {key}\n\s+sync: false", key)
        self.assertNotIn("agora-model-bakeoff", CODE)
        base = service_block("agora-migration-base")
        self.assertRegex(base, r"- key: DATABASE_URL\n\s+sync: false")

    def test_collector_checks_its_schema_and_uses_only_its_own_credentials(self):
        worker = service_block("agora-collector")
        self.assertIn("startCommand: python manage.py migrate --check --database agora_collector"
                      " && python manage.py run_collector", worker)
        self.assertIn("fromGroup: agora-shared", worker)
        self.assertEqual(re.findall(r"- key: (\w+)\n\s+sync: false", worker), [
            "AGORA_COLLECTOR_DATABASE_URL", "AGORA_ISSUER", "COLLECTOR_VAULT_KEY",
        ])
        self.assertRegex(worker, r"- key: AGORA_PROCESS_ROLE\n\s+value: collector\n")
        self.assertRegex(worker, r"- key: REDIS_URL\n\s+fromService:\n\s+type: keyvalue\n\s+name: agora-kv\n\s+property: connectionString")

    def test_collector_redis_is_not_given_to_web_outbox_or_relay(self):
        for name in ("agora-web", "agora-outbox", "agora-relay"):
            self.assertNotRegex(service_block(name), r"REDIS|AGORA_PROCESS_ROLE", name)
        group = re.search(r"(?ms)^envVarGroups:\n(.*?)^services:", CODE).group(1)
        self.assertNotRegex(group, r"REDIS|AGORA_PROCESS_ROLE")

    def test_no_secret_or_break_glass_credential_is_declared_anywhere(self):
        self.assertNotRegex(CODE, r"BREAKGLASS_PASSWORD|AGORA_BOOTSTRAP_PASSWORD|OIDC_CLIENT_SECRET")


ROOT = Path(__file__).resolve().parent.parent
SHA = "a" * 40


def release_module():
    spec = importlib.util.spec_from_file_location(
        "agora_render_release", ROOT / "tools" / "render" / "release.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def handoff_module():
    spec = importlib.util.spec_from_file_location(
        "agora_render_handoff", ROOT / "tools" / "render" / "verify_handoff.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _handoff_line(entry, integration):
    payload = {
        "applied": True, "entry": entry, "integration": integration, "kind": "entry",
        "winner": "anthropic/claude-sonnet-4.6",
    }
    return "HANDOFF_RESULT " + json.dumps(payload, sort_keys=True, separators=(",", ":"))


COMPLETE_HANDOFF_LOGS = (
    _handoff_line("first_enable", "square"),
    _handoff_line("auto_tune", "plaid"),
    _handoff_line("auto_tune", "homeassistant"),
)
PLAID_ONLY = (
    'HANDOFF_RESULT {"applied":true,"entry":"auto_tune","integration":"plaid","kind":"entry",'
    '"winner":"anthropic/claude-sonnet-4.6"}'
)


class _LogResponse:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _JobLogClient:
    """Render HTTP fake. The current job's log resource is separate from agora-web."""

    def __init__(self, job_pages):
        self.job_pages = list(job_pages)
        self.resources = []
        self.calls = 0
        self._last = {"hasMore": False, "logs": []}

    def __call__(self, request, timeout=60):
        path = request.full_url.split("?", 1)[0]
        if path.endswith("/jobs") and request.get_method() == "POST":
            return _LogResponse(json.dumps({"id": "job-current"}).encode())
        if path.endswith("/jobs/job-current"):
            return _LogResponse(json.dumps({"id": "job-current", "status": "succeeded"}).encode())
        if path.endswith("/logs"):
            from urllib.parse import parse_qs, urlparse

            resource = parse_qs(urlparse(request.full_url).query).get("resource", [])
            self.resources.append(resource)
            self.calls += 1
            if resource == ["srv-web"]:
                body = {"hasMore": False, "logs": [{"message": PLAID_ONLY}]}
            elif resource == ["job-current"]:
                page = self.job_pages.pop(0) if self.job_pages else self._last
                body = page
            else:
                body = {"hasMore": False, "logs": []}
            self._last = body
            return _LogResponse(json.dumps(body).encode())
        raise AssertionError(path)


class _HandoffFake:
    def __init__(self, sha):
        self.sha = sha
        self.live = {}
        self.calls = []

    def set_branch(self, service_id, branch):
        self.calls.append(("branch", service_id, branch))

    def live_commit(self, service_id):
        return self.live.get(service_id, "")

    def deploy(self, service_id, payload, timeout):
        self.calls.append(("deploy", service_id, dict(payload)))
        self.live[service_id] = self.sha
        return {"status": "live", "commit": {"id": self.sha}}

    def job(self, service_id, command, timeout):
        self.calls.append(("job", service_id, command))
        return {"id": f"job-{len(self.calls)}", "status": "succeeded"}

    def logs(self, owner_id, job_id):
        return list(COMPLETE_HANDOFF_LOGS)

    def create_tune(self, web, branch, sha):
        self.calls.append(("create", branch))
        return "crn-tune"

    def settle(self, service_id):
        self.calls.append(("settle", service_id))

    def delete(self, service_id):
        self.calls.append(("delete", service_id))


class ReleasePathTests(SimpleTestCase):
    def test_the_release_deploys_web_after_the_migration_job(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
        source = (ROOT / "tools" / "render" / "release.py").read_text()
        self.assertNotIn("RENDER_BAKEOFF_ID", workflow)
        self.assertLess(source.index("migrate_agora"), source.index("for variable, service, payload in deploys"))
        base, deploys = release_module().release_plan({
            "RELEASE_SHA": SHA,
            "RENDER_MIGRATION_BASE_ID": "crn-base",
            "RENDER_WEB_ID": "srv-web",
            "RENDER_OUTBOX_ID": "crn-outbox",
            "RENDER_BAKEOFF_ID": "crn-bakeoff",
        })
        self.assertEqual(base, "crn-base")
        self.assertEqual(deploys, [
            ("RENDER_WEB_ID", "srv-web", {"commitId": SHA}),
            ("RENDER_OUTBOX_ID", "crn-outbox", {}),
        ])

    def test_the_outbox_cron_stays_optional_and_a_bakeoff_cron_is_not_deployed(self):
        plan = release_module().release_plan
        with self.assertRaises(SystemExit) as missing:
            plan({
                "RELEASE_SHA": SHA,
                "RENDER_MIGRATION_BASE_ID": "crn-base",
            })
        self.assertIn("migration base", str(missing.exception))
        _base, deploys = plan({
            "RELEASE_SHA": SHA,
            "RENDER_MIGRATION_BASE_ID": "crn-base",
            "RENDER_WEB_ID": "srv-web",
            "RENDER_BAKEOFF_ID": "crn-bakeoff",
        })
        self.assertEqual([name for name, _service, _payload in deploys], ["RENDER_WEB_ID"])

    def test_the_github_web_rollout_checks_schema_after_the_migration_role(self):
        docs = (ROOT / "docs" / "deploy.md").read_text()
        section = docs.split("## Model bakeoff", 1)[1].split("\n## ", 1)[0]
        command = release_module().migration_job_command(SHA)
        self.assertEqual(
            command,
            f"""test "$(cat .migration-build-sha)" = '{SHA}' && python manage.py migrate_agora""",
        )
        self.assertIn("python manage.py provision_db_roles && ", release_module().migration_job_command(SHA, provision=True))
        self.assertIn("python manage.py migrate_agora", section)
        self.assertIn("agora_migrate", section)
        self.assertIn("agora-migration-base", section)
        self.assertIn(".migration-build-sha", section)
        self.assertIn("one-off job", section)
        self.assertIn("release artifact", section)
        self.assertIn('test "$(cat .migration-build-sha)" = \'<release sha>\' && python manage.py migrate_agora', section)
        self.assertLess(section.index("python manage.py migrate_agora"), section.index("Deploy that same commit to `agora-web`"))
        self.assertIn("migrate --check", section)
        self.assertNotIn("agora-model-bakeoff", section)
        self.assertIn("python3 tools/render/verify_handoff.py", section)
        self.assertIn("verify_deployed_tunes", section)
        self.assertIn("HANDOFF_RESULT", section)
        web = service_block("agora-web")
        self.assertIn("migrate --check --database agora_app", web)
        self.assertNotIn("migrate_agora", web)

    def test_the_operator_handoff_migrates_before_it_tunes_and_does_not_pin_a_cron(self):
        module = handoff_module()
        services = {
            "agora-migration-base": {"id": "crn-base", "branch": "main", "ownerId": "tea-1"},
            "agora-web": {"id": "srv-web", "branch": "main", "ownerId": "tea-1", "region": "ohio"},
        }
        present = set(module.REQUIRED_ENV)
        behind = module.handoff_plan(
            release_sha=SHA, branch="feat/345-model-bakeoff", services=services,
            live_web_sha="b" * 40, web_contains_live=False, present_env_keys=present,
        )
        deploys = [step for step in behind if step["action"] == "deploy"]
        self.assertEqual([step["service"] for step in deploys], ["agora-migration-base", "agora-tune-verify"])
        self.assertEqual(deploys[0]["payload"], {})
        self.assertNotIn("commitId", deploys[0]["payload"])
        jobs = [step for step in behind if step["action"] == "job"]
        self.assertLess(behind.index(jobs[0]), behind.index(jobs[1]))
        self.assertEqual(jobs[0]["command"], module.release_module().migration_job_command(SHA))
        self.assertEqual(jobs[1]["command"], "python manage.py verify_deployed_tunes")
        self.assertEqual(behind[-1], {"action": "delete_service", "service": "agora-tune-verify"})
        self.assertNotIn("srv-web", [step["service"] for step in deploys])
        contained = module.handoff_plan(
            release_sha=SHA, branch="feat/345-model-bakeoff", services=services,
            live_web_sha="c" * 40, web_contains_live=True, present_env_keys=present,
        )
        web = next(step for step in contained if step["action"] == "deploy" and step["service"] == "agora-web")
        self.assertEqual(web["payload"], {"commitId": SHA})
        self.assertNotIn("agora-tune-verify", [step.get("service") for step in contained])
        self.assertEqual(
            module.handoff_plan(
                release_sha=SHA, branch="feat/345-model-bakeoff", services={"agora-web": services["agora-web"]},
                live_web_sha="", web_contains_live=False, present_env_keys=present,
            ),
            [{"action": "missing", "service": "agora-migration-base"}],
        )
        missing_env = module.handoff_plan(
            release_sha=SHA, branch="feat/345-model-bakeoff", services=services,
            live_web_sha="b" * 40, web_contains_live=False, present_env_keys=set(),
        )
        self.assertEqual(missing_env[-1]["action"], "missing_env")
        self.assertIn("COMPOSER_API_KEY", missing_env[-1]["keys"])
        self.assertIn("MOAB_RO_DATABASE_URL", missing_env[-1]["keys"])
        secret = "composer-secret-value"
        fake = _HandoffFake(SHA)
        events = module.execute(behind, services={
            **services,
            "agora-web": {**services["agora-web"], "COMPOSER_API_KEY": secret},
        }, client=fake, sha=SHA)
        rendered = json.dumps(events)
        self.assertNotIn(secret, rendered)
        self.assertIn("plaid", rendered)
        self.assertIn("first_enable", rendered)
        self.assertIn("homeassistant", rendered)
        self.assertEqual(
            [step["service"] for step in events if step.get("action") == "job"],
            ["agora-migration-base", "agora-tune-verify"],
        )
        self.assertEqual(fake.calls[-1], ("delete", "crn-tune"))
        self.assertEqual([call[2] for call in fake.calls if call[0] == "deploy"], [{}, {}])
        self.assertIn(("settle", "crn-tune"), fake.calls)

    def test_a_failed_tune_deletes_the_runner_and_hides_copied_settings(self):
        module = handoff_module()
        secret = "postgres://moab_ro:secret@db/moab"
        self.assertEqual(module._public_render_error(
            json.dumps({"message": f"cannot use {secret}"}).encode(),
            {"envVars": [{"key": "MOAB_RO_DATABASE_URL", "value": secret}]},
        ), "")
        self.assertEqual(
            module._public_render_error(json.dumps({"message": "runtime is required"}).encode(), {}),
            "runtime is required",
        )
        services = {
            "agora-migration-base": {"id": "crn-base", "branch": "feat/345-model-bakeoff", "ownerId": "tea-1"},
            "agora-web": {"id": "srv-web", "branch": "main", "ownerId": "tea-1"},
        }
        steps = module.handoff_plan(
            release_sha=SHA, branch="feat/345-model-bakeoff", services=services,
            live_web_sha="b" * 40, web_contains_live=False, present_env_keys=set(module.REQUIRED_ENV),
        )
        fake = _HandoffFake(SHA)

        def job(service_id, command, timeout):
            fake.calls.append(("job", service_id, command))
            status = "failed" if "verify_deployed_tunes" in command else "succeeded"
            return {"id": "job-tune", "status": status}

        fake.job = job
        with self.assertRaises(SystemExit) as caught:
            module.execute(steps, services={
                **services, "agora-web": {**services["agora-web"], "COMPOSER_API_KEY": secret},
            }, client=fake, sha=SHA)
        self.assertIn("failed", str(caught.exception))
        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(fake.calls[-1], ("delete", "crn-tune"))

    def test_empty_job_logs_do_not_accept_an_older_service_line(self):
        module = handoff_module()
        services = {"agora-web": {"id": "srv-web", "ownerId": "tea-1", "branch": "main"}}
        steps = [{
            "action": "job", "service": "agora-web", "command": module.VERIFY_COMMAND, "timeout": 30,
        }]
        empty = _JobLogClient([{"hasMore": False, "logs": []}])
        with patch.dict(os.environ, {"RENDER_API_KEY": "render-test-key"}), patch.object(module.time, "sleep"):
            client = module.RenderClient(opener=empty)
            with self.assertRaises(SystemExit) as caught:
                module.execute(steps, services=services, client=client, sha=SHA)
        message = str(caught.exception)
        self.assertIn("incomplete evidence", message)
        self.assertIn("first_enable", message)
        self.assertIn("auto_tune homeassistant", message)
        self.assertNotIn("render-test-key", message)
        self.assertTrue(empty.resources)
        self.assertTrue(all(resource == ["job-current"] for resource in empty.resources))
        self.assertNotIn(["srv-web"], empty.resources)

        # One entry from this job is still incomplete. The older service line is not read.
        partial = _JobLogClient([{"hasMore": False, "logs": [{"message": PLAID_ONLY}]}])
        with patch.dict(os.environ, {"RENDER_API_KEY": "render-test-key"}), patch.object(module.time, "sleep"):
            client = module.RenderClient(opener=partial)
            with self.assertRaises(SystemExit) as partial_exit:
                module.execute(steps, services=services, client=client, sha=SHA)
        self.assertIn("incomplete evidence", str(partial_exit.exception))
        self.assertIn("first_enable", str(partial_exit.exception))
        self.assertNotIn(["srv-web"], partial.resources)

        # The rest of this job's lines can arrive on later polls.
        paged = _JobLogClient([
            {"hasMore": False, "logs": [{"message": COMPLETE_HANDOFF_LOGS[0]}]},
            {"hasMore": False, "logs": [{"message": COMPLETE_HANDOFF_LOGS[1]}]},
            {"hasMore": False, "logs": [{"message": COMPLETE_HANDOFF_LOGS[2]}]},
        ])
        with patch.dict(os.environ, {"RENDER_API_KEY": "render-test-key"}), patch.object(module.time, "sleep"):
            client = module.RenderClient(opener=paged)
            events = module.execute(steps, services=services, client=client, sha=SHA)
        rendered = json.dumps(events)
        self.assertIn("first_enable", rendered)
        self.assertIn("plaid", rendered)
        self.assertIn("homeassistant", rendered)
        self.assertEqual(paged.calls, 3)
        self.assertTrue(all(resource == ["job-current"] for resource in paged.resources))
