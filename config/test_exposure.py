"""Analytics exposure contract (#277).

A partner integration is not done until this check passes for it: every dataset
its poller emits is either an entity on the registered composer schema or named,
with a reason, on the exclusion registry. Emission is read from the poller, and
it has to match the poller's DATASETS catalog. The contracts CI job runs this
module. The Partner integrations page is still the #199 placeholder, so the
definition of done is this check rather than a control on that page.
"""
import importlib.util
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.commondata.collector.http import Http, Response
from apps.moab.read_models.exposure import _staged, coverage_map, dataset_badges, exposure_problems


class ExposureContractTests(SimpleTestCase):
    def test_the_current_catalog_has_no_unlisted_omission(self):
        self.assertEqual(exposure_problems(), [])

    def test_a_dataset_appended_to_the_github_poll_fails(self):
        """The omission is a Record the GitHub poller emits and its catalog does not name."""
        from apps.commondata.collector import pollers
        from apps.commondata.collector.pollers import github

        source = Path(github.__file__).read_text()
        needle = 'records = [Record(REPOSITORY_DATASET, slug, repository, snapshot=True)]'
        replacement = needle + '\n    records.append(Record("unlisted_dataset", slug, {"n": 1}))'
        self.assertEqual(source.count(needle), 1)
        mutated = source.replace(needle, replacement, 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "github_omission.py"
            path.write_text(mutated)
            name = "apps.commondata.collector.pollers.github_omission"
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
                outcome = module.poll(
                    {"GITHUB_TOKEN": "token"}, {},
                    now=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
                    timeout=(5, 30), state_cursor=None,
                    http=Http(transport=_quiet_github, timeout=(5, 30)),
                    sleep=lambda _seconds: None,
                )
                emitted = {record.dataset for record in outcome.records}
                self.assertIn("repository", emitted)
                self.assertIn("unlisted_dataset", emitted)
                with patch.dict(pollers.REGISTRY, {"github": module}):
                    problems = exposure_problems()
            finally:
                sys.modules.pop(name, None)
        self.assertIn("github.unlisted_dataset: poller emits a dataset that is not in its catalog", problems)
        self.assertIn("github.unlisted_dataset: staged dataset is neither exposed nor excluded", problems)

    def test_a_websites_entity_removed_from_the_schema_is_not_exposed(self):
        """The badge and the contract count a dataset only while its entity is registered."""
        from dataclasses import replace

        from apps.moab import integrations
        from apps.moab.read_models import websites

        current = integrations.get("websites")
        self.assertIsNotNone(current)
        trimmed = replace(current, schema=replace(
            current.schema,
            entities=tuple(entity for entity in current.schema.entities if entity.name != "dns_status"),
            relationships=tuple(
                item for item in current.schema.relationships
                if not item.source.startswith("dns_status.") and not item.target.startswith("dns_status.")
            ),
        ))
        integrations.register(trimmed)
        try:
            problems = exposure_problems()
            self.assertIn("websites.dns: staged dataset is neither exposed nor excluded", problems)
            staged, exposed = coverage_map()["websites"]
            self.assertEqual(exposed, staged - 1)
            emitted, _problems = _staged()
            badge = dataset_badges(emitted)["websites"]
            self.assertEqual(badge["value"], f"staged {staged} / exposed {exposed}")
            self.assertEqual(badge["tone"], "info")
        finally:
            websites.register()
        self.assertEqual(exposure_problems(), [])


def _quiet_github(method, url, **kwargs):
    if url.endswith("/user/repos"):
        body = [{"full_name": "junglestem/stemcell-agora"}]
    elif "/pulls" in url:
        body = []
    elif url.endswith("/branches/main"):
        body = {"commit": {"sha": "abc"}}
    elif url.endswith("/actions/runs"):
        body = {"total_count": 0, "workflow_runs": []}
    elif url.endswith("/repos/junglestem/stemcell-agora"):
        body = {
            "default_branch": "main", "full_name": "junglestem/stemcell-agora",
            "name": "stemcell-agora", "owner": {"login": "junglestem"},
        }
    else:
        raise AssertionError(url)
    return Response(200, json.dumps(body))
