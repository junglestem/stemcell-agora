from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from apps.commondata.services import resolve_grants


class ResolveGrantsTests(SimpleTestCase):
    def setUp(self):
        mock_graph = patch("apps.commondata.services.tenancy.active_graph")
        self.active_graph = mock_graph.start()
        self.addCleanup(mock_graph.stop)

    def test_domain_verb_and_node_stay_together(self):
        x, y = uuid4(), uuid4()
        self.active_graph.return_value = [(x, None, uuid4()), (y, None, uuid4())]
        self.assertEqual(
            resolve_grants({
                "operational": {"read": [str(x)]},
                "financial": {verb: [str(y)] for verb in ("create", "read", "update")},
            }),
            {
                ("operations", "read", x),
                ("finance", "create", y),
                ("finance", "read", y),
                ("finance", "update", y),
            },
        )

    def test_domain_agnostic_and_no_wildcards(self):
        node = uuid4()
        self.active_graph.return_value = [(node, None, uuid4())]
        self.assertEqual(
            resolve_grants({"future": {"read": ["*", str(node)], "*": [str(node)]}}),
            {("future", "read", node)},
        )
        self.assertEqual(resolve_grants({}), frozenset())

    def test_current_domain_keys_and_legacy_people(self):
        node = uuid4()
        self.active_graph.return_value = [(node, None, uuid4())]
        domains = ("operations", "finance", "human_resources", "customer_service", "sales_marketing")
        claims = {domain: {"read": [str(node)]} for domain in domains}
        claims["people"] = {"update": [str(node)]}
        self.assertEqual(
            resolve_grants(claims),
            {(domain, "read", node) for domain in domains} | {("human_resources", "update", node)},
        )

    def test_company_scope_reaches_sites_and_site_scope_stays_local(self):
        tenant, root, company, first, second, outside = (uuid4() for _ in range(6))
        self.active_graph.return_value = [
            (root, None, tenant), (company, root, tenant), (first, company, tenant),
            (second, company, tenant), (outside, root, tenant),
        ]
        self.assertEqual(
            resolve_grants({"operations": {"read": [str(company)]}}),
            {("operations", "read", node) for node in (company, first, second)},
        )
        self.assertEqual(
            resolve_grants({"operations": {"read": [str(first)]}}),
            {("operations", "read", first)},
        )
