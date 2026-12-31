import json
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from gunicorn.config import Config

from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.access import services as access
from apps.commondata.collector.stage import Record
from apps.moab.boards.models import Pin, PinnedViewShare
from apps.moab.read_models import staged
from config.sharelog import ShareLogger
from config.testkit import World, member

from .test_ask_158 import HOST, _stage


@override_settings(ALLOWED_HOSTS=[HOST])
class SharedPinTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        cls.pin = Pin.objects.create(
            owner_sub=str(cls.owner.pk), kind=Pin.INTEGRATION, title="Repository status",
            spec={"keys": "github", "queries": [
                {"id": "repos", "entity": "repository", "select": ["name"]},
                {"id": "unused", "entity": "repository", "select": ["description"]},
            ], "lang": 'root = Stack([d])\nd = DataTable("Repositories", "repos", ["name"])', "summary": ""},
        )

    def setUp(self):
        self.owner_client = Client(HTTP_HOST=HOST)
        self.owner_client.force_login(self.owner)
        self.anonymous = Client(HTTP_HOST=HOST)
        self.manage_url = reverse("shell:pin_share", args=[self.pin.pk])

    def _enable(self):
        response = self.owner_client.post(self.manage_url, {"action": "enable", "acknowledgement": "yes"}, secure=True)
        self.assertContains(response, 'name="action" value="revoke"')
        self.assertContains(response, 'readonly value="https://')
        self.assertContains(response, 'aria-label="Copy public link"')
        return urlsplit(response.context["url"]).path

    def _stage(self, name):
        _stage("github", [Record("repository", "one", {
            "name": name, "description": "unused description", "full_name": "junglestem/one",
            "default_branch": "main", "private": True, "owner": {"login": "junglestem"},
            "updated_at": timezone.now().isoformat(),
        }, scope={"account": "junglestem"}), Record("repository", "other", {
            "name": "Other account", "full_name": "other/other", "default_branch": "main",
            "private": True, "owner": {"login": "other"},
            "updated_at": timezone.now().isoformat(),
        }, scope={"account": "other"})])

    def test_opt_in_refresh_and_revoke(self):
        unknown = reverse("shell:shared_pin", args=["x" * 43])
        self.assertEqual(self.anonymous.get(unknown).status_code, 404)
        self.assertContains(self.owner_client.get(self.manage_url), 'type="checkbox"')
        missing = self.owner_client.post(self.manage_url, {"action": "enable"})
        self.assertContains(missing, "Acknowledge", status_code=400)
        self.assertFalse(PinnedViewShare.objects.exists())

        path = self._enable()
        self.assertRegex(path, r"^/s/[A-Za-z0-9_-]{43}/$")
        self.assertEqual(self._enable(), path)
        self._stage("Current repository")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.payload->>'name'
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'github' AND e.dataset = 'repository'
                  AND f.source_record = 'other'
            """)
            self.assertEqual(cursor.fetchone(), ("Other account",))
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            page = self.anonymous.get(path)
            self.assertContains(page, "Current repository")
            signed_in = self.owner_client.get(reverse("shell:pin", args=[self.pin.pk])).json()
            self.assertEqual(page.context["canvas"]["lang"], signed_in["lang"])
            self.assertEqual(page.context["canvas"]["datasets"]["repos"]["rows"], signed_in["datasets"]["repos"]["rows"])
            self.assertContains(page, "board-stage-present")
            self.assertContains(page, 'hx-trigger="every 30s, abos:refocus"')
            self.assertContains(page, f'hx-get="{path}data/"')
            self.assertNotContains(page, f'hx-get="{path}"')
            self.assertNotContains(page, "Other account")
            self.assertNotContains(page, "unused description")
            self.assertNotContains(page, "<nav")
            self.assertNotContains(page, 'id="ask"')
            self.assertNotContains(page, "feedback_token")
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(self.anonymous.post(path).status_code, 405)

            self._stage("Updated repository")
            fragment = self.anonymous.get(f"{path}data/")
            self.assertContains(fragment, "Updated repository")
            self.assertNotContains(fragment, "<html")
            self.assertNotContains(fragment, "Current repository")

        self.owner_client.post(self.manage_url, {"action": "revoke"})
        self.assertEqual(self.anonymous.get(path).status_code, 404)
        self.assertEqual(self.anonymous.get(f"{path}data/").status_code, 404)
        entries = access.AuditEntry.objects.filter(action__startswith="pinned_view_share.", tenant=self.world.acme)
        self.assertEqual(list(entries.values_list("action", flat=True)), ["pinned_view_share.revoke", "pinned_view_share.enable"])
        for entry in entries:
            self.assertEqual(entry.actor, self.owner)
            self.assertIsNotNone(entry.at)
            self.assertEqual(entry.detail["pin_id"], self.pin.pk)
        self.assertIs(entries.last().detail["acknowledged"], True)
        self.assertNotEqual(self._enable(), path)
        self.assertEqual(self.anonymous.get(path).status_code, 404)

    def test_only_the_owner_can_manage_a_pin(self):
        other = member(self.owner, self.world.acme, "other@acme.example", (self.world.acme_root, "agora.tenant_admin"))
        client = Client(HTTP_HOST=HOST)
        client.force_login(other)
        self.assertEqual(client.get(self.manage_url).status_code, 404)
        self.assertEqual(client.post(self.manage_url, {"action": "enable", "acknowledgement": "yes"}).status_code, 404)
        self.assertEqual(self.anonymous.get(self.manage_url).status_code, 302)

    def test_public_read_requires_the_sharing_owners_current_access(self):
        admin = member(self.owner, self.world.acme, "admin@acme.example", (self.world.acme_root, "agora.tenant_admin"))
        self.pin.owner_sub = str(admin.pk)
        self.pin.save(update_fields=["owner_sub"])
        self.owner_client.force_login(admin)
        path = self._enable()
        access.set_user_active(self.owner, admin, False)
        with patch("apps.moab.share_views.render_pin") as render_pin:
            self.assertEqual(self.anonymous.get(path).status_code, 404)
            render_pin.assert_not_called()

    def test_unpin_revokes_the_public_link(self):
        path = self._enable()
        remove = reverse("shell:pin_remove", args=[self.pin.pk])
        response = self.owner_client.post(remove)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("undo", response.json())
        self.assertNotIn(self.pin.pk, [pin["id"] for pin in response.json()["pins"]])
        self.assertFalse(type(self.pin).objects.filter(pk=self.pin.pk).exists())
        self.assertEqual(self.anonymous.get(path).status_code, 404)
        self.assertTrue(access.AuditEntry.objects.filter(action="pinned_view_share.revoke", actor=self.owner).exists())

    def _access_lines(self, *paths):
        """The line Gunicorn's default access log would write for each path, through the deployed logger."""
        access_path = Path(tempfile.mkstemp(prefix="share-access-")[1])
        error_path = Path(tempfile.mkstemp(prefix="share-error-")[1])
        cfg = Config()
        cfg.set("accesslog", str(access_path))
        cfg.set("errorlog", str(error_path))
        logger = ShareLogger(cfg)
        try:
            for path, status in paths:
                logger.access(type("Resp", (), {"status": status, "sent": 40, "headers": []})(), [], {
                    "REMOTE_ADDR": "10.0.0.8", "REQUEST_METHOD": "GET", "RAW_URI": path,
                    "SERVER_PROTOCOL": "HTTP/1.1", "PATH_INFO": path, "QUERY_STRING": "",
                    "HTTP_REFERER": "-", "HTTP_USER_AGENT": "pinned-share",
                }, timedelta(milliseconds=2))
            for handler in logger.access_log.handlers:
                handler.flush()
            return access_path.read_text()
        finally:
            for log in (logger.access_log, logger.error_log):
                for handler in list(log.handlers):
                    handler.close()
                    log.removeHandler(handler)
            access_path.unlink(missing_ok=True)
            error_path.unlink(missing_ok=True)

    def test_count_only_share_keeps_the_count_and_omits_records(self):
        self.pin.spec = {"keys": "github", "queries": [
            {"id": "repos", "entity": "repository", "select": ["name", "description"]},
        ], "lang": 'root = Stack([s])\ns = StatTile("Repositories", "repos", "count")', "summary": ""}
        self.pin.save(update_fields=["spec"])
        path = self._enable()
        token = path.strip("/").split("/")[-1]
        names = [f"zz-private-row-9f3c-{suffix}" for suffix in ("a", "b", "c")]
        notes = [f"zz-private-note-9f3c-{suffix}" for suffix in ("a", "b", "c")]
        self._stage_repos(list(zip(names, notes, strict=True)) + [("zz-other-secret-9f3c", "zz-other-note-9f3c",)])
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            page = self.anonymous.get(path)
            fragment = self.anonymous.get(f"{path}data/")
        for response in (page, fragment):
            self.assertEqual(response.status_code, 200)
            for secret in (*names, *notes, "zz-other-secret-9f3c", "zz-other-note-9f3c"):
                self.assertNotContains(response, secret)
            data = response.context["canvas"]["datasets"]["repos"]
            self.assertEqual(data["rows"], [])
            self.assertEqual(data["figures"]["count|"], [{"currency": "", "value": "3", "rows": 3}])
        lines = self._access_lines((path, "200"), (path, "200"), (path, "404"), (f"/s/{'nope'}/", "404"))
        self.assertNotIn(token, lines)
        self.assertNotIn("nope", lines)
        self.assertIn("GET /s/[redacted]/ HTTP/1.1", lines)

    def _stage_repos(self, rows):
        records = []
        for index, (name, note) in enumerate(rows):
            account = "other" if name.startswith("zz-other-") else "junglestem"
            records.append(Record("repository", f"row-{index}", {
                "name": name, "description": note, "full_name": f"{account}/row-{index}",
                "default_branch": "main", "private": True, "owner": {"login": account},
                "updated_at": timezone.now().isoformat(),
            }, scope={"account": account}))
        _stage("github", records)

    def test_mixed_count_and_sum_share_omits_source_amounts(self):
        balances = (Decimal("9.91"), Decimal("8.88"))
        self.pin.spec = {"keys": "quickbooks", "queries": [
            {"id": "invoices", "entity": "invoice", "select": ["customer", "balance"]},
        ], "lang": "\n".join([
            "root = Stack([count, total])",
            'count = BarChart("How many", "invoices", "customer", "count")',
            'total = BarChart("Outstanding", "invoices", "customer", "sum", "balance")',
        ]), "summary": ""}
        self.pin.save(update_fields=["spec"])
        path = self._enable()
        self._stage_invoices(balances)
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            signed = self.owner_client.get(reverse("shell:pin", args=[self.pin.pk]))
            page = self.anonymous.get(path)
            fragment = self.anonymous.get(f"{path}data/")
        self.assertEqual(signed.status_code, 200, signed.content)
        signed_rows = signed.json()["datasets"]["invoices"]["rows"]
        self.assertEqual(sorted(Decimal(str(row["balance"])) for row in signed_rows), sorted(balances))
        for response in (page, fragment):
            self.assertEqual(response.status_code, 200)
            body = response.content.decode()
            for amount in balances:
                self.assertNotIn(str(amount), body)
            for secret in ("zz-invoice-9f3c-a", "zz-invoice-9f3c-b", "100.01", "200.02"):
                self.assertNotIn(secret, body)
            self.assertIn("18.79", body)
            datasets = response.context["canvas"]["datasets"]
            lang = response.context["canvas"]["lang"]
            count_rows = [row for data in datasets.values() for row in data["rows"] if "balance" not in row]
            sum_rows = [row for data in datasets.values() for row in data["rows"] if "balance" in row]
            self.assertEqual(count_rows, [{"customer": "Acme"}, {"customer": "Acme"}])
            self.assertEqual(len(sum_rows), 1)
            self.assertEqual(sum_rows[0]["customer"], "Acme")
            self.assertEqual(Decimal(str(sum_rows[0]["balance"])), sum(balances, Decimal("0")))
            self.assertNotIn('"invoices"', lang)
            for key in datasets:
                self.assertIn(f'"{key}"', lang)
            self.assertEqual(json.loads(response.content.decode().split('id="shared-board-data" type="application/json">', 1)[1].split("</script>", 1)[0]), response.context["canvas"])

    def test_sum_and_max_of_one_field_publish_each_aggregate(self):
        balances = (Decimal("9.91"), Decimal("8.88"), Decimal("4.32"))
        self.pin.spec = {"keys": "quickbooks", "queries": [
            {"id": "invoices", "entity": "invoice", "select": ["customer", "balance"]},
        ], "lang": "\n".join([
            "root = Dashboard([section])",
            'section = Section("Outstanding", [row])',
            "row = Row([card])",
            'card = Card("Balance by customer", [bars], "full")',
            'bars = Bars("invoices", "customer", [total, peak])',
            'total = Series("Total", "sum", "balance")',
            'peak = Series("Peak", "max", "balance")',
        ]), "summary": ""}
        self.pin.save(update_fields=["spec"])
        path = self._enable()
        self._stage_invoices(balances)
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            signed = self.owner_client.get(reverse("shell:pin", args=[self.pin.pk]))
            page = self.anonymous.get(path)
            fragment = self.anonymous.get(f"{path}data/")
        self.assertEqual(signed.status_code, 200, signed.content)
        signed_rows = signed.json()["datasets"]["invoices"]["rows"]
        self.assertEqual(sorted(Decimal(str(row["balance"])) for row in signed_rows), sorted(balances))
        for response in (page, fragment):
            self.assertEqual(response.status_code, 200)
            body = response.content.decode()
            self.assertIn("23.11", body)
            self.assertIn("9.91", body)
            for hidden in (Decimal("8.88"), Decimal("4.32"), "zz-invoice-9f3c-a", "zz-invoice-9f3c-b", "zz-invoice-9f3c-c"):
                self.assertNotIn(str(hidden), body)
            rows = [row for data in response.context["canvas"]["datasets"].values() for row in data["rows"]]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["customer"], "Acme")
            self.assertEqual(Decimal(str(rows[0]["balance"])), Decimal("23.11"))
            self.assertEqual(Decimal(str(rows[0]["balance__max"])), Decimal("9.91"))
            self.assertIn('"balance__max"', response.context["canvas"]["lang"])

    def test_two_sums_of_one_field_fold_once_on_the_page_and_the_fragment(self):
        balances = (Decimal("9.91"), Decimal("8.88"), Decimal("4.32"))
        self.pin.spec = {"keys": "quickbooks", "queries": [
            {"id": "invoices", "entity": "invoice", "select": ["customer", "balance"]},
        ], "lang": "\n".join([
            "root = Dashboard([section])",
            'section = Section("Outstanding", [row])',
            "row = Row([card])",
            'card = Card("Balance by customer", [bars], "full")',
            'bars = Bars("invoices", "customer", [total, again])',
            'total = Series("Total", "sum", "balance")',
            'again = Series("Again", "sum", "balance")',
        ]), "summary": ""}
        self.pin.save(update_fields=["spec"])
        path = self._enable()
        self._stage_invoices(balances)
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            signed = self.owner_client.get(reverse("shell:pin", args=[self.pin.pk]))
            page = self.anonymous.get(path)
            fragment = self.anonymous.get(f"{path}data/")
        self.assertEqual(signed.status_code, 200, signed.content)
        signed_rows = signed.json()["datasets"]["invoices"]["rows"]
        self.assertEqual(sorted(Decimal(str(row["balance"])) for row in signed_rows), sorted(balances))
        for response in (page, fragment):
            self.assertEqual(response.status_code, 200)
            body = response.content.decode()
            self.assertIn("23.11", body)
            self.assertNotIn("46.22", body)
            for hidden in (*balances, "zz-invoice-9f3c-a", "zz-invoice-9f3c-b", "zz-invoice-9f3c-c"):
                self.assertNotIn(str(hidden), body)
            rows = [row for data in response.context["canvas"]["datasets"].values() for row in data["rows"]]
            self.assertEqual(rows, [{"customer": "Acme", "currency": "USD", "balance": "23.11"}])
            lang = response.context["canvas"]["lang"]
            self.assertIn('total = Series("Total", "sum", "balance")', lang)
            self.assertIn('again = Series("Again", "sum", "balance")', lang)
            self.assertNotIn("balance__sum", lang)

    def _stage_invoices(self, balances):
        realm = "realm-share-251"
        day = timezone.now().date().isoformat()
        records = []
        for index, balance in enumerate(balances):
            number = f"zz-invoice-9f3c-{chr(ord('a') + index)}"
            records.append(Record("invoice", number, {
                "Id": number, "DocNumber": number, "TxnDate": day, "DueDate": day,
                "CustomerRef": {"name": "Acme"}, "TotalAmt": 100.01 + index * 100.01,
                "Balance": float(balance), "CurrencyRef": {"value": "USD"}, "RealmId": realm,
            }, scope={"account": realm}))
        _stage("quickbooks", records, target_scope={"account": [realm]})

    def test_enable_rolls_back_if_audit_write_fails(self):
        with patch("apps.moab.boards.sharing.access.record_audit", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self._enable()
        self.assertFalse(PinnedViewShare.objects.exists())
