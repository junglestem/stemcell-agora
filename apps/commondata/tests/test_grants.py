from uuid import uuid4

from django.test import SimpleTestCase

from apps.commondata.services import resolve_grants


class ResolveGrantsTests(SimpleTestCase):
    def test_domain_verb_and_node_stay_together(self):
        x, y = uuid4(), uuid4()
        self.assertEqual(
            resolve_grants({
                "operational": {"read": [str(x)]},
                "financial": {verb: [str(y)] for verb in ("create", "read", "update")},
            }),
            {
                ("operational", "read", x),
                ("financial", "create", y),
                ("financial", "read", y),
                ("financial", "update", y),
            },
        )

    def test_domain_agnostic_and_no_wildcards(self):
        node = uuid4()
        self.assertEqual(
            resolve_grants({"future": {"read": ["*", str(node)], "*": [str(node)]}}),
            {("future", "read", node)},
        )
        self.assertEqual(resolve_grants({}), frozenset())
