"""Client intake: public resume link, living form, Julia, and the owner console."""
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from shutil import which
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import segno
from django.conf import settings
from django.contrib.sessions.models import Session
from django.contrib.staticfiles import finders
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, transaction
from django.template.loader import render_to_string
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from lxml import html

from apps.access.services import BUILTIN_DEPARTMENTS
from apps.commondata.dbroles import DML, relation_grants
from apps.core.services import set_tenant_theme
from apps.intake.models import ClientRecord, Question, RateHit
from apps.intake.services import (
    WIZARD_STEP_LABELS, WIZARD_STEPS, contact_url, resume_url, saved_progress, wizard_progress,
)
from apps.moab.integrations import INTEGRATION, Entity, Field, Integration, Schema, catalog, register, unregister
from apps.moab.services import intake_catalog
from apps.outbox.models import OutboxMessage
from apps.outbox.services import drain
from config.testkit import RealCommitTestCase, World, member

_TABLES = (
    "intake_clientrecord", "intake_departmentchoice", "intake_integrationchoice",
    "intake_question", "intake_mutationreceipt", "intake_ratehit", "intake_workflowdocument",
)


def _stable(content):
    """CSRF tokens are masked per render. The page around them is what must match."""
    text = content.decode()
    text = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', 'name="csrfmiddlewaretoken" value="TOKEN"', text)
    text = re.sub(r'X-CSRFToken&quot;: &quot;[^&]*&quot;', 'X-CSRFToken&quot;: &quot;TOKEN&quot;', text)
    return re.sub(r'X-CSRFToken": "[^"]*"', 'X-CSRFToken": "TOKEN"', text)


def _step_meter(content, xpath):
    """The shared wizard meter inside one admin status place."""
    [node] = html.fromstring(content).xpath(xpath)
    label = node.xpath('normalize-space(.//div[@class="intake-progress"]/span)')
    [meter] = node.xpath('.//progress[@aria-label="Wizard progress"]')
    return node, label, meter.get("value"), meter.get("max")


def _progress_bars(content):
    """Every shared progress root, including a multi-root HTMX fragment."""
    text = content.decode() if isinstance(content, bytes) else content
    found = []
    for piece in html.fragments_fromstring(text):
        if not isinstance(piece, html.HtmlElement):
            continue
        if "intake-progress" in (piece.get("class") or "").split():
            found.append(piece)
        found.extend(piece.xpath(
            './/*[contains(concat(" ", normalize-space(@class), " "), " intake-progress ")]',
        ))
    return found


_STATUS_CELL = "//table/tbody/tr[td[a]]/td[6]"
_STATUS_ROW = (
    '//section[@aria-labelledby="intake-details"]'
    '//dt[normalize-space()="Status"]/following-sibling::dd[1]'
)


def _open_form(test, page):
    html = page.content.decode()
    test.assertNotContains(page, ">SAVE<")
    test.assertNotRegex(html, r"<(button|textarea|input)\b[^>]*\sdisabled[\s>]")


def _no_version(value):
    if isinstance(value, dict):
        assert "version" not in value
        for item in value.values():
            _no_version(item)
    elif isinstance(value, list):
        for item in value:
            _no_version(item)


class IntakeCompositionTests(SimpleTestCase):
    def test_relation_grants_give_the_web_role_dml(self):
        for table in _TABLES:
            self.assertEqual(relation_grants(table)["agora_app"], set(DML), table)

    def test_guide_pdf_and_source_are_intake_static_files(self):
        pdf = finders.find("intake/ABOS-Client-Intake-Wizard-Guide.pdf")
        source = finders.find("intake/guide.html")
        self.assertTrue(pdf and Path(pdf).read_bytes().startswith(b"%PDF"))
        html = Path(source).read_text()
        self.assertIn("Guide: ABOS Client Intake Wizard", html)
        logo = re.search(r'<img class="logo" src="([^"]+)"', html)
        self.assertIsNotNone(logo)
        resolved = (Path(source).parent / logo.group(1)).resolve()
        self.assertEqual(resolved, (Path("apps/core/static/core/img") / "junglestem-logo-light.png").resolve())

    def test_builtin_departments_match_the_seed_sql(self):
        from apps.access.services import canonical_departments

        sql = Path("apps/commondata/migrations/0013_partner_integrations.py").read_text()
        self.assertIs(canonical_departments(), BUILTIN_DEPARTMENTS)
        self.assertEqual(len(BUILTIN_DEPARTMENTS), 5)
        for code, name in BUILTIN_DEPARTMENTS:
            self.assertIn(f"'{code}', '{name}'", sql)

    def test_the_record_has_no_version_and_no_section_model(self):
        self.assertFalse(any(field.name == "version" for field in ClientRecord._meta.get_fields()))
        from django.apps import apps
        self.assertFalse(apps.is_installed("apps.intake") and any(
            model.__name__ == "Section" for model in apps.get_app_config("intake").get_models()
        ))


# Deliberate omissions from public intake belong here, with their reasons.
INTAKE_CATALOG_EXCLUSIONS = frozenset({"plaid_demo", "quickbooks_demo"})


class IntakeCatalogTests(SimpleTestCase):
    def test_catalog_is_the_registry_projection(self):
        rows = intake_catalog()
        registered = {
            item.key for item in catalog(None, dynamic=False)
            if item.kind == INTEGRATION and not item.demo
        }
        labels = {item["key"]: item["display_name"] for item in rows}
        self.assertSetEqual(set(labels), registered - INTAKE_CATALOG_EXCLUSIONS)
        self.assertEqual(len(labels), 14)
        self.assertEqual(labels["analytics"], "Google Analytics")
        self.assertEqual(labels["meta"], "Meta")
        for item in rows:
            self.assertEqual(set(item), {"key", "display_name"})

    def test_a_new_self_serve_registration_appears_without_a_template_change(self):
        schema = Schema(entities=(Entity("book", "A book.", (Field("title", "string", "Its title."),)),))
        register(Integration(
            key="northwind", display_name="Northwind Books", domain="sales_marketing",
            description="A catalog check.", schema=schema, read=lambda entity, scope: None, self_serve=True,
        ))
        try:
            keys = [item["key"] for item in intake_catalog()]
            self.assertIn("northwind", keys)
        finally:
            unregister("northwind")
        self.assertNotIn("northwind", [item["key"] for item in intake_catalog()])


class IntakeThemeLockTests(SimpleTestCase):
    """The public wizard, including a bad resume token, stays on the anonymous mode. The console does not."""

    def lock(self, app_name, url_name):
        from apps.core.context_processors import theme_lock

        request = RequestFactory().get("/")
        request.resolver_match = SimpleNamespace(app_name=app_name, url_name=url_name)
        return theme_lock(request)["theme_locked_default"]

    def test_public_intake_and_account_entry_lock(self):
        for name in ("landing", "form", "save", "upload_document", "julia"):
            self.assertTrue(self.lock("intake", name), name)
        for name in ("admin_list", "admin_detail", "admin_document", "admin_export"):
            self.assertFalse(self.lock("intake", name), name)
        for name in ("login", "reset_request", "set_password"):
            self.assertTrue(self.lock("accounts", name), name)
        self.assertFalse(self.lock("accounts", "account_profile_view"))
        self.assertFalse(self.lock("", ""))


