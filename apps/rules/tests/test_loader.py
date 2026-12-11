"""The loader callback: reads rows, caches the parsed content per immutable version, checks integrity."""
from unittest import mock

import zen
from django.test import TestCase

from apps.rules import loader, services
from apps.rules.models import DecisionDefinition

from .fixtures import dumps, ph_decision
from .test_evaluate import RulesCase


class LoaderTests(RulesCase):
    def test_the_engine_is_built_with_the_loader_callback_and_asks_for_key_at_version(self):
        row = self.publish()
        asked = []
        real = loader.callback

        def spy(ref):
            asked.append(ref)
            return real(ref)

        with mock.patch.object(loader, "_engine", zen.ZenEngine({"loader": spy})):
            services.evaluate("qc.ph", row.version, {"ph": 6})
        self.assertEqual(asked, ["qc.ph@1"])

    def test_the_callback_returns_the_stored_content_of_that_exact_version(self):
        v1 = self.publish(ph_decision(5, 7))
        v2 = self.publish(ph_decision(4, 8))
        self.assertIsInstance(loader.callback("qc.ph@1"), zen.ZenDecisionContent)
        self.assertEqual(services.evaluate("qc.ph", v1.version, {"ph": 4.5}).outcome, "hold")
        self.assertEqual(services.evaluate("qc.ph", v2.version, {"ph": 4.5}).outcome, "pass")

    def test_a_published_version_is_parsed_once(self):
        row = self.publish()
        with mock.patch.object(loader.zen, "ZenDecisionContent", wraps=zen.ZenDecisionContent) as parse:
            for _ in range(5):
                services.evaluate("qc.ph", row.version, {"ph": 6})
        self.assertEqual(parse.call_count, 1)
        self.assertIs(loader.load("qc.ph", 1).content, loader.load("qc.ph", 1).content)

    def test_a_superseded_version_stays_cached_and_keeps_evaluating(self):
        v1 = self.publish()
        services.evaluate("qc.ph", v1.version, {"ph": 6})
        self.publish(ph_decision(4, 8))  # supersedes v1: its bytes and hash are untouched, so the cached content is still exactly right
        with mock.patch.object(loader.zen, "ZenDecisionContent", wraps=zen.ZenDecisionContent) as parse:
            self.assertEqual(services.evaluate("qc.ph", 1, {"ph": 6}).outcome, "pass")
        self.assertEqual(parse.call_count, 0)

    def test_a_draft_is_never_cached_and_always_read_fresh(self):
        draft = services.import_definition("qc.ph", dumps(ph_decision(5, 7)))
        self.assertEqual(services.evaluate("qc.ph", draft.version, {"ph": 4.5}, allow_draft=True).outcome, "hold")
        edited = dumps(ph_decision(4, 8))
        DecisionDefinition.objects.filter(pk=draft.pk).update(jdm=edited, content_hash=loader.sha256_hex(edited))
        self.assertEqual(services.evaluate("qc.ph", draft.version, {"ph": 4.5}, allow_draft=True).outcome, "pass")
        self.assertEqual(loader._cache, {})

    def test_the_cache_is_keyed_by_content_not_just_by_name(self):
        """A row that is gone (a rolled-back publish, a restored database) and replaced under the same key and version must not
        serve the old content."""
        row = self.publish(ph_decision(5, 7))
        self.assertEqual(services.evaluate("qc.ph", row.version, {"ph": 4.5}).outcome, "hold")
        other = dumps(ph_decision(4, 8))
        other_hash = loader.sha256_hex(other)
        with mock.patch.object(loader.DecisionDefinition.objects, "filter") as filtered:
            filtered.return_value.values_list.return_value.first.return_value = ("published", other_hash)
            filtered.return_value.values_list.return_value.get.return_value = ("published", other_hash, other)
            self.assertEqual(loader.load("qc.ph", 1).content_hash, other_hash)

    def test_the_stored_bytes_must_still_hash_to_the_recorded_hash(self):
        row = self.publish()
        loader.clear_cache()
        with mock.patch.object(loader, "sha256_hex", return_value="0" * 64):
            with self.assertRaises(services.DefinitionInvalid):
                services.evaluate("qc.ph", row.version, {"ph": 6})

    def test_the_cache_is_bounded(self):
        with mock.patch.object(loader, "CACHE_LIMIT", 2):
            for n in range(4):
                row = self.publish(ph_decision(n + 1, n + 3))
                services.evaluate("qc.ph", row.version, {"ph": n + 2})
            self.assertLessEqual(len(loader._cache), 2)
