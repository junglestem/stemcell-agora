"""The recertification command scores enabled collector rows and leaves preferences as it found them."""
import json
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.commondata.collector.pollers import github
from apps.commondata.collector.stage import Record, stage_records
from apps.moab import integrations, smart_board
from apps.moab.boards.models import UserPreference
from apps.moab.composer_client import Completion, ProviderError
from apps.moab.read_models import staged
from apps.moab.recertify import _policy_id, certify, render
from apps.tenancy import services as tenancy
from config.testkit import World, member

HOST_SETTINGS = {"COMPOSER_API_KEY": "test-key", "COMPOSER_MODEL": "test/model"}
REPLY = {
    "interpretation": "Show data",
    "queries": [{"id": "results", "entity": "repository", "select": ["name", "full_name"]}],
    "lang": 'root = Stack([table])\ntable = DataTable("Repositories", "results", ["name", "full_name"])',
}
NARROW = {
    **REPLY,
    "queries": [{
        "id": "results", "entity": "repository", "select": ["name", "full_name"],
        "where": [{"field": "name", "op": "eq", "value": "missing"}],
    }],
}
ENRICHED = {
    **REPLY,
    "lang": (
        'root = Stack([title, table])\n'
        'title = SectionTitle("Overview")\n'
        'table = DataTable("Repositories", "results", ["name", "full_name"])'
    ),
}
NARROW_ENRICHED = {**NARROW, "lang": ENRICHED["lang"]}


