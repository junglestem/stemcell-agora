"""The registry is the only list of model names a badge can show."""
from django.test import SimpleTestCase

from apps.moab.model_registry import CANDIDATES, NEUTRAL, appearance, model_label_sizers


class ModelBadgeWidthTests(SimpleTestCase):
    def test_paint_carries_every_registered_name(self):
        labels = tuple(spec.label for spec in CANDIDATES)
        self.assertEqual(model_label_sizers(), labels)
        self.assertEqual(appearance("meta/muse-wonder")["sizers"], labels)
        self.assertEqual(appearance("anthropic/claude-sonnet-4.6")["sizers"], labels)
        self.assertEqual(NEUTRAL.paint()["sizers"], labels)
        self.assertEqual(appearance("not-a-model")["sizers"], labels)
