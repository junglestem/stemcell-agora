"""The Operations/Units pages (issue #52): the tenant owner authors, a tenant administrator gets a read-only view, nobody else sees them."""
from django.test import TestCase

from apps.access.models import AuditEntry
from apps.units import services as units
from apps.units.models import Container, Pattern, Unit
from config import testkit
from config.testkit import member

from .test_console import signed_in

GAL = dict(code="gal", name="Gallon", name_plural="Gallons", symbol="gal", int_digits=6, scale=1, step="0.1", min_value="0.1", grouping=True)
UNIT_POST = {"code": "lb", "name": "Pound", "name_plural": "Pounds", "symbol": "lb", "int_digits": "6", "scale": "1", "step": "0.1", "min_value": "0"}


class UnitsPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        member(w.olive, w.acme, "ada@acme.example", (w.acme_root, "agora.tenant_admin"))
        member(w.olive, w.acme, "sid@acme.example", (w.north, "agora.site_manager"))
        member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        member(w.olive, w.acme, "lou@acme.example", (w.north, "agora.site_user"))
        units.create_unit(w.olive, w.acme, **GAL)
        units.create_container(w.olive, w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        self.owner, self.admin = signed_in("olive@acme.example"), signed_in("ada@acme.example")

    def test_the_owner_sees_the_page_with_its_authoring_forms(self):
        body = self.owner.get("/configure/automations/units-and-measures/").content.decode()
        self.assertIn("Gallon", body)
        self.assertIn('action="/configure/automations/units-and-measures/new-unit/"', body)
        self.assertIn('action="/configure/automations/units-and-measures/new-container/"', body)
        self.assertIn("Retire", body)
        self.assertNotIn('title="Units"', body)

    def test_a_tenant_administrator_sees_every_row_and_no_control(self):
        body = self.admin.get("/configure/automations/units-and-measures/").content.decode()
        for text in ("Gallon", "Drum", "nnnnnn.d"):
            self.assertIn(text, body)
        self.assertIn("Read-only", body)
        content = body.split('<main id="main"', 1)[1].split("</main>", 1)[0]
        for absent in ("<form", "/configure/automations/units-and-measures/new-unit/", "Retire", "Add a unit", "Save pattern"):
            self.assertNotIn(absent, content, absent)
        self.assertNotIn('title="Units"', body)  # Units has no approved sidebar slot
        for path in ("/configure/automations/units-and-measures/unit/gal/", "/configure/automations/units-and-measures/container/drum/", "/configure/automations/units-and-measures/pattern/?context=default&unit=gal&container="):
            page = self.admin.get(path)
            self.assertEqual(page.status_code, 200, path)
            self.assertNotIn("<textarea", page.content.decode())
            self.assertNotIn('type="submit">Save', page.content.decode())

    def test_every_authoring_route_is_a_404_for_a_tenant_administrator_and_changes_nothing(self):
        before = (Unit.objects.count(), Container.objects.count(), Pattern.objects.count(), AuditEntry.objects.count())
        posts = {
            "/configure/automations/units-and-measures/new-unit/": UNIT_POST,
            "/configure/automations/units-and-measures/unit/gal/": {"name": "X", "name_plural": "X", "symbol": "x"},
            "/configure/automations/units-and-measures/unit/gal/active/": {"active": "0"},
            "/configure/automations/units-and-measures/new-container/": {"code": "pail", "name": "Pail", "unit": "gal", "default_amount": "5"},
            "/configure/automations/units-and-measures/container/drum/": {"name": "X", "default_amount": "50"},
            "/configure/automations/units-and-measures/container/drum/active/": {"active": "0"},
            "/configure/automations/units-and-measures/pattern/": {"context": "fill", "unit": "gal", "int_digits": "2", "scale": "1", "step": "0.1", "min_value": "0.1"},
            "/configure/automations/units-and-measures/pattern/delete/": {"context": "default", "unit": "gal"},
            "/configure/automations/units-and-measures/seed/": {},
        }
        for path, data in posts.items():
            self.assertEqual(self.admin.post(path, data).status_code, 404, path)
        self.assertEqual((Unit.objects.count(), Container.objects.count(), Pattern.objects.count(), AuditEntry.objects.count()), before)
        self.assertEqual(Unit.objects.get().name, "Gallon")

    def test_a_site_administrator_and_other_members_get_no_units_section_at_all(self):
        for email in ("sid@acme.example", "ann@acme.example", "lou@acme.example"):
            client = signed_in(email)
            for path in ("/configure/automations/units-and-measures/", "/configure/automations/units-and-measures/unit/gal/", "/configure/automations/units-and-measures/pattern/?context=default&unit=gal&container="):
                self.assertEqual(client.get(path).status_code, 404, (email, path))
            self.assertEqual(client.post("/configure/automations/units-and-measures/new-unit/", UNIT_POST).status_code, 404, email)
        body = signed_in("sid@acme.example").get("/").content.decode()
        self.assertNotIn('title="Units"', body)

    def test_anonymous_is_sent_to_sign_in(self):
        from django.test import Client

        response = Client().get("/configure/automations/units-and-measures/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_the_owner_authors_through_the_pages(self):
        r = self.owner.post("/configure/automations/units-and-measures/new-unit/", UNIT_POST)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Unit.objects.get(code="lb").name, "Pound")
        self.assertEqual(Pattern.objects.get(unit__code="lb", context="default").scale, 1)
        r = self.owner.post("/configure/automations/units-and-measures/new-container/", {"code": "pail", "name": "Pail", "unit": "gal", "default_amount": "5"})
        self.assertEqual(r.status_code, 302)
        r = self.owner.post("/configure/automations/units-and-measures/pattern/", {"context": "fill", "unit": "gal", "container": "drum", "int_digits": "3", "scale": "0", "step": "1", "min_value": "1", "max_value": "60"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Pattern.objects.get(context="fill", container__code="drum").max_value, 60)
        self.assertEqual(self.owner.post("/configure/automations/units-and-measures/unit/gal/", {"name": "US gallon", "name_plural": "Gallons", "symbol": "gal"}).status_code, 302)
        self.assertEqual(Unit.objects.get(code="gal").name, "US gallon")
        self.assertEqual(self.owner.post("/configure/automations/units-and-measures/container/pail/active/", {"active": "0"}).status_code, 302)
        self.assertFalse(Container.objects.get(code="pail").active)
        self.assertEqual(self.owner.post("/configure/automations/units-and-measures/pattern/delete/", {"context": "fill", "unit": "gal", "container": "drum"}).status_code, 302)
        self.assertFalse(Pattern.objects.filter(context="fill").exists())

    def test_the_codes_create_and_seed_are_ordinary_codes_and_their_pages_route(self):
        """Action paths contain a hyphen a code cannot, so a unit or container whose code is 'create', 'new' or 'seed' still has its pages."""
        for code in ("create", "new", "seed", "active"):
            r = self.owner.post("/configure/automations/units-and-measures/new-unit/", {**UNIT_POST, "code": code, "symbol": code})
            self.assertEqual(r.status_code, 302, code)
            r = self.owner.post("/configure/automations/units-and-measures/new-container/", {"code": code, "name": code, "unit": code, "default_amount": "5"})
            self.assertEqual(r.status_code, 302, code)
            for path in (f"/configure/automations/units-and-measures/unit/{code}/", f"/configure/automations/units-and-measures/container/{code}/"):
                self.assertEqual(self.owner.get(path).status_code, 200, path)
            page = self.owner.get("/configure/automations/units-and-measures/").content.decode()
            self.assertIn(f'href="/configure/automations/units-and-measures/unit/{code}/"', page)
            self.assertIn(f'href="/configure/automations/units-and-measures/container/{code}/"', page)
            self.assertEqual(self.owner.post(f"/configure/automations/units-and-measures/unit/{code}/", {"name": "X", "name_plural": "X", "symbol": "x"}).status_code, 302)

    def test_an_oversized_step_is_a_field_error_on_the_page(self):
        for step in ("1e30", "1e20"):
            r = self.owner.post("/configure/automations/units-and-measures/new-unit/", {**UNIT_POST, "step": step})
            self.assertEqual(r.status_code, 400, step)
            self.assertIn("The step does not fit", r.content.decode())
        self.assertFalse(Unit.objects.filter(code="lb").exists())

    def test_the_owner_sees_data_errors_beside_the_field_and_nothing_is_saved(self):
        r = self.owner.post("/configure/automations/units-and-measures/new-unit/", {**UNIT_POST, "code": "gal"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("already exists", r.content.decode())
        r = self.owner.post("/configure/automations/units-and-measures/new-container/", {"code": "huge", "name": "Huge", "unit": "gal", "default_amount": "9999999"})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Container.objects.filter(code="huge").exists())
        r = self.owner.post("/configure/automations/units-and-measures/pattern/delete/", {"context": "default", "unit": "gal"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("default pattern cannot be deleted", r.content.decode())

    def test_an_empty_tenant_offers_the_owner_the_starter_set_and_not_the_administrator(self):
        for model in (Pattern, Container, Unit):
            model.objects.all().delete()
        self.assertIn("Load the starter set", self.owner.get("/configure/automations/units-and-measures/").content.decode())
        self.assertNotIn("Load the starter set", self.admin.get("/configure/automations/units-and-measures/").content.decode())
        self.assertEqual(self.owner.post("/configure/automations/units-and-measures/seed/").status_code, 302)
        self.assertEqual(Unit.objects.get().code, "gal")
        self.assertNotIn("Load the starter set", self.owner.get("/configure/automations/units-and-measures/").content.decode())

    def test_authoring_is_shown_in_the_audit_trail(self):
        self.owner.post("/configure/automations/units-and-measures/new-unit/", UNIT_POST)
        self.assertIn("unit.create", self.owner.get("/monitor/logs/audit/").content.decode())
