"""QuickBooks projections follow the shapes of staged records."""
from django.test import SimpleTestCase

from apps.moab.read_models.staged import PROJECTIONS, _fields, _value


class QuickBooksDeclarationTests(SimpleTestCase):
    def test_taxclassification_projects_inventory_shape(self):
        payload = {
            "Id": "42",
            "Name": "Local tax",
            "Code": "LOCAL",
            "Description": "Local tax classification",
            "Level": "Local",
            "ParentRef": {"name": "Regional tax", "value": "12"},
            "ApplicableTo": ["Sales"],
        }
        for key in ("quickbooks", "quickbooks_demo"):
            with self.subTest(key=key):
                dataset, spec = PROJECTIONS[key]["taxclassification"]
                self.assertEqual(dataset, "taxclassification")
                self.assertEqual(
                    {field.name: _value(payload, path, field.type) for field, path in _fields(spec)},
                    {
                        "id": "42",
                        "name": "Local tax",
                        "code": "LOCAL",
                        "description": "Local tax classification",
                        "level": "Local",
                        "parent_name": "Regional tax",
                        "parent_id": "12",
                    },
                )
