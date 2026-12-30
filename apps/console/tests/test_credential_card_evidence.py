"""One-shot Chromium captures for #736/#737 PR evidence. Not part of CI."""
import json
import os
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from shutil import which
from unittest import skipUnless
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.urls import reverse

from apps.commondata.collector.vault import KEY_ENV
from config.testkit import RealCommitTestCase, World

EVIDENCE = Path(__file__).resolve().parents[3]
CAPTURE = os.environ.get("CAPTURE_CREDENTIAL_EVIDENCE") == "1"


@skipUnless(CAPTURE and which("google-chrome"), "Set CAPTURE_CREDENTIAL_EVIDENCE=1 with Chrome")
class CredentialCardEvidenceTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_capture_acceptance_screenshots(self):
        from playwright.sync_api import sync_playwright

        world = World()
        key = Fernet.generate_key()
        patcher = patch.dict(os.environ, {KEY_ENV: key.decode()})
        patcher.start()
        self.addCleanup(patcher.stop)

        call_command(
            "seed_collector_config",
            org_node_id=world.acme_root.pk,
            stdout=StringIO(),
            verbosity=0,
            integration_settings=json.dumps({
                "QBO_ENVIRONMENT": "production",
                "QBO_REALM_ID": "9130352771655956",
            }),
        )
        now = datetime.now(timezone.utc)
        pair = {
            "system": "production-9130352771655956",
            "access_token": "fixture-access",
            "refresh_token": "fixture-refresh",
            "access_expires_at": (now + timedelta(hours=1)).isoformat(),
            "refresh_expires_at": (now + timedelta(days=1)).isoformat(),
        }
        ciphertext = Fernet(key).encrypt(json.dumps(pair).encode())
        demo_cipher = Fernet(key).encrypt(json.dumps(pair | {
            "system": "sandbox-9341458600290816",
        }).encode())

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'finance',
                    credential_env = ARRAY['QBO_ACCESS_TOKEN']
                WHERE integration_key = 'quickbooks'
            """, (world.acme.pk,))
            cursor.execute("""
                INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                VALUES ('quickbooks', %s)
            """, (ciphertext,))
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'finance'
                WHERE integration_key = 'quickbooks_demo'
            """, (world.acme.pk,))
            cursor.execute("""
                INSERT INTO collector_credential (integration_key, name, ciphertext)
                VALUES
                  ('quickbooks_demo', 'QBO_CLIENT_ID', %s),
                  ('quickbooks_demo', 'QBO_CLIENT_SECRET', %s)
            """, (Fernet(key).encrypt(b"demo-client"), Fernet(key).encrypt(b"demo-secret")))
            cursor.execute("""
                INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                VALUES ('quickbooks_demo', %s)
            """, (demo_cipher,))
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = 'github'
            """, (world.acme.pk,))

        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        detail_stack = "#partner-integration-detail > div.stack"

        def browse(paths):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=which("google-chrome"),
                    args=["--no-sandbox", "--disable-gpu"],
                )
                try:
                    context = browser.new_context(viewport={"width": 1280, "height": 1800})
                    context.add_cookies([{
                        "name": session.key, "value": session.value, "url": self.live_server_url,
                    }])
                    page = context.new_page()
                    for path, name, selector, check in paths:
                        page.goto(self.live_server_url + path)
                        check(page)
                        target = page.locator(selector).first
                        target.scroll_into_view_if_needed()
                        target.screenshot(path=str(EVIDENCE / name))
                finally:
                    browser.close()

        browse([
            (
                reverse("console:partner_integration_detail", args=["quickbooks"]),
                "qbo-production-loaded.png",
                detail_stack,
                lambda page: (
                    self.assertEqual(page.locator("#partner-integration-detail [data-credential]").count(), 2),
                    self.assertEqual(page.get_by_text("Apply credential").count(), 0),
                ),
            ),
            (
                reverse("console:partner_integration_detail", args=["quickbooks_demo"]),
                "qbo-demo-loaded.png",
                detail_stack,
                lambda page: self.assertEqual(page.locator("#credential-access_token").count(), 1),
            ),
        ])

        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_secret.oauth_token WHERE integration_key = 'quickbooks'")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = false, department_code = NULL, department_tenant_id = NULL,
                    credential_env = ARRAY['QBO_CLIENT_ID', 'QBO_CLIENT_SECRET', 'COLLECTOR_VAULT_KEY']
                WHERE integration_key = 'quickbooks'
            """)

        browse([
            (
                reverse("console:partner_integration_detail", args=["quickbooks"]),
                "qbo-unseeded-enable.png",
                detail_stack,
                lambda page: (
                    self.assertGreaterEqual(page.get_by_role("button", name="Enable").count(), 1),
                    self.assertEqual(page.get_by_text("Apply credential").count(), 0),
                ),
            ),
            (
                reverse("console:partner_integration_detail", args=["github"]),
                "vault-setup-no-apply.png",
                "#credential-GITHUB_TOKEN",
                lambda page: self.assertEqual(page.get_by_text("Apply credential").count(), 0),
            ),
            (
                reverse("style_guide"),
                "style-guide-credentials.png",
                "#credential-cards",
                lambda page: (
                    self.assertEqual(page.get_by_text("Apply credential").count(), 0),
                    self.assertGreaterEqual(page.get_by_role("button", name="Enable").count(), 1),
                ),
            ),
        ])
