"""The read path for consumer stacks (issue #52; docs/units.md): `GET /sync/v1/reference/units`, authenticated like the identity feed."""
import json
import re
from pathlib import Path

from django.test import TestCase

from apps.units import services as units
from config import testkit

from . import support
from .support import bearer, with_issuer_key

GAL = dict(code="gal", name="Gallon", name_plural="Gallons", symbol="gal", int_digits=6, scale=1, step="0.1", min_value="0.1", grouping=True)
URL = "/sync/v1/reference/units"


@with_issuer_key
class ReferenceUnitsEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        self.secrets = support.register_clients()
        units.create_unit(self.w.olive, self.w.acme, **GAL)
        units.create_container(self.w.olive, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        units.save_pattern(self.w.olive, self.w.acme, context="fill", unit="gal", container="drum", int_digits=3, scale=0, step="1", min_value="1", max_value="60")

    def token(self, client_id="canopy-sync", scope="sync:read"):
        response = support.client_credentials(self.client, client_id, self.secrets[client_id], scope)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]

    def test_a_sync_client_reads_the_whole_document(self):
        response = self.client.get(URL, **bearer(self.token()))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["tenant"], str(self.w.acme.pk))
        self.assertEqual([u["code"] for u in body["units"]], ["gal"])
        self.assertEqual(body["containers"], [{"code": "drum", "name": "Drum", "unit": "gal", "default_amount": "55", "active": True}])
        self.assertEqual([(p["context"], p["container"]) for p in body["patterns"]], [("default", None), ("fill", "drum")])
        self.assertEqual(response["ETag"], f'"{body["etag"]}"')
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_every_sync_client_reads_the_same_document_whatever_its_audience(self):
        moab = self.client.get(URL, **bearer(self.token("moab-sync"))).json()
        canopy = self.client.get(URL, **bearer(self.token("canopy-sync"))).json()
        self.assertEqual(moab, canopy)

    def test_a_current_etag_gets_a_304_and_a_change_gets_the_new_document(self):
        token = self.token()
        first = self.client.get(URL, **bearer(token))
        again = self.client.get(URL, HTTP_IF_NONE_MATCH=first["ETag"], **bearer(token))
        self.assertEqual((again.status_code, again.content), (304, b""))
        self.assertEqual(again["ETag"], first["ETag"])
        units.update_unit(self.w.olive, self.w.acme, "gal", name="US gallon", name_plural="Gallons", symbol="gal")
        changed = self.client.get(URL, HTTP_IF_NONE_MATCH=first["ETag"], **bearer(token))
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["units"][0]["name"], "US gallon")
        self.assertNotEqual(changed["ETag"], first["ETag"])

    def test_no_token_a_bad_token_or_the_wrong_scope_is_refused(self):
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(self.client.get(URL, **bearer("garbage")).status_code, 401)
        credentials_only = self.token("moab-sync", "sync:credentials")
        self.assertEqual(self.client.get(URL, **bearer(credentials_only)).status_code, 401)

    def test_a_signed_in_users_token_is_not_a_credential_for_it(self):
        support.sign_in(self.client, "olive@acme.example")
        user_token = support.login_and_tokens(self.client, "olive@acme.example", "canopy", self.secrets)["access_token"]
        self.assertEqual(self.client.get(URL, **bearer(user_token)).status_code, 401)

    def test_the_endpoint_is_read_only(self):
        token = self.token()
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.client, method)(URL, **bearer(token)).status_code, 405, method)

    def test_the_documented_example_has_the_live_documents_shape(self):
        doc = (Path(__file__).resolve().parents[3] / "docs" / "units.md").read_text()
        example = json.loads(re.search(r"```json\n(.*?)\n```", doc, re.S).group(1).replace("…", ""))
        live = self.client.get(URL, **bearer(self.token())).json()
        self.assertEqual(set(example), set(live))
        for table in ("units", "containers", "patterns"):
            self.assertEqual(set(example[table][0]), set(live[table][0]), table)
        self.assertEqual(example["version"], live["version"])