def _stage(key, records):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT org_node_id, rbac_domain, public, target_scope
            FROM collector_integration WHERE integration_key = %s
        """, [key])
        node, domain, public, scope = cursor.fetchone()
        if isinstance(scope, str):
            scope = json.loads(scope)
        stage_records(cursor, {
            "key": key, "org_node_id": node, "rbac_domain": domain, "public": public,
            "target_scope": scope or {}, "secrets": [],
        }, records, timezone.now())


def _enable(key):
    with connection.cursor() as cursor:
        cursor.execute("UPDATE collector_integration SET enabled = false")
        cursor.execute(
            "UPDATE collector_integration SET enabled = true WHERE integration_key = %s",
            [key],
        )


def _github_records():
    records = []
    for dataset in github.DATASETS:
        payload = {"ok": True}
        if dataset == "repository":
            payload = {
                "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
                "description": "Agora", "default_branch": "main", "private": False,
            }
        records.append(Record(dataset, "one", payload, scope={"account": "junglestem"}))
    return records


def _stored(user):
    values = UserPreference.objects.filter(user_sub=str(user.pk)).values_list("values", flat=True).first()
    return None if values is None else dict(values)


def _save_preferences(user, values):
    UserPreference.objects.create(user_sub=str(user.pk), values=dict(values))


def _complete(messages, *, assisted_reply=None):
    content = messages[0]["content"]
    assisted = "## Enrichment\n" in content
    if assisted:
        assert "smart dashboard" in content
    else:
        assert "Follow the user's query literally" in content
        assert "## Enrichment\n" not in content
    if assisted and assisted_reply is not None:
        reply = assisted_reply
    elif assisted:
        reply = ENRICHED
    else:
        reply = REPLY
    return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)


@override_settings(**HOST_SETTINGS)
class RecertifyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())

    def setUp(self):
        member(self.world.olive, self.world.acme, "reader-recert@acme.example")
        _enable("github")

    def _open_reads(self):
        return (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )

    def _run(self, complete):
        policies = []
        real_generate = integrations.generate

        def generate(*args, **kwargs):
            policies.append(kwargs.get("policy"))
            return real_generate(*args, **kwargs)

        patches = self._open_reads()
        with patches[0], patches[1], patches[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ), patch("apps.moab.integrations.generate", side_effect=generate):
            return certify(), policies

    def _facts(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM facts_fact")
            return cursor.fetchone()[0]

    def test_a_fresh_integration_certifies_through_both_read_modes(self):
        _stage("github", _github_records())
        seen = []

        def complete(messages):
            seen.append("## Enrichment\n" in messages[0]["content"])
            return _complete(messages)

        before = self._facts()
        prompt = smart_board.generation_policy(self.world.olive, assisted=True)
        self.assertIsNone(_stored(self.world.olive))
        report, policies = self._run(complete)
        text = render(report)
        names = {check.name: check for check in report.rows[0].checks}

        self.assertEqual(seen, [False, False, True])
        self.assertEqual(policies, [None, prompt])
        self.assertIn("smart dashboard", prompt)
        self.assertEqual(names["literal"].evidence["policy_source"], "literal")
        self.assertEqual(names["literal"].evidence["policy_id"], "literal")
        self.assertEqual(names["assisted"].evidence["policy_source"], "assist")
        self.assertEqual(names["assisted"].evidence["policy_id"], _policy_id(prompt))
        self.assertTrue(names["assisted"].evidence["smart_board"])
        self.assertEqual([row.key for row in report.rows], ["github"])
        self.assertGreater(report.disabled, 0)
        self.assertEqual(report.owner_id, str(self.world.olive.pk))
        self.assertEqual(report.owner_email, self.world.olive.email)
        self.assertTrue(report.rows[0].certified, text)
        self.assertEqual(self._facts(), before)
        self.assertIsNone(_stored(self.world.olive))
        self.assertIn("| github | PASS | PASS | PASS | PASS | CERTIFIED |", text)
        self.assertIn("Latest capture", text)
        self.assertNotIn("none", text.split("Latest capture", 1)[1].split(".", 1)[0])
        self.assertIn(f"Policy assist {_policy_id(prompt)}", text)

        out = StringIO()
        with self._open_reads()[0], self._open_reads()[1], self._open_reads()[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ):
            call_command("recertify_integrations", stdout=out)
        self.assertIn("| github | PASS | PASS | PASS | PASS | CERTIFIED |", out.getvalue())
        self.assertIsNone(_stored(self.world.olive))

    def test_no_staged_rows_fail_the_staging_check(self):
        report, _policies = self._run(lambda messages: _complete(messages))
        staging = report.rows[0].checks[0]
        self.assertEqual(staging.name, "staging")
        self.assertFalse(staging.passed)
        self.assertEqual(staging.evidence["api"], "Broken")
        self.assertTrue(any("never staged" in issue for issue in staging.evidence["dataset_issues"]))
        self.assertFalse(report.rows[0].certified)
        self.assertIsNone(_stored(self.world.olive))

    def test_an_empty_assisted_read_fails_that_check_only(self):
        _stage("github", _github_records())
        _save_preferences(self.world.olive, {"theme": "dark", "smart_board": False})
        before = _stored(self.world.olive)
        facts = self._facts()
        prompt = smart_board.generation_policy(self.world.olive, assisted=True)
        self.assertIsNone(smart_board.generation_policy(self.world.olive))

        def complete(messages):
            content = messages[0]["content"]
            enrichment = "## Enrichment\n" in content
            calls.append(enrichment)
            # Each certification asks literal, then assisted. The assisted data
            # read is the second literal prompt; the enrichment keeps those queries
            # and appends a view, so only the empty rows fail that check.
            if enrichment:
                return Completion(json.dumps(NARROW_ENRICHED), "test/model", 0, 0, 0, None)
            if calls.count(False) % 2 == 0:
                return Completion(json.dumps(NARROW), "test/model", 0, 0, 0, None)
            return _complete(messages)

        calls = []
        report, policies = self._run(complete)
        names = {check.name: check for check in report.rows[0].checks}
        self.assertEqual(policies, [None, prompt])
        self.assertTrue(names["staging"].passed)
        self.assertTrue(names["literal"].passed, names["literal"].evidence)
        self.assertFalse(names["assisted"].passed, names["assisted"].evidence)
        self.assertEqual(names["assisted"].evidence["rows"], 0)
        self.assertEqual(names["assisted"].evidence["outcome"], "zero")
        self.assertEqual(names["assisted"].evidence["policy_source"], "assist")
        self.assertTrue(names["assisted"].evidence["smart_board"])
        self.assertTrue(names["assisted"].evidence["policy_applied"])
        self.assertTrue(names["exposure"].passed)
        self.assertFalse(report.rows[0].certified)
        self.assertEqual(_stored(self.world.olive), before)
        self.assertEqual(self._facts(), facts)

        out = StringIO()
        with self._open_reads()[0], self._open_reads()[1], self._open_reads()[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ):
            with self.assertRaises(CommandError) as caught:
                call_command("recertify_integrations", stdout=out)
        self.assertIn("failed certification", str(caught.exception))
        self.assertIn("| github | PASS | PASS | FAIL | PASS | FAIL |", out.getvalue())
        self.assertEqual(_stored(self.world.olive), before)

    def test_a_read_that_raises_is_a_failed_check_and_the_preference_stays(self):
        _stage("github", _github_records())
        _save_preferences(self.world.olive, {"theme": "dark", "smart_board": False})
        before = _stored(self.world.olive)
        with self._open_reads()[0], self._open_reads()[1], self._open_reads()[2], patch(
            "apps.moab.integrations.generate", side_effect=RuntimeError("boom"),
        ):
            report = certify()
        names = {check.name: check for check in report.rows[0].checks}
        self.assertTrue(names["staging"].passed)
        self.assertEqual(names["literal"].evidence["error"], "RuntimeError")
        self.assertFalse(names["literal"].passed)
        self.assertFalse(names["assisted"].passed)
        self.assertEqual(_stored(self.world.olive), before)

    def test_a_literal_fallback_cannot_produce_an_assisted_pass(self):
        _stage("github", _github_records())
        tenancy.setting_versions(tenancy.deployment_tenant(), tenancy.SMART_BOARD_POLICY).update(
            text=json.dumps({"profile": "lang", "template": "board", "version": 1}),
        )
        _save_preferences(self.world.olive, {"theme": "dark", "smart_board": True})
        before = _stored(self.world.olive)
        self.assertIsNone(smart_board.generation_policy(self.world.olive, assisted=True))

        report, policies = self._run(lambda messages: _complete(messages))
        names = {check.name: check for check in report.rows[0].checks}
        text = render(report)
        assisted_line = next(line for line in text.splitlines() if line.startswith("- assisted:"))

        self.assertEqual(policies, [None, None])
        self.assertTrue(names["literal"].passed, names["literal"].evidence)
        self.assertGreater(names["assisted"].evidence["rows"], 0)
        self.assertEqual(names["assisted"].evidence["policy_source"], "literal")
        self.assertEqual(names["assisted"].evidence["policy_id"], "literal")
        self.assertFalse(names["assisted"].evidence["policy_applied"])
        self.assertFalse(names["assisted"].evidence["smart_board"])
        self.assertFalse(names["assisted"].passed)
        self.assertFalse(report.rows[0].certified)
        self.assertIn("FAIL", assisted_line)
        self.assertIn("Smart Board off", assisted_line)
        self.assertIn("Policy literal", assisted_line)
        self.assertNotIn("Smart Board on", text)
        self.assertEqual(_stored(self.world.olive), before)

    def test_an_enrichment_failure_after_literal_rows_cannot_produce_an_assisted_pass(self):
        _stage("github", _github_records())
        _save_preferences(self.world.olive, {"theme": "dark", "smart_board": True})
        before = _stored(self.world.olive)
        prompt = smart_board.generation_policy(self.world.olive, assisted=True)
        self.assertIn("smart dashboard", prompt)

        def complete(messages):
            if "## Enrichment\n" in messages[0]["content"]:
                raise ProviderError("HTTPError", status=502)
            return _complete(messages)

        report, policies = self._run(complete)
        names = {check.name: check for check in report.rows[0].checks}
        text = render(report)
        assisted_line = next(line for line in text.splitlines() if line.startswith("- assisted:"))

        self.assertEqual(policies, [None, prompt])
        self.assertTrue(names["literal"].passed, names["literal"].evidence)
        self.assertTrue(names["staging"].passed)
        self.assertTrue(names["exposure"].passed)
        self.assertGreater(names["assisted"].evidence["rows"], 0)
        self.assertEqual(names["assisted"].evidence["outcome"], "matched")
        self.assertEqual(names["assisted"].evidence["refusal"], "")
        self.assertEqual(names["assisted"].evidence["policy_source"], "literal")
        self.assertEqual(names["assisted"].evidence["policy_id"], _policy_id(prompt))
        self.assertFalse(names["assisted"].evidence["policy_applied"])
        self.assertFalse(names["assisted"].evidence["smart_board"])
        self.assertFalse(names["assisted"].passed)
        self.assertFalse(report.rows[0].certified)
        self.assertIn("| github | PASS | PASS | FAIL | PASS | FAIL |", text)
        self.assertIn("FAIL", assisted_line)
        self.assertIn("Smart Board off", assisted_line)
        self.assertIn("Policy literal", assisted_line)
        self.assertNotIn("Smart Board on", text)
        self.assertEqual(_stored(self.world.olive), before)

        out = StringIO()
        with self._open_reads()[0], self._open_reads()[1], self._open_reads()[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ):
            with self.assertRaises(CommandError) as caught:
                call_command("recertify_integrations", stdout=out)
        self.assertIn("failed certification", str(caught.exception))
        self.assertIn("| github | PASS | PASS | FAIL | PASS | FAIL |", out.getvalue())
        self.assertEqual(_stored(self.world.olive), before)