class IntakeHttpTests(TestCase):
    def setUp(self):
        self.world = World()
        self.client = Client()
        self.owner = Client()
        self.owner.force_login(self.world.olive)

    def start(self):
        key = secrets.token_urlsafe(16)
        response = self.client.post("/client-intake/start/", {"start_key": key})
        self.assertEqual(response.status_code, 303, response.content)
        record = ClientRecord.objects.get(start_key=key)
        location = response["Location"]
        parts = urlsplit(location)
        self.assertEqual(parts.path, "/client-intake/")
        self.assertEqual(parts.query, "")
        self.assertNotIn(record.token, location)
        self.assertNotIn(record.token, response.content.decode())
        for morsel in response.cookies.values():
            self.assertNotIn(record.token, morsel.value)
        return record, key

    def snapshot(self, record, **extra):
        record.refresh_from_db()
        data = {
            "intake_snapshot": "1",
            "revision": str(record.revision),
            "organization_name": record.organization_name,
            "contact_name": record.contact_name,
            "contact_email": record.contact_email,
            "contact_phone": record.contact_phone,
            "registry": [row.registry_key for row in record.integrations.all() if row.registry_key],
            "department": [row.code for row in record.departments.all() if row.builtin],
        }
        for question in Question.objects.filter(integration__record=record):
            data[f"q_{question.id}_prompt"] = question.prompt
            data[f"q_{question.id}_desired"] = question.desired_response
        data.update(extra)
        return data

    def hx(self, record, action, data, target):
        return self.client.post(
            f"/client-intake/r/{record.token}/{action}/", data,
            HTTP_HX_REQUEST="true", HTTP_HX_TARGET=target,
        )

    def test_the_public_wizard_renders_the_default_theme_lock(self):
        landing = self.client.get("/client-intake/")
        self.assertContains(landing, 'data-theme-lock="default"')
        self.assertEqual(landing.content.decode().count('data-theme-lock="default"'), 1)
        record, _key = self.start()
        form = self.client.get(f"/client-intake/r/{record.token}/")
        self.assertContains(form, 'data-theme-lock="default"')
        self.assertContains(form, "core/theme.js")
        step = self.client.get(f"/client-intake/r/{record.token}/?step=departments")
        self.assertContains(step, 'data-theme-lock="default"')
        missing = self.client.get("/client-intake/r/" + ("a" * 43) + "/")
        self.assertContains(missing, 'data-theme-lock="default"', status_code=404)
        signed = self.owner.get(f"/client-intake/r/{record.token}/")
        self.assertContains(signed, 'data-theme-lock="default"')
        admin = self.owner.get("/console/client-intakes/")
        self.assertNotContains(admin, "data-theme-lock")
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        self.assertNotContains(detail, "data-theme-lock")

    def test_public_intake_renders_default_palette_and_console_renders_tenant_palette(self):
        set_tenant_theme(self.world.acme, "signal")
        landing = self.client.get("/client-intake/")
        record, _key = self.start()
        form_url = f"/client-intake/r/{record.token}/"
        form = self.client.get(form_url)
        later_step = self.client.get(form_url + "?step=departments")

        for response in (landing, form, later_step, self.owner.get(form_url)):
            self.assertContains(response, '<html lang="en" data-palette="junglestem"')
        self.assertContains(form, "core/img/junglestem-logo.png")
        self.assertContains(form, "core/img/junglestem-logo-light.png")

        for url in ("/console/client-intakes/", f"/console/client-intakes/{record.pk}/"):
            self.assertContains(self.owner.get(url), '<html lang="en" data-palette="signal"')

    def test_open_form_preview_matches_client_and_preserves_token_behavior(self):
        set_tenant_theme(self.world.acme, "signal")
        record, _key = self.start()
        detail = self.owner.get(f"/console/client-intakes/{record.pk}/")
        [link] = html.fromstring(detail.content).xpath('//a[contains(@class, "intake-open-form")]')
        self.assertEqual(link.get("target"), "_blank")
        preview_url = link.get("href")
        path = urlsplit(preview_url).path
        preview = self.owner.get(preview_url)
        anonymous = self.client.get(path)
        signed_in = self.owner.get(path)

        for page in (preview, anonymous):
            self.assertContains(page, '<html lang="en" data-palette="junglestem" data-theme-lock="default">')
            self.assertContains(page, 'class="app-frame"')
            self.assertNotContains(page, "core/shell.js")
            self.assertNotContains(page, "BACK</a>")
        preview_html = _stable(preview.content).replace("?preview=1&amp;step=", "?step=").replace("?preview=1", "")
        self.assertEqual(preview_html, _stable(anonymous.content))
        self.assertContains(signed_in, 'class="app-frame app-signed-in"')
        self.assertContains(signed_in, 'data-theme-lock="default"')
        self.assertEqual(_stable(self.client.get(preview_url).content), _stable(anonymous.content))

        staff = Client()
        staff.force_login(member(
            self.world.olive, self.world.acme, "wes@acme.example",
            (self.world.acme_root, "agora.tenant_admin"),
        ))
        self.assertEqual(_stable(staff.get(preview_url).content), _stable(staff.get(path).content))
        self.assertContains(staff.get(preview_url), 'class="app-frame app-signed-in"')

        [field] = html.fromstring(preview.content).xpath('//input[@name="contact_name"]')
        saved = self.owner.post(field.get("hx-post"), {
            "field": "contact_name", "contact_name": "Preview Client", "revision": record.revision,
        }, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="intake-status")
        self.assertContains(saved, 'hx-swap-oob="true"')
        record.refresh_from_db()
        self.assertEqual(record.contact_name, "Preview Client")
        self.assertContains(self.client.get(path), 'value="Preview Client"')

        [form] = html.fromstring(preview.content).xpath('//form[@id="intake-form"]')
        next_step = self.owner.post(form.get("action"), self.snapshot(record, navigate="integrations"),
                                    HTTP_HX_REQUEST="true")
        self.assertEqual(next_step["HX-Redirect"], f"{path}?preview=1&step=integrations")
        self.assertNotContains(self.owner.get(next_step["HX-Redirect"]), "app-signed-in")

        workflows = self.owner.get(preview_url + "&step=workflows")
        [upload] = html.fromstring(workflows.content).xpath('//form[@id="intake-upload"]')
        uploaded = self.owner.post(upload.get("action"), {
            "wizard_step": "workflows",
            "document": SimpleUploadedFile("runbook.txt", b"Workflow notes"),
        }, follow=True)
        self.assertContains(uploaded, "runbook.txt")
        self.assertNotContains(uploaded, "app-signed-in")
        self.assertEqual(uploaded.redirect_chain, [(f"{path}?preview=1&step=workflows", 303)])

    def test_start_page_mints_one_resume_link_and_continue_opens_it(self):
        before = ClientRecord.objects.count()
        landing = self.client.get("/client-intake/")
        self.assertEqual(ClientRecord.objects.count(), before)
        self.assertContains(landing, ">Start<")
        self.assertNotIn("X-Robots-Tag", landing)
        self.assertEqual(landing["Referrer-Policy"], "same-origin")
        self.assertIn("no-store", landing["Cache-Control"])
        record, key = self.start()
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 0)
        issued = self.client.get("/client-intake/")
        again = self.client.get("/client-intake/")
        self.assertEqual(ClientRecord.objects.count(), 1)
        self.assertEqual(issued.request["PATH_INFO"], "/client-intake/")
        self.assertEqual(issued.request.get("QUERY_STRING", ""), "")
        self.assertNotIn(record.token, again.request.get("QUERY_STRING", ""))
        self.assertContains(issued, ">CONTINUE<")
        self.assertContains(issued, record.token)
        self.assertContains(issued, settings.AGORA_ISSUER)
        self.assertNotContains(issued, "testserver")
        self.assertEqual(_stable(issued.content), _stable(again.content))
        self.assertIn("noindex", issued["X-Robots-Tag"])
        session_key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        stored = Session.objects.get(session_key=session_key).get_decoded()
        self.assertEqual(stored.get("intake_issued"), str(record.pk))
        self.assertNotIn(record.token, str(stored))
        replay = self.client.post("/client-intake/start/", {"start_key": key})
        self.assertEqual(replay.status_code, 303)
        self.assertEqual(urlsplit(replay["Location"]).path, "/client-intake/")
        self.assertEqual(urlsplit(replay["Location"]).query, "")
        self.assertNotIn(record.token, replay["Location"])
        self.assertEqual(ClientRecord.objects.count(), 1)
        form = self.client.get(f"/client-intake/r/{record.token}/")
        self.assertContains(form, settings.AGORA_ISSUER + f"/client-intake/r/{record.token}/")
        self.assertNotContains(form, ">SAVE<")
        self.assertEqual(form.content.decode().count('id="intake-status"'), 1)
        self.assertEqual(form.content.decode().count('id="intake-revision"'), 1)
        self.assertNotContains(form, 'id="intake-progress"')
        self.assertContains(form, "<h1>ABOS Client Intake Wizard</h1>", html=True)
        self.assertContains(form, "core/img/junglestem-logo-light.png")
        self.assertContains(form, 'class="page intake-page"')
        self.assertIn("no-store", form["Cache-Control"])
        self.assertEqual(form["Referrer-Policy"], "same-origin")
        self.assertIn("noindex", form["X-Robots-Tag"])
        stranger = Client()
        probed = stranger.get(f"/client-intake/?issued={record.token}")
        blank = stranger.get("/client-intake/?issued=")
        self.assertEqual(probed.status_code, 200)
        self.assertContains(probed, ">Start<")
        self.assertNotContains(probed, record.token)
        self.assertNotContains(probed, ">CONTINUE<")
        self.assertContains(blank, ">Start<")
        self.assertNotContains(blank, ">CONTINUE<")
        unknown = self.client.get("/client-intake/r/" + ("a" * 43) + "/")
        short = self.client.get("/client-intake/r/short/")
        self.assertEqual(_stable(short.content), _stable(unknown.content))
        self.assertContains(unknown, "This form is unavailable.", status_code=404)
        self.assertNotContains(unknown, "/client-intake/start/", status_code=404)

    def test_token_collision_retries(self):
        existing, _key = self.start()
        seen = {"used": False}
        real = secrets.token_urlsafe

        def fake(nbytes):
            if nbytes == 32 and not seen["used"]:
                seen["used"] = True
                return existing.token
            return real(nbytes)

        with patch("apps.intake.services.secrets.token_urlsafe", fake):
            created, _key = self.start()
        self.assertNotEqual(created.token, existing.token)
        self.assertEqual(ClientRecord.objects.count(), 2)
        self.assertTrue(seen["used"])

    def test_field_autosave_and_save_keep_the_form_open(self):
        record, _key = self.start()
        saved = self.hx(record, "field", {
            "field": "organization_name", "organization_name": "Northwind", "revision": record.revision,
        }, "intake-status")
        self.assertNotContains(saved, "Saved.")
        record.refresh_from_db()
        self.assertEqual(record.organization_name, "Northwind")
        revision = record.revision
        again = self.hx(record, "field", {
            "field": "organization_name", "organization_name": "Northwind", "revision": revision,
        }, "intake-status")
        self.assertNotContains(again, "Saved.")
        record.refresh_from_db()
        self.assertEqual(record.revision, revision)
        hostile = self.hx(record, "field", {
            "field": "organization_name", "organization_name": "<script>alert(1)</script>",
            "revision": record.revision,
        }, "intake-contact")
        self.assertNotContains(hostile, "<script>alert(1)</script>")
        self.assertContains(hostile, "&lt;script&gt;alert(1)&lt;/script&gt;")
        record.refresh_from_db()
        confirm = self.hx(record, "save", self.snapshot(record), "intake-status")
        self.assertNotContains(confirm, "We have your data. This form stays open.")
        page = self.client.get(f"/client-intake/r/{record.token}/")
        _open_form(self, page)
        self.assertContains(page, "&lt;script&gt;alert(1)&lt;/script&gt;")
        direct = self.client.post(f"/client-intake/r/{record.token}/save/", self.snapshot(record), follow=False)
        self.assertEqual(direct.status_code, 303)
        self.assertEqual(direct["Location"], f"/client-intake/r/{record.token}/")

    def test_revision_conflict_keeps_the_posted_text_and_the_stored_row(self):
        record, _key = self.start()
        data = self.snapshot(record, organization_name="Typed Org", revision="0")
        response = self.hx(record, "save", data, "intake-contact")
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "This form changed somewhere else. Your edits are still here.", status_code=409)
        self.assertContains(response, "Typed Org", status_code=409)
        self.assertContains(response, 'id="intake-revision"', status_code=409)
        self.assertContains(response, f'value="{record.revision}"', status_code=409)
        record.refresh_from_db()
        self.assertEqual(record.organization_name, "")
        self.assertEqual(record.revision, 1)

    def test_device_integrations_are_listed_and_saved(self):
        record, _key = self.start()
        page = self.client.get(f"/client-intake/r/{record.token}/?step=integrations")
        self.assertContains(page, "Google Analytics")
        for key, name in (("unifi_home", "UniFi"), ("homeassistant", "Home Assistant")):
            with self.subTest(key=key):
                self.assertContains(page, name)
                self.assertContains(page, f'name="registry" value="{key}"', count=1)
                response = self.hx(record, "field", self.snapshot(
                    record, field="registry", registry_key=key, checked="1",
                ), "intake-integrations")
                self.assertEqual(response.status_code, 200)
                self.assertTrue(record.integrations.filter(registry_key=key).exists())

    def test_questions_departments_and_write_ins(self):
        record, _key = self.start()
        picked = self.hx(record, "field", self.snapshot(record, field="registry", registry_key="github", checked="1"), "intake-integrations")
        self.assertEqual(picked.status_code, 200)
        record.refresh_from_db()
        integration = record.integrations.get(registry_key="github")
        added = self.hx(record, "add", self.snapshot(
            record, kind="question", integration=str(integration.id), mutation_id="add-once",
        ), "intake-questions")
        self.assertNotContains(added, "Question added.")
        self.assertContains(added, "data-intake-focus")
        question = Question.objects.get(integration=integration)
        replay = self.hx(record, "add", self.snapshot(
            record, kind="question", integration=str(integration.id), mutation_id="add-once",
        ), "intake-questions")
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(integration.questions.count(), 1)
        prompt = self.hx(record, "field", self.snapshot(record, **{
            "field": "prompt", "question": str(question.id),
            f"q_{question.id}_prompt": "Who bought books?",
        }), "intake-status")
        self.assertNotContains(prompt, "Saved.")
        desired = self.hx(record, "field", self.snapshot(record, **{
            "field": "desired_response", "question": str(question.id),
            f"q_{question.id}_desired": "A short list\nof names.",
        }), "intake-status")
        self.assertNotContains(desired, "Saved.")
        question.refresh_from_db()
        self.assertEqual(question.prompt, "Who bought books?")
        self.assertEqual(question.desired_response, "A short list\nof names.")
        for _ in range(9):
            record.refresh_from_db()
            more = self.hx(record, "add", self.snapshot(record, kind="question", integration=str(integration.id)), "intake-questions")
            self.assertEqual(more.status_code, 200)
        self.assertEqual(integration.questions.count(), 10)
        capped = self.hx(record, "add", self.snapshot(record, kind="question", integration=str(integration.id)), "intake-questions")
        self.assertContains(capped, "Ten questions is the limit for this integration.", status_code=400)
        self.assertEqual(integration.questions.count(), 10)
        other, _key = self.start()
        foreign = self.hx(other, "remove", self.snapshot(other, kind="question", id=str(question.id)), "intake-questions")
        self.assertContains(foreign, "That question is not on this form.", status_code=400)
        self.assertTrue(Question.objects.filter(pk=question.id).exists())
        removed = self.hx(record, "remove", self.snapshot(record, kind="question", id=str(question.id)), "intake-questions")
        self.assertNotContains(removed, "Question removed.")
        self.assertFalse(Question.objects.filter(pk=question.id).exists())
        self.assertContains(removed, "Removed question.")
        undo = self.client.session["intake_removal"]["key"]
        restored = self.hx(record, "remove", self.snapshot(record, undo=undo), "intake-questions")
        self.assertEqual(restored.status_code, 200)
        question.refresh_from_db()
        self.assertEqual(question.prompt, "Who bought books?")
        self.assertEqual(question.desired_response, "A short list\nof names.")

        dept = self.hx(record, "add", self.snapshot(record, kind="department", department_name="Warehouse"), "intake-departments")
        self.assertNotContains(dept, "Department added.")
        self.assertContains(dept, "Warehouse")
        row = record.departments.get(builtin=False)
        duplicate = self.hx(record, "add", self.snapshot(record, kind="department", department_name="Finance"), "intake-departments")
        self.assertContains(duplicate, "That department is already on the form.", status_code=400)
        gone = self.hx(record, "remove", self.snapshot(record, kind="department", id=str(row.id)), "intake-departments")
        self.assertNotContains(gone, "Department removed.")
        self.assertFalse(record.departments.filter(pk=row.id).exists())
        finance = self.hx(record, "field", self.snapshot(
            record, field="department", department_code="finance", checked="1",
        ), "intake-departments")
        self.assertEqual(finance.status_code, 200)
        self.assertTrue(record.departments.filter(code="finance", builtin=True).exists())
        cleared = self.hx(record, "field", self.snapshot(
            record, field="department", department_code="finance", checked="0", department=[],
        ), "intake-departments")
        self.assertNotContains(cleared, "Department removed.")
        self.assertFalse(record.departments.filter(code="finance").exists())

        first = self.hx(record, "add", self.snapshot(record, kind="write_in", write_in_name="Acme  CRM"), "intake-integrations")
        self.assertNotContains(first, "Integration added.")
        self.assertContains(first, "Acme CRM")
        second = self.hx(record, "add", self.snapshot(record, kind="write_in", write_in_name="acme crm"), "intake-integrations")
        self.assertContains(second, "That integration is already on the form.", status_code=400)
        camera = self.hx(record, "add", self.snapshot(record, kind="write_in", write_in_name="Lobby camera"), "intake-integrations")
        self.assertEqual(camera.status_code, 200)
        page = self.client.get(f"/client-intake/r/{record.token}/?step=integrations")
        self.assertNotContains(page, "Digital Twins")
        self.assertContains(page, 'type="checkbox" name="registry"')
        self.assertContains(page, 'aria-label="Add integration"')
        self.assertContains(page, 'value="github"')

    def test_packet_is_a_repeatable_current_snapshot_and_the_form_stays_editable(self):
        record, _key = self.start()
        record.organization_name = "Northwind"
        record.save(update_fields=["organization_name"])
        self.hx(record, "field", self.snapshot(record, field="registry", registry_key="github", checked="1"), "intake-integrations")
        record.refresh_from_db()
        integration = record.integrations.get(registry_key="github")
        self.hx(record, "add", self.snapshot(record, kind="question", integration=str(integration.id)), "intake-integrations")
        question = Question.objects.get(integration=integration)
        self.hx(record, "save", self.snapshot(record, **{
            f"q_{question.id}_prompt": "Who bought books?",
            f"q_{question.id}_desired": "Names.",
        }), "intake-status")
        self.hx(record, "add", self.snapshot(record, kind="write_in", write_in_name="Lobby camera"), "intake-integrations")
        self.hx(record, "add", self.snapshot(record, kind="department", department_name="Warehouse"), "intake-departments")
        record.refresh_from_db()
        before_revision, before_updated = record.revision, record.updated_at
        first = self.owner.get(f"/console/client-intakes/{record.id}/export/")
        self.assertEqual(first.status_code, 200)
        self.assertIn(f'filename="client-intake-{record.id}.json"', first["Content-Disposition"])
        packet = first.json()
        _no_version(packet)
        self.assertEqual(list(packet["sections"]), ["analytics"])
        self.assertEqual(packet["organization_name"], "Northwind")
        self.assertEqual(packet["source"], "self_serve")
        github = next(item for item in packet["sections"]["analytics"]["integrations"] if item["registry_key"] == "github")
        self.assertFalse(github["auto_provision"])
        self.assertFalse(github["device_consulting"])
        self.assertEqual(github["questions"][0]["prompt"], "Who bought books?")
        self.assertEqual(github["questions"][0]["desired_response"], "Names.")
        self.assertEqual(github["questions"][0]["provenance"], {"authored_by": "client", "placement": None})
        camera = next(item for item in packet["sections"]["analytics"]["integrations"] if item["write_in_name"] == "Lobby camera")
        self.assertFalse(camera["auto_provision"])
        self.assertTrue(camera["device_consulting"])
        self.assertIn({"code": "warehouse", "name": "Warehouse", "builtin": False}, packet["sections"]["analytics"]["departments"])
        record.refresh_from_db()
        self.assertEqual(record.revision, before_revision)
        self.assertEqual(record.updated_at, before_updated)
        self.assertIsNotNone(record.last_exported_at)
        page = self.client.get(f"/client-intake/r/{record.token}/?step=questions")
        _open_form(self, page)
        self.assertContains(page, "Who bought books?")
        edited = self.hx(record, "field", self.snapshot(
            record, field="organization_name", organization_name="Northwind Books",
        ), "intake-status")
        self.assertNotContains(edited, "Saved.")
        second = self.owner.get(f"/console/client-intakes/{record.id}/export/")
        _no_version(second.json())
        self.assertNotEqual(second.content, first.content)
        self.assertEqual(second.json()["organization_name"], "Northwind Books")

    def test_removed_registry_key_stays_visible_until_removed(self):
        schema = Schema(entities=(Entity("book", "A book.", (Field("title", "string", "Its title."),)),))
        register(Integration(
            key="northwind", display_name="Northwind Books", domain="sales_marketing",
            description="A catalog check.", schema=schema, read=lambda entity, scope: None, self_serve=True,
        ))
        try:
            record, _key = self.start()
            self.hx(record, "field", self.snapshot(record, field="registry", registry_key="northwind", checked="1"), "intake-integrations")
        finally:
            unregister("northwind")
        page = self.client.get(f"/client-intake/r/{record.token}/?step=integrations")
        self.assertContains(page, "Northwind Books")
        self.assertContains(page, "Needs review")
        self.assertNotContains(page, 'value="northwind"')
        packet = self.owner.get(f"/console/client-intakes/{record.id}/export/").json()
        row = packet["sections"]["analytics"]["integrations"][0]
        self.assertTrue(row["unresolved"])
        self.assertFalse(row["auto_provision"])

    def post_calendly(self, event, payload, *, signing_key=b"synthetic-calendly-test", signature=None):
        body = json.dumps({"event": event, "payload": payload}).encode()
        timestamp = b"1798400000"
        digest = hmac.digest(signing_key, timestamp + b"." + body, "sha256").hex()
        return Client(enforce_csrf_checks=True).post(
            "/client-intake/calendly/", body, content_type="application/json",
            HTTP_CALENDLY_WEBHOOK_SIGNATURE=signature or f"t={timestamp.decode()},v1={digest}",
        )

    @override_settings(CALENDLY_WEBHOOK_SIGNING_KEY="synthetic-calendly-test")
    def test_calendly_booking_and_cancellation_render_progress_on_all_surfaces(self):
        record, _key = self.start()
        record.contact_email = "ada@example.com"
        record.save(update_fields=["contact_email"])
        archived = ClientRecord.objects.create(
            source=ClientRecord.OWNER, contact_email=record.contact_email, token="archived",
            archived_at=datetime(2026, 12, 25, tzinfo=timezone.utc),
        )
        pages = (
            (self.owner, "/console/client-intakes/"),
            (self.owner, f"/console/client-intakes/{record.id}/"),
            *((self.client, f"/client-intake/r/{record.token}/?step={step}")
              for step in ("contact", "departments", "integrations", "questions", "workflows", "consultation")),
        )

        def progress(content):
            return re.search(rb'<div class="intake-progress[^"]*">.*?\n</div>', content, re.S)[0]

        unbooked = [progress(client.get(path).content) for client, path in pages]
        join_url = "https://teams.microsoft.com/l/meetup-join/synthetic"
        payload = {
            "email": "Ada@Example.com",
            "event": "https://api.calendly.com/scheduled_events/example",
            "uri": "https://api.calendly.com/scheduled_events/example/invitees/ada",
            "scheduled_event": {
                "start_time": "2026-12-26T18:56:00-05:00",
                "location": {"type": "microsoft_teams_conference", "join_url": join_url},
            },
        }
        response = self.post_calendly("invitee.created", payload)
        self.assertEqual(response.status_code, 200)
        record.refresh_from_db()
        archived.refresh_from_db()
        self.assertIsNone(archived.consultation_start_at)
        self.assertEqual(record.consultation_start_at, datetime(2026, 12, 26, 23, 56, tzinfo=timezone.utc))
        self.assertEqual(record.calendly_event_uri, payload["event"])
        self.assertEqual(record.calendly_invitee_uri, payload["uri"])
        self.assertEqual(record.consultation_join_url, join_url)

        for index, (client, path) in enumerate(pages):
            response = client.get(path)
            rendered = progress(response.content)
            self.assertIn(b'class="intake-progress is-booked"', rendered)
            self.assertIn(b'value="6" max="6"', rendered)
            if index < 2:
                self.assertIn(b'<time datetime="2026-12-26T23:56:00Z" data-local>Dec 26, 2026, 11:56 PM UTC</time>', rendered)
            else:
                self.assertNotIn(b"<time", rendered)
            self.assertEqual(rendered.count(b'class="intake-progress-segment is-filled"'), 6)
            if index == 1 or path.endswith(("?step=contact", "?step=consultation")):
                self.assertContains(response, f'href="{join_url}"')
            else:
                self.assertNotContains(response, join_url)
        self.assertIn(
            ".intake-progress.is-booked .intake-progress-segment {\n  background: var(--accent);",
            Path(finders.find("intake/form.css")).read_text(),
        )

        with self.assertLogs("apps.intake.services", level="INFO"):
            stale = self.post_calendly("invitee.canceled", {**payload, "uri": payload["uri"] + "-old"})
        self.assertEqual(stale.status_code, 200)
        record.refresh_from_db()
        self.assertIsNotNone(record.consultation_start_at)

        # Calendly can cancel using the invitee identifiers without a scheduled-event object.
        del payload["scheduled_event"]
        self.assertEqual(self.post_calendly("invitee.canceled", payload).status_code, 200)
        record.refresh_from_db()
        self.assertIsNone(record.consultation_start_at)
        self.assertEqual((record.calendly_event_uri, record.calendly_invitee_uri, record.consultation_join_url),
                         ("", "", ""))
        for original, (client, path) in zip(unbooked, pages):
            response = client.get(path)
            self.assertEqual(progress(response.content), original)
            self.assertNotContains(response, join_url)

        payload["scheduled_event"] = {"start_time": "2026-12-26T23:56:00Z"}
        self.assertEqual(self.post_calendly("invitee.created", payload).status_code, 200)
        record.refresh_from_db()
        self.assertIsNotNone(record.consultation_start_at)
        self.assertEqual(record.consultation_join_url, "")
        self.assertNotContains(self.owner.get(pages[1][1]), "Join meeting")

    @override_settings(CALENDLY_WEBHOOK_SIGNING_KEY="synthetic-calendly-test")
    def test_calendly_rejects_bad_signature_and_unset_key(self):
        record, _key = self.start()
        record.contact_email = "ada@example.com"
        record.save(update_fields=["contact_email"])
        payload = {
            "email": record.contact_email, "event": "event-uri", "uri": "invitee-uri",
            "scheduled_event": {"start_time": "2026-12-26T23:56:00Z"},
        }
        response = self.post_calendly("invitee.created", payload, signing_key=b"wrong")
        self.assertEqual(response.status_code, 401)
        with override_settings(CALENDLY_WEBHOOK_SIGNING_KEY=""):
            response = self.post_calendly("invitee.created", payload)
        self.assertEqual(response.status_code, 401)
        record.refresh_from_db()
        self.assertIsNone(record.consultation_start_at)

    @override_settings(CALENDLY_WEBHOOK_SIGNING_KEY="synthetic-calendly-test")
    def test_calendly_accepts_and_logs_unmatched_email_without_changing_state(self):
        record, _key = self.start()
        record.contact_email = "ada@example.com"
        record.save(update_fields=["contact_email"])
        payload = {
            "email": "unknown@example.com", "event": "event-uri", "uri": "invitee-uri",
            "scheduled_event": {"start_time": "2026-12-26T23:56:00Z"},
        }
        with self.assertLogs("apps.intake.services", level="INFO") as logs:
            response = self.post_calendly("invitee.created", payload)
        self.assertEqual(response.status_code, 200)
        self.assertIn("matched no open intake booking", logs.output[0])
        self.assertNotIn(payload["email"], logs.output[0])
        record.refresh_from_db()
        self.assertIsNone(record.consultation_start_at)

    @override_settings(INTAKE_JULIA_SECRET="julia-test-secret")
    def test_julia_is_authenticated_and_idempotent_per_call(self):
        body = {"call_id": "call-1", "email": "ada@example.com", "name": "Ada", "organization": "Northwind"}
        denied = self.client.post(
            "/client-intake/julia/", json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION="Bearer wrong-secret",
        )
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json(), {"ok": False})
        self.assertNotIn("error", denied.json())
        mismatch = self.client.post(
            "/client-intake/julia/", json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION="Bearer short",
        )
        self.assertEqual(mismatch.status_code, 401)
        with override_settings(INTAKE_JULIA_SECRET=""):
            closed = self.client.post(
                "/client-intake/julia/", json.dumps(body), content_type="application/json",
                HTTP_AUTHORIZATION="Bearer julia-test-secret",
            )
        self.assertEqual(closed.json(), {"ok": False})
        first = self.client.post(
            "/client-intake/julia/", json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION="Bearer julia-test-secret",
        )
        self.assertEqual(first.json(), {"results": [{"result": "The intake form email was sent to ada@example.com."}]})
        record = ClientRecord.objects.get(vapi_call_id="call-1")
        self.assertNotIn(record.token, first.content.decode())
        message = OutboxMessage.objects.get(kind="intake")
        self.assertEqual(message.to_email, "ada@example.com")
        self.assertIn(record.token, message.body)
        self.assertIn("Hi Ada,", message.body)
        self.assertIn("Once you’ve saved a first draft", message.body)
        self.assertIn("ABOS Client Intake Wizard", message.html_body)
        self.assertIn(record.token, message.html_body)
        second = self.client.post(
            "/client-intake/julia/", json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION="Bearer julia-test-secret",
        )
        self.assertEqual(second.json(), {"results": [{
            "result": "The intake form email was already sent for this call; the caller already has their link.",
        }]})
        self.assertEqual(ClientRecord.objects.filter(vapi_call_id="call-1").count(), 1)
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 1)
        record.refresh_from_db()
        self.assertEqual(record.contact_phone, "")
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        self.assertContains(detail, "<dt>Vapi call ID</dt><dd><code>call-1</code></dd>", html=True)
        self.assertNotContains(detail, "start_key")

        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.assertEqual(drain(), {"sent": 1, "failed": 0})
        [sent] = mail.outbox
        self.assertEqual(sent.to, ["ada@example.com"])
        url = resume_url(record.token)
        self.assertIn(url, sent.body)
        self.assertNotIn("Scan to pick up", sent.body)
        parts = list(sent.message().walk())
        [html_part] = [part for part in parts if part.get_content_type() == "text/html"]
        document = html.fromstring(html_part.get_payload(decode=True))
        [image] = document.xpath('//img[starts-with(@src, "cid:")]')
        self.assertIn(url, document.xpath("//a/@href"))
        self.assertTrue(image.get("alt"))
        [qr] = [part for part in parts if part.get_content_type() == "image/png"]
        self.assertEqual(qr["Content-ID"], f'<{image.get("src").removeprefix("cid:")}>')
        self.assertEqual(qr.get_content_disposition(), "inline")
        expected = BytesIO()
        segno.make_qr(url).save(expected, kind="png", scale=6)
        self.assertEqual(qr.get_payload(decode=True), expected.getvalue())
        message.refresh_from_db()
        self.assertEqual(message.qr_url, "")

    @override_settings(INTAKE_JULIA_SECRET="julia-test-secret")
    def test_julia_uses_vapi_envelope_call_ids(self):
        def post(envelope):
            return self.client.post(
                "/client-intake/julia/", json.dumps(envelope), content_type="application/json",
                HTTP_AUTHORIZATION="Bearer julia-test-secret",
            )

        arguments = {"email": "ada@example.com"}
        function = {"name": "start_client_intake", "arguments": arguments}
        calls = [{"id": "tool-1", "function": function}]
        nested = {"message": {"call": {"id": "call-1"}, "toolCallList": calls}}
        top_level = {
            "call": {"id": "call-2"},
            "toolCalls": [{"id": "tool-2", "function": {
                **function, "arguments": json.dumps({**arguments, "call_id": "call-1"}),
            }}],
        }
        no_call = {"message": {"toolCallList": calls}}
        def success(tool_id):
            return {"results": [{"toolCallId": tool_id, "result": "The intake form email was sent to ada@example.com."}]}

        nested["message"]["call"]["transcript"] = "x" * 65_536
        self.assertEqual(post(nested).json(), success("tool-1"))
        retry = {"message": {**nested["message"], "toolCallList": [{**calls[0], "id": "tool-retry"}]}}
        self.assertEqual(post(retry).json(), {"results": [{
            "toolCallId": "tool-retry",
            "result": "The intake form email was already sent for this call; the caller already has their link.",
        }]})
        self.assertEqual(ClientRecord.objects.count(), 1)
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 1)
        self.assertEqual(post(top_level).json(), success("tool-2"))
        self.assertEqual(post(no_call).json(), success("tool-1"))
        self.assertEqual(post(no_call).json(), success("tool-1"))
        self.assertEqual(ClientRecord.objects.filter(vapi_call_id__isnull=True).count(), 2)
        self.assertEqual(ClientRecord.objects.filter(vapi_call_id="call-2").count(), 1)
        messages = list(OutboxMessage.objects.filter(kind="intake").values_list("to_email", "body"))
        self.assertEqual(len(messages), 4)
        for record in ClientRecord.objects.all():
            self.assertEqual(sum(email == arguments["email"] and record.token in body for email, body in messages), 1)

        nested["message"]["call"]["transcript"] = "x" * 1_048_576
        huge = post(nested)
        self.assertEqual(huge.status_code, 413)
        self.assertEqual(huge.json(), {"ok": False})
        self.assertEqual(ClientRecord.objects.count(), 4)
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 4)

    @override_settings(INTAKE_JULIA_SECRET="julia-test-secret")
    def test_julia_returns_validation_error_for_tool_call(self):
        response = self.client.post(
            "/client-intake/julia/",
            json.dumps({"message": {"toolCallList": [{
                "id": "tool-invalid",
                "function": {"name": "start_client_intake", "arguments": {"email": "invalid"}},
            }]}}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer julia-test-secret",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"results": [{
            "toolCallId": "tool-invalid", "error": "Enter a valid email address.",
        }]})
        self.assertFalse(ClientRecord.objects.exists())
        self.assertFalse(OutboxMessage.objects.exists())

    @override_settings(INTAKE_JULIA_SECRET="julia-test-secret")
    def test_phone_follows_the_contact_field_on_every_door(self):
        def post(body):
            return self.client.post(
                "/client-intake/julia/", json.dumps(body), content_type="application/json",
                HTTP_AUTHORIZATION="Bearer julia-test-secret",
            )

        first = post({
            "call_id": "call-phone", "email": "ada@example.com", "name": "Ada",
            "organization": "Northwind", "phone": "+1 229 555 0100",
        })
        self.assertEqual(first.json(), {"results": [{"result": "The intake form email was sent to ada@example.com."}]})
        record = ClientRecord.objects.get(vapi_call_id="call-phone")
        self.assertEqual(record.contact_phone, "+1 229 555 0100")
        alias = post({
            "call_id": "call-phone-alias", "contact_email": "bea@example.com",
            "contact_name": "Bea", "organization_name": "Contoso", "contact_phone": "229-555-0199",
        })
        self.assertEqual(alias.json(), {"results": [{"result": "The intake form email was sent to bea@example.com."}]})
        alias_record = ClientRecord.objects.get(vapi_call_id="call-phone-alias")
        self.assertEqual(alias_record.contact_phone, "229-555-0199")
        preferred = post({
            "call_id": "call-phone-preferred", "email": "cy@example.com",
            "phone": "229-555-0101", "contact_phone": "404-555-0199",
        })
        self.assertEqual(preferred.json(), {"results": [{"result": "The intake form email was sent to cy@example.com."}]})
        preferred_record = ClientRecord.objects.get(vapi_call_id="call-phone-preferred")
        self.assertEqual(preferred_record.contact_phone, "229-555-0101")
        replay = post({
            "call_id": "call-phone", "email": "ada@example.com", "phone": "+1 404 555 0199",
        })
        self.assertEqual(replay.json(), {"results": [{
            "result": "The intake form email was already sent for this call; the caller already has their link.",
        }]})
        record.refresh_from_db()
        self.assertEqual(record.contact_phone, "+1 229 555 0100")
        self.assertEqual(ClientRecord.objects.filter(vapi_call_id="call-phone").count(), 1)
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 3)
        too_long = post({"call_id": "call-phone-long", "email": "ada@example.com", "phone": "1" * 41})
        self.assertEqual(too_long.status_code, 200)
        self.assertEqual(too_long.json(), {"results": [{"error": "That is too long."}]})
        self.assertFalse(ClientRecord.objects.filter(vapi_call_id="call-phone-long").exists())
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        self.assertContains(detail, "Ada")
        self.assertContains(detail, "ada@example.com")
        self.assertContains(detail, "+1 229 555 0100")
        packet = self.owner.get(f"/console/client-intakes/{record.id}/export/").json()
        self.assertEqual(packet["contact_phone"], "+1 229 555 0100")
        self.assertEqual(packet["contact_name"], "Ada")
        self.assertEqual(packet["contact_email"], "ada@example.com")

        started, _key = self.start()
        form = self.client.get(f"/client-intake/r/{started.token}/")
        self.assertContains(form, 'name="contact_phone"')
        self.assertContains(form, 'autocomplete="tel"')
        self.assertContains(form, 'maxlength="40"')
        saved = self.hx(started, "field", {
            "field": "contact_phone", "contact_phone": "229-555-0142", "revision": started.revision,
        }, "intake-status")
        self.assertNotContains(saved, "Saved.")
        started.refresh_from_db()
        self.assertEqual(started.contact_phone, "229-555-0142")
        self.assertEqual(started.revision, 2)
        confirm = self.hx(started, "save", self.snapshot(started, contact_phone="229-555-0148"), "intake-status")
        self.assertNotContains(confirm, "We have your data. This form stays open.")
        started.refresh_from_db()
        self.assertEqual(started.contact_phone, "229-555-0148")
        self_detail = self.owner.get(f"/console/client-intakes/{started.id}/")
        self.assertContains(self_detail, "229-555-0148")
        self.assertContains(self_detail, "STEP 1 OF 6")
        self_packet = self.owner.get(f"/console/client-intakes/{started.id}/export/").json()
        self.assertEqual(self_packet["contact_phone"], "229-555-0148")
        self.assertEqual(self_packet["source"], "self_serve")

        opened = self.owner.post("/console/client-intakes/start/", follow=False)
        self.assertEqual(opened.status_code, 303)
        owner_record = ClientRecord.objects.get(source=ClientRecord.OWNER)
        owner_form = self.client.get(f"/client-intake/r/{owner_record.token}/")
        self.assertContains(owner_form, 'name="contact_phone"')
        owner_saved = self.hx(owner_record, "field", {
            "field": "contact_phone", "contact_phone": "229-555-0177", "revision": owner_record.revision,
        }, "intake-status")
        self.assertNotContains(owner_saved, "Saved.")
        owner_record.refresh_from_db()
        self.assertEqual(owner_record.contact_phone, "229-555-0177")
        owner_detail = self.owner.get(f"/console/client-intakes/{owner_record.id}/")
        self.assertContains(owner_detail, "229-555-0177")
        owner_packet = self.owner.get(f"/console/client-intakes/{owner_record.id}/export/").json()
        self.assertEqual(owner_packet["contact_phone"], "229-555-0177")
        self.assertEqual(owner_packet["source"], "owner")

    def test_admin_lists_partial_forms_and_archives_them(self):
        empty_list = self.owner.get("/console/client-intakes/")
        self.assertContains(empty_list, 'class="app-frame app-signed-in"')
        self.assertContains(empty_list, "No open intakes")
        self.assertContains(empty_list, '<th scope="col">Organization</th>', html=True)
        empty_archive = self.owner.get("/console/client-intakes/?tab=archived")
        self.assertContains(empty_archive, "No archived intakes")
        record, key = self.start()
        record.organization_name = "Partial Co"
        record.save(update_fields=["organization_name"])
        listing = self.owner.get("/console/client-intakes/")
        self.assertContains(listing, "Partial Co")
        self.assertContains(listing, "Self-serve")
        status_cell, label, value, maximum = _step_meter(listing.content, _STATUS_CELL)
        self.assertIn("Open", status_cell.text_content())
        self.assertEqual((label, value, maximum), ("STEP 1 OF 6", "0", "6"))
        self.assertNotContains(listing, f"/console/client-intakes/{record.id}/delete/")
        self.assertContains(listing, "Client intakes")
        self.assertFalse(html.fromstring(listing.content).xpath('//*[@data-shell-back or @data-policy-back]'))
        self.assertEqual(
            html.fromstring(listing.content).xpath('//*[contains(@class,"list-heading")]//a'),
            [],
        )
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        self.assertContains(detail, "Partial Co")
        self.assertContains(detail, 'class="app-frame app-signed-in"')
        [back] = html.fromstring(detail.content).xpath(
            '//header[contains(@class,"list-heading")]/a[@data-shell-back]'
        )
        self.assertEqual(back.get("class"), "shell-dismiss")
        self.assertEqual(back.get("aria-label"), "Back to Client intakes")
        self.assertEqual(back.get("title"), "Back to Client intakes")
        self.assertEqual(back.get("href"), "/console/client-intakes/")
        self.assertEqual(
            back.xpath("./svg/path/@d"),
            ["m9 5-5 5 5 5M4 10h10a5 5 0 0 1 0 10h-2"],
        )
        self.assertEqual("".join(back.itertext()).strip(), "")
        status_row, label, value, maximum = _step_meter(detail.content, _STATUS_ROW)
        self.assertIn("Open", status_row.text_content())
        self.assertEqual((label, value, maximum), ("STEP 1 OF 6", "0", "6"))
        [copy_button] = html.fromstring(detail.content).xpath("//*[@data-copy-share]")
        # Match the clipboard handler's closest("#intake-issued") lookup.
        [copy_scope] = copy_button.xpath('ancestor-or-self::*[@id="intake-issued"][1]')
        [copy_value] = copy_scope.xpath(".//*[@data-copy-value]")
        self.assertIn("shell-dismiss", copy_button.get("class", ""))
        self.assertTrue(copy_button.xpath('ancestor::div[contains(@class, "intake-resume-link")][1]'))
        self.assertEqual(copy_value.text_content(), resume_url(record.token))
        self.assertTrue(copy_scope.xpath('.//*[@role="status"]'))
        self.assertContains(detail, f'href="{resume_url(record.token)}?preview=1" target="_blank"')
        self.assertNotContains(detail, "<h2>Departments</h2>", html=True)
        self.assertContains(detail, ">Capture deployment packet<")
        self.assertContains(detail, ">Archive<")
        self.assertNotContains(detail, ">Delete<")
        self.assertNotContains(detail, key)
        started = self.owner.post("/console/client-intakes/start/", follow=False)
        self.assertEqual(started.status_code, 303)
        self.assertEqual(OutboxMessage.objects.filter(kind="intake").count(), 0)
        self.assertEqual(ClientRecord.objects.filter(source="owner").count(), 1)
        empty_detail = self.owner.get(started["Location"])
        self.assertContains(empty_detail, "Not provided", count=3)
        self.assertContains(empty_detail, "Not captured")
        self.assertContains(empty_detail, ">OPEN FORM<")
        archived = self.owner.post(f"/console/client-intakes/{record.id}/archive/", follow=True)
        self.assertContains(archived, "Archived")
        [archived_back] = html.fromstring(archived.content).xpath(
            '//header[contains(@class,"list-heading")]/a[@data-shell-back]'
        )
        self.assertEqual(archived_back.get("href"), "/console/client-intakes/?tab=archived")
        archived_row, label, value, maximum = _step_meter(archived.content, _STATUS_ROW)
        self.assertIn("Archived", archived_row.text_content())
        self.assertEqual((label, value, maximum), ("STEP 1 OF 6", "0", "6"))
        self.assertContains(archived, "The resume link is unavailable while this form is archived.")
        self.assertContains(archived, record.token)
        self.assertNotContains(archived, ">OPEN FORM<")
        hidden = self.client.get(f"/client-intake/r/{record.token}/")
        unknown = self.client.get("/client-intake/r/" + ("b" * 43) + "/")
        self.assertEqual(_stable(hidden.content), _stable(unknown.content))
        stale = self.client.get("/client-intake/")
        self.assertContains(stale, ">Start<")
        self.assertNotContains(stale, record.token)
        self.assertEqual(ClientRecord.objects.filter(start_key=key).count(), 1)
        open_rows = self.owner.get("/console/client-intakes/")
        self.assertNotContains(open_rows, "Partial Co")
        filed = self.owner.get("/console/client-intakes/?tab=archived")
        self.assertContains(filed, "Partial Co")
        archived_cell, label, value, maximum = _step_meter(filed.content, _STATUS_CELL)
        self.assertIn("Archived", archived_cell.text_content())
        self.assertEqual((label, value, maximum), ("STEP 1 OF 6", "0", "6"))
        [delete_button] = html.fromstring(filed.content).xpath(
            '//tbody/tr/td[last()]/button[@class="abos-delete"]'
        )
        self.assertEqual(delete_button.get("hx-post"), f"/console/client-intakes/{record.id}/delete/")
        self.assertEqual(delete_button.get("data-delete-consequence"), "Permanently delete the intake for Partial Co and all its data?")
        self.assertEqual(delete_button.get("aria-label"), "Delete Partial Co")
        self.assertEqual(delete_button.get("title"), "Delete Partial Co")
        self.assertIn("M3 6h18", html.tostring(delete_button).decode())
        self.assertEqual(delete_button.get("data-delete-name"), "intake for Partial Co")
        self.assertEqual(delete_button.get("data-delete-kind"), "intake")
        self.assertInHTML(render_to_string("core/icon.html", {"icon": "trash"}), html.tostring(delete_button).decode())
        exported = self.owner.get(f"/console/client-intakes/{record.id}/export/")
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(exported.json()["organization_name"], "Partial Co")
        restored = self.owner.post(f"/console/client-intakes/{record.id}/unarchive/", follow=True)
        self.assertContains(restored, ">Archive<")
        self.assertEqual(self.client.get(f"/client-intake/r/{record.token}/").status_code, 200)

    def test_admin_delete_refuses_open_intake(self):
        record, _ = self.start()
        response = self.owner.post(f"/console/client-intakes/{record.id}/delete/")
        self.assertContains(response, "Archive this intake before deleting it.", status_code=409)
        self.assertTrue(ClientRecord.objects.filter(pk=record.pk, archived_at__isnull=True).exists())

    def test_admin_delete_removes_archived_intake_and_children(self):
        record, _ = self.start()
        record.consultation_start_at = datetime(2026, 12, 25, tzinfo=timezone.utc)
        record.calendly_event_uri = "https://api.calendly.com/scheduled_events/example"
        record.calendly_invitee_uri = record.calendly_event_uri + "/invitees/example"
        record.save(update_fields=["consultation_start_at", "calendly_event_uri", "calendly_invitee_uri"])
        department = record.departments.create(code="operations", name="Operations")
        integration = record.integrations.create(write_in_name="Example", label_snapshot="Example")
        question = integration.questions.create(prompt="What is the status?", desired_response="Ready")
        document = record.workflow_documents.create(name="workflow.txt", size_bytes=4, content=b"test")
        receipt = record.receipts.create(key="mutation")
        path = f"/console/client-intakes/{record.id}/delete/"
        self.assertEqual(self.owner.post(f"/console/client-intakes/{record.id}/archive/").status_code, 303)
        staff = Client()
        staff.force_login(member(
            self.world.olive, self.world.acme, "staff@acme.example",
            (self.world.acme_root, "agora.tenant_admin"),
        ))
        self.assertEqual(staff.post(path).status_code, 404)
        self.assertEqual(self.owner.get(path).status_code, 405)

        response = self.owner.post(path, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], "/console/client-intakes/?tab=archived")
        for deleted in (record, department, integration, question, document, receipt):
            with self.subTest(model=type(deleted).__name__):
                self.assertFalse(type(deleted).objects.filter(pk=deleted.pk).exists())
        self.assertContains(self.owner.get(response["HX-Redirect"]), "No archived intakes")
        self.assertEqual(self.owner.post(path).status_code, 404)

    def test_first_step_back_uses_the_intake_admin_gate(self):
        record, _ = self.start()
        path = f"/client-intake/r/{record.token}/"
        detail = f"/console/client-intakes/{record.id}/"
        nav_links = '//nav[@aria-label="Wizard steps"]/a'
        staff = Client()
        staff.force_login(member(
            self.world.olive, self.world.acme, "staff@acme.example",
            (self.world.acme_root, "agora.tenant_admin"),
        ))

        for viewer, client in (("anonymous", self.client), ("tenant admin", staff), ("owner", self.owner)):
            with self.subTest(viewer=viewer):
                first = client.get(path)
                self.assertContains(first, "STEP 1 OF 6")
                links = html.fromstring(first.content).xpath(nav_links)
                if client is self.owner:
                    [back] = links
                    self.assertEqual(back.text_content().strip(), "‹ BACK")
                    self.assertEqual(back.get("href"), detail)
                    self.assertIsNone(back.get("hx-post"))
                    self.assertTemplateUsed(client.get(back.get("href")), "intake/admin_detail.html")
                else:
                    self.assertEqual(links, [])

                later = client.get(path + "?step=departments")
                self.assertContains(later, "STEP 2 OF 6")
                [back] = html.fromstring(later.content).xpath(nav_links)
                self.assertEqual(back.get("href"), "?step=contact")
                response = client.post(
                    back.get("hx-post"),
                    {"wizard_step": "departments", "revision": record.revision, **json.loads(back.get("hx-vals"))},
                    HTTP_HX_REQUEST="true", HTTP_HX_TARGET="intake-status",
                )
                self.assertEqual(response["HX-Redirect"], path + "?step=contact")
                record.refresh_from_db()

    def test_admin_gate_and_pagination(self):
        guest = Client()
        self.assertRedirects(
            guest.get("/console/client-intakes/"), "/login/?next=/console/client-intakes/",
            fetch_redirect_response=False,
        )
        wes = member(
            self.world.olive, self.world.acme, "wes@acme.example",
            (self.world.acme_root, "agora.tenant_admin"),
        )
        staff = Client()
        staff.force_login(wes)
        self.assertEqual(staff.get("/console/client-intakes/").status_code, 404)
        _globex, gina, _root = self.world.second_tenant()
        other = Client()
        other.force_login(gina)
        self.assertEqual(other.get("/console/client-intakes/").status_code, 404)
        home = self.owner.get("/")
        self.assertContains(home, "Client intakes")
        self.assertNotContains(staff.get("/"), "Client intakes")
        for _ in range(26):
            from apps.intake.services import create_owner
            create_owner()
        page = self.owner.get("/console/client-intakes/?page=2")
        self.assertContains(page, 'class="stat-table-page" aria-current="page"')
        self.assertContains(page, ">Previous<")
        self.assertContains(page, ">Next<")

    def test_guide_link_is_on_the_first_page_and_the_gate_is_a_callout(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        guide = (
            'href="/static/intake/ABOS-Client-Intake-Wizard-Guide.pdf"'
            ' target="_blank" rel="noopener"'
        )
        form = self.client.get(path)
        self.assertContains(form, guide)
        self.assertContains(form, ">Intake Guide (PDF)<")
        self.assertContains(form, 'class="intake-step-bar"')
        self.assertEqual(form.content.decode().count("Intake Guide (PDF)"), 1)
        [guide_link] = html.fromstring(form.content).xpath(
            '//header//a[normalize-space()="Intake Guide (PDF)"]'
        )
        guide_line = guide_link.getparent()
        self.assertEqual(guide_line.get("class"), "intake-guide")
        [issued] = guide_line.xpath('preceding-sibling::*[@id="intake-issued"]')
        self.assertIs(issued.getparent(), guide_line.getparent())
        self.assertFalse(guide_link.xpath('ancestor::*[@id="intake-issued"]'))
        self.assertFalse(guide_link.xpath(".//*"))
        departments = self.client.get(path + "?step=departments")
        self.assertNotContains(departments, "Intake Guide (PDF)")
        self.assertContains(departments, 'class="intake-step-bar"')
        self.assertContains(departments, ">NEXT STEP<")
        locked = self.client.get(path + "?step=consultation")
        self.assertContains(locked, 'class="callout callout--info"')
        self.assertContains(locked, 'href="?step=departments"')
        self.assertContains(locked, 'href="?step=integrations"')
        self.assertContains(locked, "Select at least one department in Departments.")
        self.assertNotContains(locked, "<ul>")
        self.assertNotContains(locked, "<li>")

    def test_segment_links_save_any_step_and_the_admin_echo_stays_plain(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        form = self.client.get(path)
        segments = html.fromstring(form.content).xpath('//nav[@class="intake-progress-bar"]/a')
        self.assertEqual(
            [(link.get("aria-label"), link.get("href"), link.get("class")) for link in segments],
            [
                ("Contact", "?step=contact", "intake-progress-segment is-upcoming is-current"),
                ("Departments", "?step=departments", "intake-progress-segment is-upcoming"),
                ("Integrations", "?step=integrations", "intake-progress-segment is-upcoming"),
                ("Questions", "?step=questions", "intake-progress-segment is-upcoming"),
                ("Workflows", "?step=workflows", "intake-progress-segment is-upcoming"),
                ("Consultation", "?step=consultation", "intake-progress-segment is-upcoming"),
            ],
        )
        self.assertEqual(segments[0].get("aria-current"), "step")
        [meter] = html.fromstring(form.content).xpath('//progress[@aria-label="Wizard progress"]')
        self.assertEqual((meter.get("value"), meter.get("max")), ("0", "6"))
        self.assertContains(form, ">NEXT STEP<")
        self.assertNotContains(form, ">BACK<")

        response = self.hx(record, "save", {
            "organization_name": "Northwind", "contact_name": "Ada",
            "contact_email": "ada@example.com", "contact_phone": "229-555-0199",
            "wizard_step": "contact", "navigate": "questions", "revision": record.revision,
        }, "intake-status")
        self.assertEqual(response.headers["HX-Redirect"], path + "?step=questions")
        record.refresh_from_db()
        self.assertEqual(record.contact_name, "Ada")
        self.assertEqual(record.contact_phone, "229-555-0199")
        questions = self.client.get(path + "?step=questions")
        self.assertContains(questions, "STEP 4 OF 6")
        self.assertContains(questions, 'class="intake-step-bar"')
        self.assertContains(questions, ">NEXT STEP<")
        self.assertContains(questions, '<span aria-hidden="true">‹</span> BACK')
        self.assertContains(questions, 'aria-current="step"')
        current = html.fromstring(questions.content).xpath('//a[@aria-current="step"]')
        self.assertEqual([link.get("aria-label") for link in current], ["Questions"])
        locked = self.client.get(path + "?step=consultation")
        self.assertContains(locked, "STEP 6 OF 6")
        self.assertNotContains(locked, "https://calendly.com/charlie-junglestem/30min")

        listing = self.owner.get("/console/client-intakes/")
        [progress] = html.fromstring(listing.content).xpath('//div[@class="intake-progress"]')
        self.assertFalse(progress.xpath(".//a"))
        filled_contact = [
            "intake-progress-segment is-filled",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
        ]
        self.assertEqual(
            [node.get("class") for node in progress.xpath('.//*[contains(@class, "intake-progress-segment")]')],
            filled_contact,
        )
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        [detail_progress] = html.fromstring(detail.content).xpath('//div[@class="intake-progress"]')
        self.assertFalse(detail_progress.xpath(".//a"))
        self.assertEqual(
            [node.get("class") for node in detail_progress.xpath('.//*[contains(@class, "intake-progress-segment")]')],
            filled_contact,
        )

    def test_progress_segments_follow_saved_data_not_position(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"

        def paint(step):
            return {
                item["key"]: (item["state"], item["current"])
                for item in wizard_progress(step, record)["steps"]
            }

        def segment_classes(content):
            [bar] = html.fromstring(content).xpath(
                '//*[contains(concat(" ", normalize-space(@class), " "), " intake-progress ")]',
            )
            return [node.get("class") for node in bar.xpath('.//*[contains(@class, "intake-progress-segment")]')]

        self.assertEqual(
            [step["key"] for step in wizard_progress("contact", record)["steps"]], list(WIZARD_STEPS),
        )
        self.assertEqual(wizard_progress("contact", record)["completed"], 0)
        self.assertEqual(paint("contact")["contact"], ("upcoming", True))
        self.assertEqual(paint("workflows")["workflows"], ("upcoming", True))
        self.assertTrue(all(state == "upcoming" for state, _current in paint("contact").values()))
        untouched = saved_progress(record)
        self.assertEqual((untouched["number"], untouched["completed"]), (1, 0))
        self.assertTrue(all(step["state"] == "upcoming" and not step["current"] for step in untouched["steps"]))

        record.organization_name = "Northwind"
        record.contact_name = "Ada"
        record.contact_email = "ada@example.com"
        record.company_website_url = "https://northwind.example"
        record.save(update_fields=[
            "organization_name", "contact_name", "contact_email", "company_website_url",
        ])
        record.workflow_documents.create(
            name="Light-mode logo.png", size_bytes=3, content=b"png", logo_mode="light",
        )
        self.assertEqual(paint("contact")["contact"], ("upcoming", True))
        self.assertEqual(paint("workflows")["workflows"], ("upcoming", True))
        record.contact_phone = "   "
        record.save(update_fields=["contact_phone"])
        self.assertEqual(paint("contact")["contact"][0], "upcoming")
        record.contact_phone = "229-555-0100"
        record.save(update_fields=["contact_phone"])
        self.assertEqual(paint("departments")["contact"], ("filled", False))

        record.departments.create(code="finance", name="Finance", builtin=True, position=0)
        self.assertEqual(paint("contact")["departments"], ("filled", False))
        record.departments.all().delete()
        self.assertEqual(paint("workflows")["departments"], ("upcoming", False))

        integration = record.integrations.create(
            registry_key="", write_in_name="Lobby camera", label_snapshot="Lobby camera", position=0,
        )
        self.assertEqual(paint("contact")["integrations"], ("filled", False))
        question = Question.objects.create(integration=integration, position=0, prompt="", desired_response="")
        self.assertEqual(paint("contact")["questions"], ("upcoming", False))
        question.prompt = "   "
        question.desired_response = "A short list"
        question.save(update_fields=["prompt", "desired_response"])
        self.assertEqual(paint("contact")["questions"], ("upcoming", False))
        question.prompt = "Who bought books?"
        question.save(update_fields=["prompt"])
        self.assertEqual(paint("contact")["questions"], ("filled", False))
        self.assertEqual(paint("contact")["workflows"][0], "upcoming")
        record.workflow_documents.create(name="runbook.txt", size_bytes=4, content=b"test", logo_mode="")
        self.assertEqual(paint("contact")["workflows"], ("filled", False))
        self.assertEqual(paint("contact")["consultation"], ("upcoming", False))
        self.assertEqual(wizard_progress("contact", record)["completed"], 4)
        self.assertEqual((saved_progress(record)["number"], saved_progress(record)["completed"]), (2, 4))

        start = self.client.get(path)
        self.assertContains(start, "STEP 1 OF 6")
        self.assertEqual(segment_classes(start.content), [
            "intake-progress-segment is-filled is-current",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-upcoming",
        ])
        [meter] = html.fromstring(start.content).xpath('//progress[@aria-label="Wizard progress"]')
        self.assertEqual((meter.get("value"), meter.get("max")), ("4", "6"))

        workflows = self.client.get(path + "?step=workflows")
        self.assertContains(workflows, "STEP 5 OF 6")
        self.assertEqual(segment_classes(workflows.content), [
            "intake-progress-segment is-filled",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled is-current",
            "intake-progress-segment is-upcoming",
        ])
        echo = [
            "intake-progress-segment is-filled",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-filled",
            "intake-progress-segment is-upcoming",
        ]
        listing = self.owner.get("/console/client-intakes/")
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        self.assertEqual(segment_classes(listing.content), echo)
        self.assertEqual(segment_classes(detail.content), echo)
        _cell, label, value, maximum = _step_meter(listing.content, _STATUS_CELL)
        self.assertEqual((label, value, maximum), ("STEP 2 OF 6", "4", "6"))
        _row, label, value, maximum = _step_meter(detail.content, _STATUS_ROW)
        self.assertEqual((label, value, maximum), ("STEP 2 OF 6", "4", "6"))

        question.prompt = ""
        question.save(update_fields=["prompt"])
        self.assertEqual(paint("questions")["questions"], ("upcoming", True))
        question.delete()
        self.assertEqual(paint("questions")["questions"], ("upcoming", True))
        self.assertEqual(paint("questions")["integrations"][0], "filled")
        record.workflow_documents.filter(logo_mode="").delete()
        self.assertEqual(paint("workflows")["workflows"], ("upcoming", True))
        integration.delete()
        self.assertEqual(paint("integrations")["integrations"], ("upcoming", True))
        self.assertEqual(paint("integrations")["contact"][0], "filled")

        record.consultation_start_at = datetime(2026, 12, 26, 23, 56, tzinfo=timezone.utc)
        record.save(update_fields=["consultation_start_at"])
        self.assertEqual(paint("contact")["consultation"], ("filled", False))
        self.assertEqual(paint("contact")["departments"], ("upcoming", False))
        for client, url in (
            (self.client, path),
            (self.client, path + "?step=departments"),
            (self.owner, "/console/client-intakes/"),
            (self.owner, f"/console/client-intakes/{record.id}/"),
        ):
            rendered = re.search(rb'<div class="intake-progress[^"]*">.*?\n</div>', client.get(url).content, re.S)[0]
            self.assertIn(b'class="intake-progress is-booked"', rendered)
            self.assertEqual(rendered.count(b'class="intake-progress-segment is-filled"'), 6)
            self.assertNotIn(b"is-upcoming", rendered)
            self.assertNotIn(b"is-current", rendered)

    def _department_values(self, content):
        return html.fromstring(content).xpath(
            '//fieldset[@id="intake-departments"]//input[@name="department"]/@value',
        )

    def test_every_door_copies_the_canonical_department_registry(self):
        from apps.intake.services import create_julia, create_owner, create_self_serve

        expected = [{"code": code, "name": name} for code, name in BUILTIN_DEPARTMENTS]
        started, created = create_self_serve(secrets.token_urlsafe(24))
        self.assertTrue(created)
        owned = create_owner()
        julia, created = create_julia(call_id="snap-call", email="ada@example.com", name="Ada")
        self.assertTrue(created)
        self.assertEqual(julia.contact_email, "ada@example.com")
        for record in (started, owned, julia):
            self.assertEqual(record.department_snapshot, expected)

    def test_an_existing_record_keeps_its_snapshot_when_the_registry_changes(self):
        record, _key = self.start()
        original = [{"code": code, "name": name} for code, name in BUILTIN_DEPARTMENTS]
        self.assertEqual(record.department_snapshot, original)
        path = f"/client-intake/r/{record.token}/?step=departments"
        changed = (
            ("customer_service", "Client Care"),
            ("legal", "Legal"),
            ("finance", "Finance"),
            ("operations", "Operations"),
            ("human_resources", "Human Resources"),
            ("sales_marketing", "Sales & Marketing"),
        )
        with patch("apps.access.services.BUILTIN_DEPARTMENTS", changed):
            page = self.client.get(path)
            self.assertEqual(self._department_values(page.content), [item["code"] for item in original])
            self.assertContains(page, "Customer Service")
            self.assertNotContains(page, "Client Care")
            self.assertNotContains(page, "Legal")
            rejected = self.hx(record, "field", self.snapshot(
                record, field="department", department_code="legal", checked="1",
            ), "intake-departments")
            self.assertContains(rejected, "Choose a department from the list.", status_code=400)
            self.assertFalse(record.departments.filter(code="legal").exists())
            fresh, _fresh_key = self.start()
        fresh_page = self.client.get(f"/client-intake/r/{fresh.token}/?step=departments")
        self.assertEqual(fresh.department_snapshot, [{"code": code, "name": name} for code, name in changed])
        self.assertEqual(self._department_values(fresh_page.content), [code for code, _name in changed])
        self.assertContains(fresh_page, "Client Care")
        self.assertContains(fresh_page, "Legal")
        self.assertNotContains(fresh_page, "Customer Service")
        record.refresh_from_db()
        self.assertEqual(record.department_snapshot, original)

    def test_a_department_selection_stores_the_snapshot_domain_key(self):
        record, _key = self.start()
        saved = self.hx(record, "field", self.snapshot(
            record, field="department", department_code="customer_service", checked="1",
        ), "intake-departments")
        self.assertEqual(saved.status_code, 200)
        record.refresh_from_db()
        row = record.departments.get(builtin=True)
        self.assertEqual(row.code, "customer_service")
        self.assertEqual(row.name, "Customer Service")
        self.assertEqual(dict(BUILTIN_DEPARTMENTS)[row.code], "Customer Service")
        packet = self.owner.get(f"/console/client-intakes/{record.id}/export/").json()
        self.assertIn(
            {"code": "customer_service", "name": "Customer Service", "builtin": True},
            packet["sections"]["analytics"]["departments"],
        )
        renamed = (
            ("sales_marketing", "Sales & Marketing"),
            ("customer_service", "Client Care"),
            ("finance", "Finance"),
            ("operations", "Operations"),
            ("human_resources", "Human Resources"),
        )
        with patch("apps.access.services.BUILTIN_DEPARTMENTS", renamed):
            page = self.client.get(f"/client-intake/r/{record.token}/?step=departments")
            self.assertContains(page, "Customer Service")
            self.assertNotContains(page, "Client Care")
            [box] = html.fromstring(page.content).xpath(
                '//input[@name="department" and @value="customer_service"]',
            )
            self.assertIsNotNone(box.get("checked"))
            again = self.owner.get(f"/console/client-intakes/{record.id}/export/").json()
        self.assertIn(
            {"code": "customer_service", "name": "Customer Service", "builtin": True},
            again["sections"]["analytics"]["departments"],
        )

    def test_the_snapshot_migration_seeds_existing_records_from_the_registry(self):
        from importlib import import_module

        from django.apps import apps as django_apps

        migration = import_module("apps.intake.migrations.0006_clientrecord_department_snapshot")
        bare = ClientRecord.objects.create(source=ClientRecord.OWNER, token="c" * 43)
        bare.departments.create(code="customer_service", name="Customer Service", builtin=True, position=0)

        class editor:
            class connection:
                alias = settings.AGORA_DB_ALIAS

        migration.seed_department_snapshots(django_apps, editor)
        bare.refresh_from_db()
        self.assertEqual(
            bare.department_snapshot,
            [{"code": code, "name": name} for code, name in BUILTIN_DEPARTMENTS],
        )
        self.assertTrue(bare.departments.filter(code="customer_service", builtin=True).exists())

    def test_autosave_refreshes_the_progress_bar_without_navigation(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        empty = (
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming is-current",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
        )
        filled = (
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-filled is-current",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
            "intake-progress-segment is-upcoming",
        )

        def bar_state(content):
            [bar] = _progress_bars(content)
            classes = tuple(
                node.get("class") for node in bar.xpath('.//*[contains(@class, "intake-progress-segment")]')
            )
            [meter] = bar.xpath('.//progress[@aria-label="Wizard progress"]')
            return bar, classes, meter.get("value"), meter.get("max")

        untouched = self.client.get(path + "?step=departments")
        bar, classes, value, maximum = bar_state(untouched.content)
        self.assertIsNone(bar.get("hx-swap-oob"))
        self.assertEqual(
            [link.get("id") for link in bar.xpath(".//a")],
            [f"intake-segment-{key}" for key in WIZARD_STEPS],
        )
        self.assertEqual({link.get("hx-preserve") for link in bar.xpath(".//a")}, {"true"})
        self.assertEqual(classes, empty)
        self.assertEqual((value, maximum), ("0", "6"))
        self.assertContains(untouched, "STEP 2 OF 6")
        [box] = html.fromstring(untouched.content).xpath(
            '//fieldset[@id="intake-departments"]//input[@name="department" and @value="customer_service"]',
        )
        self.assertIsNone(box.get("checked"))
        self.assertIn("Customer Service", box.getparent().text_content())
        self.assertNotContains(untouched, "Client Service")
        code = box.get("value")

        def toggle(checked):
            record.refresh_from_db()
            payload = {
                "revision": record.revision,
                "wizard_step": "departments",
                "field": "department",
                "department_code": code,
                "checked": "1" if checked else "0",
            }
            if checked:
                payload["department"] = [code]
            return self.hx(record, "field", payload, "intake-status")

        checked = toggle(True)
        self.assertEqual(checked.status_code, 200)
        self.assertNotIn("HX-Redirect", checked.headers)
        bar, classes, value, maximum = bar_state(checked.content)
        self.assertEqual(bar.get("hx-swap-oob"), "outerHTML:.intake-progress")
        self.assertEqual(
            [link.get("id") for link in bar.xpath(".//a")],
            [f"intake-segment-{key}" for key in WIZARD_STEPS],
        )
        self.assertEqual({link.get("hx-preserve") for link in bar.xpath(".//a")}, {"true"})
        self.assertEqual(classes, filled)
        self.assertEqual((value, maximum), ("1", "6"))
        self.assertIn("STEP 2 OF 6", checked.content.decode())
        record.refresh_from_db()
        self.assertTrue(record.departments.filter(code=code).exists())

        loaded = self.client.get(path + "?step=departments")
        bar, classes, value, maximum = bar_state(loaded.content)
        self.assertIsNone(bar.get("hx-swap-oob"))
        self.assertEqual(classes, filled)
        self.assertEqual((value, maximum), ("1", "6"))

        cleared = toggle(False)
        self.assertEqual(cleared.status_code, 200)
        self.assertNotIn("HX-Redirect", cleared.headers)
        bar, classes, value, maximum = bar_state(cleared.content)
        self.assertEqual(bar.get("hx-swap-oob"), "outerHTML:.intake-progress")
        self.assertEqual(classes, empty)
        self.assertEqual((value, maximum), ("0", "6"))
        self.assertIn("STEP 2 OF 6", cleared.content.decode())
        record.refresh_from_db()
        self.assertFalse(record.departments.filter(code=code).exists())

        record.refresh_from_db()
        added = self.hx(record, "add", {
            "revision": record.revision,
            "wizard_step": "departments",
            "kind": "department",
            "department_name": "Warehouse",
        }, "intake-departments")
        self.assertEqual(added.status_code, 200)
        self.assertNotIn("HX-Redirect", added.headers)
        bar, classes, value, maximum = bar_state(added.content)
        self.assertEqual(bar.get("hx-swap-oob"), "outerHTML:.intake-progress")
        self.assertEqual(classes, filled)
        self.assertEqual((value, maximum), ("1", "6"))

        listing = self.owner.get("/console/client-intakes/")
        detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        for page in (listing, detail):
            bars = _progress_bars(page.content)
            self.assertTrue(bars)
            for bar in bars:
                self.assertIsNone(bar.get("hx-swap-oob"))
                self.assertFalse(bar.xpath(".//a"))
            self.assertNotContains(page, 'id="intake-progress"')

    def test_contact_autosave_fills_its_segment_from_the_saved_row(self):
        record, _key = self.start()
        fields = (
            ("organization_name", "Northwind"),
            ("contact_name", "Ada"),
            ("contact_email", "ada@example.com"),
            ("contact_phone", "229-555-0148"),
        )
        response = None
        for name, value in fields:
            record.refresh_from_db()
            response = self.hx(record, "field", {
                "revision": record.revision, "wizard_step": "contact", "field": name, name: value,
            }, "intake-status")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("HX-Redirect", response.headers)
        [bar] = _progress_bars(response.content)
        self.assertEqual(bar.get("hx-swap-oob"), "outerHTML:.intake-progress")
        classes = [
            node.get("class") for node in bar.xpath('.//*[contains(@class, "intake-progress-segment")]')
        ]
        self.assertEqual(classes[0], "intake-progress-segment is-filled is-current")
        [meter] = bar.xpath('.//progress[@aria-label="Wizard progress"]')
        self.assertEqual(meter.get("value"), "1")

    def test_a_blank_question_does_not_fill_the_questions_segment(self):
        record, _key = self.start()
        picked = self.hx(record, "field", self.snapshot(
            record, field="registry", registry_key="github", checked="1", wizard_step="integrations",
        ), "intake-integrations")
        self.assertEqual(picked.status_code, 200)
        record.refresh_from_db()
        integration = record.integrations.get(registry_key="github")

        def questions_segment(content):
            [bar] = _progress_bars(content)
            self.assertEqual(bar.get("hx-swap-oob"), "outerHTML:.intake-progress")
            nodes = bar.xpath('.//*[contains(@class, "intake-progress-segment")]')
            [meter] = bar.xpath('.//progress[@aria-label="Wizard progress"]')
            return nodes[3].get("class"), meter.get("value")

        added = self.hx(record, "add", self.snapshot(
            record, kind="question", integration=str(integration.id), wizard_step="questions",
        ), "intake-questions")
        self.assertEqual(added.status_code, 200)
        self.assertNotIn("HX-Redirect", added.headers)
        question = Question.objects.get(integration=integration)
        self.assertEqual(question.prompt, "")
        self.assertEqual(question.desired_response, "")
        self.assertEqual(questions_segment(added.content), ("intake-progress-segment is-upcoming is-current", "1"))

        record.refresh_from_db()
        desired = self.hx(record, "field", self.snapshot(record, **{
            "field": "desired_response", "question": str(question.id), "wizard_step": "questions",
            f"q_{question.id}_desired": "A short list of names.",
        }), "intake-status")
        self.assertEqual(desired.status_code, 200)
        self.assertEqual(questions_segment(desired.content), ("intake-progress-segment is-upcoming is-current", "1"))

        record.refresh_from_db()
        prompt = self.hx(record, "field", self.snapshot(record, **{
            "field": "prompt", "question": str(question.id), "wizard_step": "questions",
            f"q_{question.id}_prompt": "Who bought books?",
        }), "intake-status")
        self.assertEqual(prompt.status_code, 200)
        self.assertEqual(questions_segment(prompt.content), ("intake-progress-segment is-filled is-current", "2"))

        record.refresh_from_db()
        cleared = self.hx(record, "field", self.snapshot(record, **{
            "field": "prompt", "question": str(question.id), "wizard_step": "questions",
            f"q_{question.id}_prompt": "   ",
        }), "intake-status")
        self.assertEqual(cleared.status_code, 200)
        question.refresh_from_db()
        self.assertEqual(question.prompt, "")
        self.assertEqual(question.desired_response, "A short list of names.")
        self.assertEqual(questions_segment(cleared.content), ("intake-progress-segment is-upcoming is-current", "1"))

    def test_consultation_step_shows_join_link_when_booking_has_url(self):
        record, _ = self.start()
        path = f"/client-intake/r/{record.token}/?step=consultation"
        join_url = "https://calendly.com/events/example/microsoft_teams"
        record.consultation_start_at = datetime(2026, 12, 26, 23, 56, tzinfo=timezone.utc)

        for stored_url in (join_url, ""):
            with self.subTest(has_join_url=bool(stored_url)):
                record.consultation_join_url = stored_url
                record.save(update_fields=["consultation_start_at", "consultation_join_url"])

                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                form = html.fromstring(response.content).get_element_by_id("intake-form")
                self.assertEqual(
                    form.xpath('.//a[normalize-space()="Join meeting"]/@href'),
                    [join_url] if stored_url else [],
                )
                self.assertEqual(
                    form.xpath('.//time/@datetime'),
                    ["2026-12-26T23:56:00Z"] if stored_url else [],
                )
                if stored_url:
                    self.assertNotContains(response, "BOOK CONSULTATION")
                    self.assertNotContains(response, "Ready to talk through your intake?")
                    self.assertContains(response, 'datetime="2026-12-26T23:56:00Z"', count=1)

                    first = self.client.get(path.removesuffix("?step=consultation"))
                    self.assertContains(first, 'datetime="2026-12-26T23:56:00Z"', count=1)
                    [bar] = _progress_bars(first.content)
                    block = bar.getnext()
                    self.assertEqual(block.xpath('.//a[normalize-space()="Join meeting"]/@href'), [join_url])
                    self.assertEqual(block.xpath(".//time/@datetime"), ["2026-12-26T23:56:00Z"])
                    self.assertEqual(block.getnext().get("class"), "intake-instructions panel")
                    self.assertTrue(block.xpath('following-sibling::form//fieldset[@id="intake-contact"]'))

    def test_wizard_navigation_and_consultation_use_saved_answers(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        offer = "https://calendly.com/charlie-junglestem/30min"
        locked = self.client.get(path + "?step=consultation")
        self.assertContains(locked, "STEP 6 OF 6")
        self.assertContains(locked, "Select at least one department")
        self.assertNotContains(locked, offer)

        contact = {
            "organization_name": "Northwind", "contact_name": "Ada",
            "contact_email": "ada@example.com", "contact_phone": "229-555-0148",
        }
        response = self.hx(record, "save", {
            **contact, "wizard_step": "contact", "navigate": "departments", "revision": record.revision,
        }, "intake-status")
        self.assertEqual(response.headers["HX-Redirect"], path + "?step=departments")
        record.refresh_from_db()
        self.hx(record, "save", {
            "revision": record.revision, "wizard_step": "departments", "department": ["finance"],
        }, "intake-status")
        record.refresh_from_db()
        self.hx(record, "save", {
            "revision": record.revision, "wizard_step": "integrations", "registry": ["github"],
        }, "intake-status")
        record.refresh_from_db()
        self.assertEqual(record.contact_name, "Ada")
        self.assertTrue(record.departments.filter(code="finance").exists())
        ready = self.client.get(path + "?step=consultation")
        self.assertContains(ready, offer)
        self.assertContains(ready, "BOOK CONSULTATION")
        self.assertContains(ready, "Ready to talk through your intake?")
        self.assertNotContains(ready, "Join meeting")
        [bar] = _progress_bars(ready.content)
        self.assertEqual(bar.xpath(".//time"), [])
        self.assertNotContains(self.client.get(path), "Join meeting")
        [booking_link] = html.fromstring(ready.content).xpath('//a[contains(@class, "intake-consultation")]/@href')
        self.assertEqual(parse_qs(urlsplit(booking_link).query), {
            "email": [record.contact_email], "name": [record.contact_name],
        })
        self.assertNotContains(ready, "Select at least one department")
        self.assertNotContains(ready, 'class="callout callout--info"')
        ready_list = self.owner.get("/console/client-intakes/")
        _cell, label, value, maximum = _step_meter(ready_list.content, _STATUS_CELL)
        self.assertEqual((label, value, maximum), ("STEP 4 OF 6", "3", "6"))
        ready_detail = self.owner.get(f"/console/client-intakes/{record.id}/")
        _row, label, value, maximum = _step_meter(ready_detail.content, _STATUS_ROW)
        self.assertEqual((label, value, maximum), ("STEP 4 OF 6", "3", "6"))

        self.hx(record, "save", {"revision": record.revision, "wizard_step": "integrations"}, "intake-status")
        cleared_gate = self.client.get(path + "?step=consultation")
        self.assertNotContains(cleared_gate, offer)
        self.assertContains(cleared_gate, 'class="callout callout--info"')
        self.assertContains(cleared_gate, 'href="?step=integrations"')
        self.assertNotContains(cleared_gate, "<li>")
        cleared = self.owner.get("/console/client-intakes/")
        _cell, label, value, maximum = _step_meter(cleared.content, _STATUS_CELL)
        self.assertEqual((label, value, maximum), ("STEP 3 OF 6", "2", "6"))
        self.assertTrue(record.departments.filter(code="finance").exists())

    def test_company_website_autosaves_and_rejects_invalid_urls(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        website = "https://northwind.example.com/about"
        response = self.hx(record, "field", {
            "field": "company_website_url", "company_website_url": website, "revision": record.revision,
        }, "intake-status")
        self.assertEqual(response.status_code, 200)
        record.refresh_from_db()
        response = self.hx(record, "field", {
            "field": "company_website_url", "company_website_url": "not a URL", "revision": record.revision,
        }, "intake-status")
        self.assertContains(response, "Enter a valid company website URL.", status_code=400)
        self.assertContains(Client().get(path), f'value="{website}"')
        self.assertContains(self.owner.get(f"/console/client-intakes/{record.pk}/"), website)

    def test_stored_logo_slots_do_not_render_an_empty_file_control(self):
        """A stored logo hides the native empty-file status. An empty slot keeps one control.

        The browser paints "No file chosen" on a visible file input that has no selection.
        Populated slots use .logo-file-input, which the shared CSS does not paint. The contact
        step has one file input per mode and no third input outside those slots.
        """
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        content = Path(finders.find("core/img/junglestem-logo-light.png")).read_bytes()

        def file_inputs(page):
            root = html.fromstring(page)
            return root.xpath('//input[@type="file"]')

        def slot_inputs(page, mode):
            root = html.fromstring(page)
            return root.xpath(f'//*[@id="logo-slot-{mode}"]//input[@type="file"]')

        def assert_one_control_per_slot(page, stored):
            nodes = file_inputs(page)
            self.assertEqual(len(nodes), 2)
            outside = html.fromstring(page).xpath(
                '//input[@type="file" and not(ancestor::*[starts-with(@id,"logo-slot-")])]'
            )
            self.assertEqual(outside, [])
            for mode in ("light", "dark"):
                [node] = slot_inputs(page, mode)
                if mode in stored:
                    self.assertEqual(node.get("class"), "logo-file-input")
                    self.assertIn(f"Replace {mode}-mode logo", node.get("aria-label"))
                else:
                    self.assertIsNone(node.get("class"))
                    self.assertEqual(node.getparent().tag, "span")
                    self.assertIsNone(node.getparent().get("class"))

        empty = self.client.get(path).content
        assert_one_control_per_slot(empty, set())
        self.assertNotIn(b"logo-file-input", empty)
        self.assertNotIn(b"logo-file-control", empty)

        light = self.hx(record, "logos/light/upload", {
            "file": SimpleUploadedFile("northwind.png", content),
        }, "logo-slot-light")
        self.assertContains(light, 'class="logo-file-input"')
        self.assertContains(light, 'aria-label="Replace light-mode logo"')
        self.assertContains(light, 'class="logo-file-control"')
        self.assertContains(light, "Delete light-mode logo")
        [light_input] = file_inputs(light.content)
        self.assertEqual(light_input.get("class"), "logo-file-input")

        one = self.client.get(path).content
        assert_one_control_per_slot(one, {"light"})
        self.assertEqual(one.count(b'class="logo-file-control"'), 1)
        self.assertEqual(one.count(b'class="logo-file-input"'), 1)

        self.hx(record, "logos/dark/upload", {
            "file": SimpleUploadedFile("northwind.png", content),
        }, "logo-slot-dark")
        both = self.client.get(path).content
        assert_one_control_per_slot(both, {"light", "dark"})
        self.assertEqual(both.count(b'class="logo-file-input"'), 2)
        self.assertEqual(both.count(b'class="logo-file-control"'), 2)

    def test_company_logos_resume_and_download_as_intake_attachments(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        detail = f"/console/client-intakes/{record.pk}/"
        for mode, asset in (("light", "junglestem-logo-light.png"), ("dark", "junglestem-logo.png")):
            content = Path(finders.find(f"core/img/{asset}")).read_bytes()
            response = self.hx(record, f"logos/{mode}/upload", {
                "file": SimpleUploadedFile("northwind.png", content),
            }, f"logo-slot-{mode}")
            self.assertContains(response, f'Delete {mode}-mode logo')
            attachment = record.workflow_documents.get(logo_mode=mode)
            preview = f"{path}logos/{attachment.pk}/"
            self.assertContains(Client().get(path), preview)
            self.assertEqual(Client().get(preview).content, content)
            self.assertContains(self.owner.get(detail), f"{mode.title()}-mode logo.png")
            download = self.owner.get(f"{detail}documents/{attachment.pk}/")
            self.assertEqual(b"".join(download.streaming_content), content)

        refused = self.hx(record, "logos/light/upload", {
            "file": SimpleUploadedFile("fake.png", b"not a PNG"),
        }, "logo-slot-light")
        self.assertContains(refused, "Upload failed", status_code=400)
        self.assertEqual(record.workflow_documents.count(), 2)
        self.assertNotContains(self.client.get(path + "?step=workflows"), "-mode logo.png")
        self.assertEqual(self.client.post(path + "logos/light/remove/").status_code, 303)
        self.assertEqual(list(record.workflow_documents.values_list("logo_mode", flat=True)), ["dark"])

    def test_workflow_document_is_available_to_the_owner(self):
        record, _key = self.start()
        path = f"/client-intake/r/{record.token}/"
        content = b"Review the operations checklist before opening."
        response = self.client.post(path + "documents/", {
            "wizard_step": "workflows",
            "document": SimpleUploadedFile("runbook.txt", content),
        }, follow=True)
        self.assertContains(response, "runbook.txt")
        document = record.workflow_documents.get()
        detail = f"/console/client-intakes/{record.id}/"
        self.assertContains(self.owner.get(detail), "runbook.txt")
        url = detail + f"documents/{document.pk}/"
        self.assertEqual(self.client.get(url).status_code, 302)
        download = self.owner.get(url)
        self.assertEqual(b"".join(download.streaming_content), content)
        self.assertIn("attachment", download.headers["Content-Disposition"])

        other, _key = self.start()
        other_path = f"/client-intake/r/{other.token}/"
        delete = f"documents/{document.pk}/delete/"
        self.client.post(other_path + delete, {"wizard_step": "workflows"})
        self.assertTrue(record.workflow_documents.filter(pk=document.pk).exists())
        response = self.client.post(path + delete, {"wizard_step": "workflows"}, follow=True)
        self.assertNotContains(response, "runbook.txt")
        self.assertFalse(record.workflow_documents.filter(pk=document.pk).exists())
        self.assertEqual(self.owner.get(url).status_code, 404)

    def test_admin_document_delete_returns_to_detail_and_requires_owner(self):
        record, _key = self.start()
        document = record.workflow_documents.create(name="runbook.txt", size_bytes=4, content=b"test")
        detail = f"/console/client-intakes/{record.id}/"
        delete_url = f"/client-intake/r/{record.token}/documents/{document.pk}/delete/"
        owner = Client(enforce_csrf_checks=True)
        owner.force_login(self.world.olive)
        response = owner.get(detail)
        self.assertContains(response, f'action="{delete_url}"')
        self.assertContains(response, 'class="abos-delete"')
        self.assertNotContains(response, 'abos-delete-small')
        self.assertContains(response, 'aria-label="Delete runbook.txt"')
        self.assertContains(response, 'title="Delete runbook.txt"')
        self.assertEqual(self.client.post(delete_url, {"return_to_admin": "1"}).status_code, 404)
        self.assertTrue(record.workflow_documents.filter(pk=document.pk).exists())
        [csrf_field] = html.fromstring(response.content).xpath(
            f'//form[@action="{delete_url}"]/input[@name="csrfmiddlewaretoken"]'
        )
        result = owner.post(delete_url, {
            "return_to_admin": "1",
            "csrfmiddlewaretoken": csrf_field.get("value"),
        })
        self.assertRedirects(result, detail, status_code=303)
        self.assertFalse(record.workflow_documents.filter(pk=document.pk).exists())

    @override_settings(INTAKE_CREATE_MAX=2, INTAKE_CREATE_WINDOW=3600)
    def test_create_is_rate_limited(self):
        for _ in range(2):
            _record, _key = self.start()
        blocked = self.client.post("/client-intake/start/", {"start_key": secrets.token_urlsafe(16)})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked["Retry-After"], "3600")
        self.assertContains(blocked, "Too many requests. Wait and try again.", status_code=429)
        self.assertEqual(ClientRecord.objects.count(), 2)

    def test_browser_mutations_require_csrf(self):
        record, _key = self.start()
        strict = Client(enforce_csrf_checks=True)
        response = strict.post(f"/client-intake/r/{record.token}/save/", self.snapshot(record))
        self.assertEqual(response.status_code, 403)

    def test_a_new_catalog_entry_is_a_checkbox_on_the_form(self):
        schema = Schema(entities=(Entity("book", "A book.", (Field("title", "string", "Its title."),)),))
        register(Integration(
            key="northwind", display_name="Northwind Books", domain="sales_marketing",
            description="A catalog check.", schema=schema, read=lambda entity, scope: None, self_serve=True,
        ))
        try:
            record, _key = self.start()
            page = self.client.get(f"/client-intake/r/{record.token}/?step=integrations")
            self.assertContains(page, "Northwind Books")
            self.assertContains(page, 'value="northwind"')
        finally:
            unregister("northwind")

    def test_contact_url_renders_only_for_an_http_link(self):
        # #494 removed the Digital Twins sentence, the only Talk to us link.
        # The form must not print that copy or a configured URL. contact_url()
        # still allowlists http(s) for when that path returns.
        record, _key = self.start()
        plain = self.client.get(f"/client-intake/r/{record.token}/")
        self.assertNotContains(plain, "Talk to us")
        self.assertNotContains(plain, "Digital Twins")
        self.assertNotContains(plain, 'href="javascript:')
        with override_settings(INTAKE_CONTACT_URL="javascript:alert(1)"):
            self.assertEqual(contact_url(), "")
            blocked = self.client.get(f"/client-intake/r/{record.token}/")
        self.assertNotContains(blocked, "javascript:")
        self.assertNotContains(blocked, "Talk to us")
        with override_settings(INTAKE_CONTACT_URL="https://example.com/talk"):
            self.assertEqual(contact_url(), "https://example.com/talk")
            linked = self.client.get(f"/client-intake/r/{record.token}/")
        self.assertNotContains(linked, "https://example.com/talk")
        self.assertNotContains(linked, "Talk to us")
        self.assertNotContains(linked, 'rel="noreferrer"')


def _segment_progress(current, filled):
    steps = []
    completed = 0
    for key in WIZARD_STEPS:
        done = key in filled
        if done:
            completed += 1
        steps.append({
            "key": key,
            "label": WIZARD_STEP_LABELS[key],
            "state": "filled" if done else "upcoming",
            "current": key == current,
        })
    number = WIZARD_STEPS.index(current) + 1 if current in WIZARD_STEPS else 1
    return {"number": number, "completed": completed, "total": len(WIZARD_STEPS), "steps": steps}


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the shared delete control")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class IntakeDeleteBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Archived-intake delete uses the shared neutral trashcan and still removes the record."""

    def test_archived_intake_delete_matches_the_neutral_trashcan(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        record = ClientRecord.objects.create(
            organization_name="Partial Co",
            source=ClientRecord.OWNER,
            token=secrets.token_urlsafe(32),
            archived_at=datetime.now(timezone.utc),
        )
        open_record = ClientRecord.objects.create(
            organization_name="Open Co",
            source=ClientRecord.OWNER,
            token=secrets.token_urlsafe(32),
        )
        open_record.workflow_documents.create(name="runbook.txt", size_bytes=4, content=b"test")
        open_record.workflow_documents.create(
            name="Light-mode logo.png", size_bytes=8, content=b"\x89PNG\r\n", logo_mode="light",
        )
        prompts = []

        def accept(dialog):
            prompts.append(dialog.message)
            dialog.accept()

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page.on("dialog", accept)

                def box_size(locator):
                    box = locator.bounding_box()
                    return round(box["width"]), round(box["height"])

                page.goto(self.live_server_url + f"/client-intake/r/{open_record.token}/")
                logo = page.get_by_role("button", name="Delete light-mode logo", exact=True)
                expect(logo).to_have_class("abos-delete abos-delete-small")
                expect(logo).to_have_attribute("title", "Delete light-mode logo")
                self.assertEqual(box_size(logo), (44, 44))
                self.assertEqual(box_size(logo.locator("svg")), (12, 12))

                page.goto(self.live_server_url + f"/client-intake/r/{open_record.token}/?step=workflows")
                wizard = page.get_by_role("button", name="Delete runbook.txt", exact=True)
                expect(wizard).to_have_class("abos-delete abos-delete-small")
                expect(wizard).to_have_attribute("title", "Delete runbook.txt")
                self.assertEqual(box_size(wizard), (44, 44))
                self.assertEqual(box_size(wizard.locator("svg")), (12, 12))

                page.goto(self.live_server_url + f"/console/client-intakes/{open_record.id}/")
                admin = page.get_by_role("button", name="Delete runbook.txt", exact=True)
                expect(admin).to_have_class("abos-delete")
                expect(admin).not_to_have_class("abos-delete-small")
                expect(admin).to_have_attribute("title", "Delete runbook.txt")
                self.assertEqual(box_size(admin), (28, 28))
                self.assertEqual(box_size(admin.locator("svg")), (16, 16))

                page.goto(self.live_server_url + "/console/client-intakes/?tab=archived")
                remove = page.get_by_role("button", name="Delete Partial Co", exact=True)
                expect(remove).to_have_class("abos-delete")
                expect(remove).to_have_attribute(
                    "title", "Delete Partial Co",
                )
                expect(remove).to_have_attribute(
                    "data-delete-consequence", "Permanently delete the intake for Partial Co and all its data?",
                )
                expect(remove).to_have_attribute("data-delete-name", "intake for Partial Co")
                expect(remove).to_have_attribute("data-delete-kind", "intake")

                def paint(token, prop):
                    return remove.evaluate("""(button, spec) => {
                        const sample = document.createElement("span");
                        sample.style[spec.prop] = `var(${spec.token})`;
                        button.after(sample);
                        const value = getComputedStyle(sample)[spec.prop];
                        sample.remove();
                        return value;
                    }""", {"token": token, "prop": prop})

                muted = paint("--muted", "color")
                danger = paint("--danger", "color")
                bubble = paint("--bubble", "backgroundColor")
                expect(remove).to_have_css("color", muted)
                expect(remove).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                expect(remove).to_have_css("border-top-width", "0px")
                box = remove.bounding_box()
                self.assertEqual(round(box["width"]), 44)
                self.assertEqual(round(box["height"]), 44)
                glyph = remove.locator("svg").bounding_box()
                self.assertEqual(round(glyph["width"]), 16)
                self.assertEqual(round(glyph["height"]), 16)
                evidence = os.environ.get("AGORA_EVIDENCE_DIR")
                if evidence:
                    from pathlib import Path
                    Path(evidence).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(evidence) / "intake-delete-rest.png"))
                remove.hover()
                expect(remove).to_have_css("color", muted)
                expect(remove).not_to_have_css("color", danger)
                expect(remove).to_have_css("background-color", bubble)
                if evidence:
                    page.screenshot(path=str(Path(evidence) / "intake-delete-hover.png"))
                page.mouse.move(0, 0)
                expect(remove).to_have_css("color", muted)
                expect(remove).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                remove.evaluate("el => el.focus({focusVisible: true})")
                expect(remove).to_have_css("color", muted)
                expect(remove).not_to_have_css("color", danger)
                expect(remove).to_have_css("background-color", bubble)
                expect(remove).to_have_css("outline-style", "solid")
                expect(remove).to_have_css("outline-width", "2px")
                if evidence:
                    page.screenshot(path=str(Path(evidence) / "intake-delete-focus.png"))
                remove.click()
                confirm = page.get_by_role("dialog", name="Delete intake for Partial Co?")
                expect(confirm).to_contain_text("Permanently delete the intake for Partial Co and all its data?")
                cancel = confirm.get_by_role("button", name="Cancel", exact=True)
                delete = confirm.get_by_role("button", name="Delete intake", exact=True)
                expect(page.locator("#abos-delete-dialog:modal")).to_be_visible()
                expect(cancel).to_be_focused()
                page.keyboard.press("Tab")
                expect(delete).to_be_focused()
                remove.evaluate("button => button.focus()")
                expect(delete).to_be_focused()
                page.mouse.click(5, 5)
                expect(confirm).to_be_visible()
                cancel.click()
                expect(confirm).to_be_hidden()
                expect(remove).to_be_visible()
                remove.click()
                delete.click()
                expect(page.get_by_role("button", name="Delete Partial Co")).to_have_count(0)
                expect(page.get_by_text("Partial Co")).to_have_count(0)
                if evidence:
                    page.screenshot(path=str(Path(evidence) / "intake-delete-after.png"))
            finally:
                browser.close()

        self.assertEqual(prompts, [])
        self.assertFalse(ClientRecord.objects.filter(pk=record.pk).exists())


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome exercise the wizard Undo box")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class IntakeUndoBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_remove_question_undo_and_dismissal_after_htmx_swap(self):
        from playwright.sync_api import expect, sync_playwright

        record = ClientRecord.objects.create(source=ClientRecord.OWNER, token=secrets.token_urlsafe(32))
        integration = record.integrations.create(write_in_name="Example", label_snapshot="Example")
        question = integration.questions.create(prompt="Which orders are open?")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.goto(f"{self.live_server_url}/client-intake/r/{record.token}/?step=questions")
            remove = page.get_by_role("button", name="Remove question", exact=True)
            toast = page.locator("#intake-undo .abos-undo-toast")

            remove.click()
            expect(remove).to_have_count(0)
            toast.get_by_role("button", name="Undo", exact=True).click()
            expect(page.get_by_role("textbox", name="Question", exact=True)).to_have_value(question.prompt)
            expect(toast).to_have_count(0)

            remove.click()
            expect(toast).to_be_visible()
            page.locator("#intake-questions > legend").click()
            expect(toast).to_have_count(0, timeout=750)
            expect(remove).to_have_count(0)
            browser.close()

        self.assertFalse(integration.questions.exists())


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome exercise the queued segment click")
class IntakeProgressQueueBrowserTests(SimpleTestCase):
    """A segment click queued behind autosave must survive the progress swap."""

    def test_segment_click_queued_behind_autosave_survives_the_progress_swap(self):
        from playwright.sync_api import expect, sync_playwright

        token = "fixture"
        field_url = f"/client-intake/r/{token}/field/"
        save_url = f"/client-intake/r/{token}/save/"
        page_url = f"https://agora.test/client-intake/r/{token}/?step=departments"
        progress = {
            "token": token,
            "consultation_start_at": None,
            "segment_links": True,
            "wizard_progress": _segment_progress("departments", ()),
        }
        bar = render_to_string("intake/_progress.html", progress)
        filled = render_to_string("intake/_status.html", {
            **progress,
            "revision": "2",
            "error": "",
            "wizard_progress": _segment_progress("departments", {"departments"}),
        })
        cleared = render_to_string("intake/_status.html", {
            **progress,
            "revision": "3",
            "error": "",
            "wizard_progress": _segment_progress("departments", ()),
        })
        self.assertIn('hx-swap-oob="outerHTML:.intake-progress"', filled)
        self.assertIn('id="intake-segment-departments"', filled)
        self.assertIn('hx-preserve="true"', filled)
        scripts = (
            Path("apps/core/static/core/vendor/htmx.min.js").read_text()
            + "\n"
            + Path("apps/intake/static/intake/form.js").read_text()
        )
        # The checkbox matches the departments field post. The bar is the rendered partial.
        body = f"""<!doctype html>
<html><body>
<div id="intake-status" role="status"></div>
{bar}
<form id="intake-form" method="post" action="{save_url}" hx-sync="#intake-form:queue">
  <input type="hidden" name="revision" id="intake-revision" value="1">
  <input type="hidden" name="mutation_id" id="mutation-id" value="">
  <input type="hidden" name="wizard_step" value="departments">
  <label>Customer Service <input type="checkbox" name="department" value="customer_service" hx-post="{field_url}" hx-trigger="change" hx-target="#intake-status" hx-swap="innerHTML" hx-include="#intake-form" hx-vals='js:{{field: "department", department_code: "customer_service", checked: this.checked ? "1" : "0"}}'></label>
</form>
<script>{scripts}</script>
</body></html>"""
        pending = []
        saves = []

        def hold_field(route):
            if route.request.method != "POST":
                route.fallback()
                return
            pending.append(route)

        def record_save(route):
            saves.append(route.request.post_data or "")
            route.fulfill(status=204, body="")

        def serve_page(route):
            route.fulfill(status=200, body=body, content_type="text/html")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.route("**/*", serve_page)
                page.route("**/field/", hold_field)
                page.route("**/save/", record_save)
                page.goto(page_url)
                departments = page.locator("#intake-segment-departments")
                integrations = page.locator("#intake-segment-integrations")
                departments.evaluate("el => { el.dataset.kept = '1' }")
                integrations.evaluate("el => { el.dataset.kept = '1' }")
                page.locator("input[name=department]").click()
                waited = 0
                while len(pending) < 1 and waited < 3000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(pending), 1)
                integrations.dispatch_event("click")
                page.wait_for_timeout(250)
                self.assertEqual(saves, [])
                pending[0].fulfill(status=200, body=filled, content_type="text/html")
                waited = 0
                while len(saves) < 1 and waited < 3000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(saves), 1, saves)
                self.assertIn("navigate=integrations", saves[0])
                expect(departments).to_have_attribute("data-kept", "1")
                expect(integrations).to_have_attribute("data-kept", "1")
                expect(departments).to_have_attribute("class", "intake-progress-segment is-filled is-current")
                expect(page.locator("[aria-label='Wizard progress']")).to_have_attribute("value", "1")
                self.assertEqual(page.url, page_url)

                page.locator("input[name=department]").click()
                waited = 0
                while len(pending) < 2 and waited < 3000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(pending), 2)
                self.assertEqual(len(saves), 1)
                pending[1].fulfill(status=200, body=cleared, content_type="text/html")
                expect(departments).to_have_attribute("class", "intake-progress-segment is-upcoming is-current")
                expect(departments).to_have_attribute("data-kept", "1")
                expect(integrations).to_have_attribute("data-kept", "1")
                expect(page.locator("[aria-label='Wizard progress']")).to_have_attribute("value", "0")
                self.assertEqual(len(saves), 1)
                self.assertEqual(page.url, page_url)
            finally:
                browser.close()


class IntakeRuntimeAliasTests(RealCommitTestCase):
    """jungleSTEM's web service sets AGORA_APP_DATABASE_URL.

    That leaves `default` a dummy engine and routes intake writes to `agora_app`.
    A bare transaction.atomic() opens `default` and raises ImproperlyConfigured.
    The one-connection suite never takes that path: there AGORA_DB_ALIAS is `default`.
    """

    def test_intake_writes_commit_on_the_runtime_alias(self):
        case = type(self)
        case.databases = set(case.databases) | {"agora_app"}
        real_settings = connections.databases["default"]
        real_wrapper = connections["default"]
        connections.databases["agora_app"] = {**real_settings}
        try:
            world = World()
            owner = Client()
            owner.force_login(world.olive)
            public = Client()
            with override_settings(AGORA_DB_ALIAS="agora_app", INTAKE_JULIA_SECRET="julia-test-secret"):
                connections.databases["default"] = {**real_settings, "ENGINE": "django.db.backends.dummy"}
                if hasattr(connections._connections, "default"):
                    delattr(connections._connections, "default")
                try:
                    self.assertEqual(ClientRecord.objects.all().db, "agora_app")
                    with self.assertRaises(ImproperlyConfigured):
                        with transaction.atomic():
                            RateHit.objects.create(scope="probe", key_hash="x" * 64)
                    started = public.post("/client-intake/start/", {"start_key": secrets.token_urlsafe(16)})
                    self.assertEqual(started.status_code, 303, started.content[:500])
                    self.assertEqual(urlsplit(started["Location"]).path, "/client-intake/")
                    self.assertEqual(urlsplit(started["Location"]).query, "")
                    record = ClientRecord.objects.get(source=ClientRecord.SELF_SERVE)
                    self.assertNotIn(record.token, started["Location"])
                    issued = public.get("/client-intake/")
                    self.assertContains(issued, ">CONTINUE<")
                    self.assertEqual(issued.request.get("QUERY_STRING", ""), "")
                    self.assertEqual(public.get("/client-intake/").status_code, 200)
                    self.assertEqual(ClientRecord.objects.filter(source=ClientRecord.SELF_SERVE).count(), 1)
                    saved = public.post(
                        f"/client-intake/r/{record.token}/field/",
                        {"field": "organization_name", "organization_name": "Northwind", "revision": record.revision},
                        HTTP_HX_REQUEST="true", HTTP_HX_TARGET="intake-status",
                    )
                    self.assertNotContains(saved, "Saved.")
                    record.refresh_from_db()
                    self.assertEqual(record.organization_name, "Northwind")
                    picked = public.post(
                        f"/client-intake/r/{record.token}/field/",
                        {
                            "field": "registry", "registry_key": "github", "checked": "1",
                            "revision": str(record.revision), "intake_snapshot": "1",
                            "organization_name": record.organization_name,
                            "contact_name": "", "contact_email": "", "contact_phone": "",
                        },
                        HTTP_HX_REQUEST="true", HTTP_HX_TARGET="intake-integrations",
                    )
                    self.assertEqual(picked.status_code, 200, picked.content[:500])
                    record.refresh_from_db()
                    integration = record.integrations.get(registry_key="github")
                    added = public.post(
                        f"/client-intake/r/{record.token}/add/",
                        {
                            "kind": "question", "integration": str(integration.id),
                            "revision": str(record.revision), "mutation_id": "add-once",
                            "intake_snapshot": "1", "organization_name": record.organization_name,
                            "contact_name": "", "contact_email": "", "contact_phone": "", "registry": ["github"],
                        },
                        HTTP_HX_REQUEST="true", HTTP_HX_TARGET="intake-integrations",
                    )
                    self.assertNotContains(added, "Question added.")
                    self.assertEqual(integration.questions.count(), 1)
                    opened = owner.post("/console/client-intakes/start/")
                    self.assertEqual(opened.status_code, 303, opened.content[:500])
                    self.assertEqual(ClientRecord.objects.filter(source=ClientRecord.OWNER).count(), 1)
                    body = {"call_id": "call-alias", "email": "ada@example.com", "name": "Ada", "organization": "Northwind"}
                    julia = public.post(
                        "/client-intake/julia/", json.dumps(body), content_type="application/json",
                        HTTP_AUTHORIZATION="Bearer julia-test-secret",
                    )
                    self.assertEqual(julia.status_code, 200, julia.content)
                    self.assertEqual(julia.json(), {"results": [{"result": "The intake form email was sent to ada@example.com."}]})
                    mailed = OutboxMessage.objects.get(kind="intake")
                    julia_record = ClientRecord.objects.get(vapi_call_id="call-alias")
                    self.assertIn(julia_record.token, mailed.body)
                    self.assertNotIn(julia_record.token, julia.content.decode())
                finally:
                    connections.databases["default"] = real_settings
                    if hasattr(connections._connections, "default"):
                        delattr(connections._connections, "default")
                    connections["default"] = real_wrapper
        finally:
            if hasattr(connections._connections, "agora_app"):
                connections["agora_app"].close()
                delattr(connections._connections, "agora_app")
            connections.databases.pop("agora_app", None)
            del case.databases
