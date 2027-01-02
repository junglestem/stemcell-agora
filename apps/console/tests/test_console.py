"""The one HTMX management UI, at tenant scope only (there is no platform scope). Out-of-scope controls are ABSENT from the page (not disabled, not greyed), the tenant
boundary answers 404, and the shell chrome follows the suite standard (icon bar on signed-in surfaces only)."""
import re
from importlib.util import find_spec
from shutil import which
from unittest import mock, skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.access import services as access
from apps.accounts import services as accounts
from apps.locations import services as locations
from apps.outbox.models import OutboxMessage
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import member

PW = testkit.PASSWORD
HX = {"HTTP_HX_REQUEST": "true"}


def signed_in(email, client=None):
    client = client or Client()
    assert client.post("/login/", {"email": email, "password": PW}).status_code == 302
    return client


class ConsoleBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        self.sid = member(w.olive, w.acme, "sid@acme.example", (w.north, "agora.site_manager"))
        self.wes = member(w.olive, w.acme, "wes@acme.example")
        self.olive_c, self.sid_c = (signed_in(e) for e in ("olive@acme.example", "sid@acme.example"))

    def html(self, client, path, status=200):
        response = client.get(path)
        self.assertEqual(response.status_code, status, path)
        return response.content.decode()


class ChromeTests(ConsoleBase):
    def test_signed_in_sidebar_has_the_account_actions_and_search(self):
        body = self.html(self.olive_c, "/")
        for marker in ("shell-sidebar", "shell-account", "shell-search", ">Account<",
                       ">Security<", "Log out", 'title="Users"',
                       'title="Monitor &amp; Manage"', 'title="Health &amp; Events"',
                       'title="Configure"', 'title="Organizations"', 'title="Get Help"'):
            self.assertIn(marker, body)
        collapse = re.search(r'<button id="shell-collapse".*?</button>', body, re.S).group(0)
        self.assertIn(">Collapse<", collapse)
        self.assertIn('aria-label="Collapse"', collapse)
        self.assertIn('title="Collapse"', collapse)
        self.assertNotIn("navigation", collapse)
        from django.contrib.staticfiles import finders
        script = open(finders.find("core/shell.js")).read()
        self.assertNotIn("Collapse navigation", script)
        self.assertNotIn("Expand navigation", script)
        self.assertIn('collapsed ? "Expand" : "Collapse"', script)
        self.assertIn("core/dropdown.js", body)
        self.assertNotIn(">Teams<", body)
        sidebar = body[body.index('aria-label="Primary"'):body.index("</aside>")]
        for marker in ('title="Observe"', 'title="Orient"', 'title="System"',
                       "Grafana", 'title="Sources"', 'title="Composer"', 'title="Device types"',
                       'title="Broker configuration"', 'title="MQTT credentials"'):
            self.assertNotIn(marker, sidebar)
        profile = body[body.index('class="shell-profile"'):body.index("</details>")]
        self.assertIn("shell-avatar-tenant", body[body.index("shell-account"):body.index("shell-profile")])
        self.assertIn("shell-avatar-user", profile)
        self.assertIn(">OO<", profile)
        for label in ("Account", "Security", "Log out"):
            start = profile.index(f">{label}<")
            begin = max(profile.rfind("<a ", 0, start), profile.rfind("<button", 0, start))
            self.assertIn("<svg", profile[begin:start], label)
        for marker in ("app-switcher", "app-tile", 'class="topbar"', 'id="rightbar"'):
            self.assertNotIn(marker, body)

    def test_placeholder_leaves_render_in_the_shell_and_require_login(self):
        placeholders = {
            "programs": "Programs",
            "tasks": "Tasks",
            "reports": "Reports",
            "tags": "Tags",
            "workflows": "Workflows",
            "rules": "Rules",
        }
        for name, title in placeholders.items():
            with self.subTest(surface=title):
                path = reverse(f"console:{name}")
                guest = Client().get(path)
                self.assertRedirects(guest, f"/login/?next={path}", fetch_redirect_response=False)
                response = self.olive_c.get(path)
                self.assertTemplateUsed(response, "console/placeholder.html")
                self.assertContains(response, f"<h1>{title}</h1>")
                self.assertContains(response, "<p>Not built yet</p>", count=1)
                self.assertEqual(response.context["shell_current"]["url"], path)

    def test_placeholder_visibility_uses_the_surrounding_section_policy(self):
        viewer = signed_in(self.wes.email)
        home = viewer.get("/")
        listed = {item["url"] for item in home.context["shell_search"]}
        for name in ("workflows", "rules", "partner_integrations", "composer_models", "integration_health",
                     "departments", "tags"):
            with self.subTest(surface=name):
                path = reverse(f"console:{name}")
                self.assertNotIn(path, listed)
                self.assertEqual(viewer.get(path).status_code, 404)
        for name in ("programs", "tasks", "reports"):
            path = reverse(f"console:{name}")
            self.assertIn(path, listed)
            self.assertEqual(viewer.get(path).status_code, 200)

    def test_owner_of_another_tenant_only_has_their_local_access(self):
        _, foreign_owner, _ = self.w.second_tenant()
        access.invite_member(self.w.olive, self.w.acme, foreign_owner.email, foreign_owner.name)
        access.grant_role(self.w.olive, foreign_owner, self.w.north, "agora.site_manager")
        viewer = signed_in(foreign_owner.email)

        self.assertTrue(access.has_tenant_owner_tier(self.w.olive))
        self.assertFalse(access.has_tenant_owner_tier(foreign_owner))
        for role in ("agora.site_manager", "agora.tenant_admin"):
            with self.subTest(local_role=role):
                home = viewer.get("/")
                listed = {item["url"] for item in home.context["shell_search"]}
                for name in ("partner_integrations", "composer_models"):
                    path = reverse(f"console:{name}")
                    self.assertNotIn(path, listed)
                    self.assertEqual(viewer.get(path).status_code, 404)
                path = reverse("console:workflows")
                is_admin = role == "agora.tenant_admin"
                self.assertEqual(path in listed, is_admin)
                self.assertEqual(viewer.get(path).status_code, 200 if is_admin else 404)
            if role == "agora.site_manager":
                access.revoke_role(self.w.olive, foreign_owner, self.w.north, role)
                access.grant_role(self.w.olive, foreign_owner, self.w.acme_root, "agora.tenant_admin")

    def test_legacy_shell_links_keep_queries_and_pin_methods(self):
        bookmarks = {
            "/orient/boards/": "/monitor/analytics/",
            "/orient/boards/pinned/": "/monitor/analytics/",
            "/monitor/pinned-views/": "/monitor/analytics/",
            "/orient/boards/pins/42": "/monitor/pinned-views/pins/42",
            "/monitor/telemetry/metrics/": "/configure/telemetry/metrics/",
            "/observe/telemetry/metrics/": "/configure/telemetry/metrics/",
            "/observe/registry/gateways/view": "/monitor/telemetry/gateways/",
            "/observe/registry/devices/42/": "/monitor/telemetry/devices/42/",
            "/observe/health/business-events/": "/health/business-events/",
            "/observe/connections/mqtt/": "/configure/conduits/mqtt/",
            "/users-and-access/": "/organizations/users/",
            "/units/": "/configure/automations/units-and-measures/",
            "/system/audit/": "/monitor/logs/audit/",
        }
        for old, new in bookmarks.items():
            with self.subTest(bookmark=old):
                self.assertRedirects(self.olive_c.get(old + "?q=a&b=2"), new + "?q=a&b=2",
                                     status_code=301, fetch_redirect_response=False)
        old_pin = self.olive_c.post("/orient/boards/pins/42/rename", {"title": "A pin"})
        self.assertRedirects(old_pin, "/monitor/pinned-views/pins/42/rename",
                             status_code=308, fetch_redirect_response=False)

    def test_anonymous_pages_and_discovery(self):
        for path in ("/login/", "/password/reset/"):
            body = Client().get(path).content.decode()
            self.assertNotIn("shell-sidebar", body)
            self.assertIn("core/img/favicon-32.png", body)
        self.assertEqual(Client().get("/.well-known/stemcell-suite.json").status_code, 404)

    def test_help_is_a_signed_in_page(self):
        body = self.html(self.olive_c, "/help/user-guide/")
        self.assertIn("<h1>User Guide</h1>", body)
        self.assertIn("shell-sidebar", body)
        self.assertIn("Privacy Policy", body)
        self.assertNotIn("/help/wiki/", body)
        books = self.html(self.olive_c, "/help/runbooks/")
        self.assertIn("<h1>Runbooks</h1>", books)
        self.assertIn("No published process automations yet.", books)
        for path in ("/help/user-guide/", "/help/data-dictionary/", "/help/runbooks/"):
            self.assertEqual(Client().get(path).status_code, 302, path)

    def test_there_is_no_django_admin(self):
        for path in ("/admin/", "/admin/login/", "/django-admin/"):
            self.assertEqual(self.olive_c.get(path).status_code, 404, path)


class TenantLogoSidebarTests(ConsoleBase):
    """The uploaded tenant logo (#211) sits above Collapse. #209's `tenant_logo` is the only source."""

    def aside(self, body):
        return body[body.index('<aside class="shell-sidebar"'):body.index("</aside>") + len("</aside>")]

    def collapse(self, body):
        return re.search(r'<button id="shell-collapse".*?</button>', body, re.S).group(0)

    def test_no_uploaded_logo_leaves_the_sidebar_markup_unchanged(self):
        body = self.html(self.olive_c, "/")
        aside = self.aside(body)
        self.assertIsNone(self.olive_c.get("/").context["shell_logo"])
        self.assertNotIn("shell-tenant-logo", aside)
        self.assertNotIn("<img", aside)
        self.assertRegex(aside, r"</nav>\s*<div class=\"shell-sidebar-footer\">\s*<button id=\"shell-collapse\"")
        button = self.collapse(aside)
        self.assertIn(">Collapse<", button)
        self.assertIn('aria-label="Collapse"', button)
        self.assertIn('title="Collapse"', button)
        self.assertNotIn("shell-tenant-logo", self.html(Client(), "/login/"))

    def test_uploaded_logo_renders_below_collapse_on_every_shell_page(self):
        def reader(tenant):
            self.assertEqual(tenant.slug, "acme")
            return "/tenant-logos/acme.png"

        with mock.patch("apps.tenancy.services.tenant_logo", side_effect=reader):
            pages = [self.html(self.olive_c, path) for path in ("/", "/settings/", "/help/user-guide/")]
        for body in pages:
            aside = self.aside(body)
            self.assertRegex(
                aside,
                r'(?s)</nav>\s*<div class="shell-sidebar-footer">\s*'
                r'<button id="shell-collapse"[^>]*>.*?</button>\s*'
                r'<div class="shell-tenant-logo">\s*'
                r'<img src="/tenant-logos/acme.png" alt="Acme logo">',
            )
            button = self.collapse(aside)
            self.assertIn(">Collapse<", button)
            self.assertNotIn("shell-tenant-logo", button)
            self.assertNotIn("Globex", aside)
        self.assertEqual(self.collapse(pages[0]), self.collapse(self.html(self.olive_c, "/")))

    def test_the_logo_is_the_open_tenants_and_a_non_url_is_omitted(self):
        globex, _, _ = self.w.second_tenant()

        def reader(tenant):
            if tenant.pk == globex.pk:
                return "/tenant-logos/globex.png"
            if tenant.slug == "acme":
                return "/tenant-logos/acme.png"
            return "/tenant-logos/other.png"

        with mock.patch("apps.tenancy.services.tenant_logo", side_effect=reader):
            aside = self.aside(self.html(self.olive_c, "/"))
        self.assertIn('src="/tenant-logos/acme.png"', aside)
        self.assertNotIn("globex.png", aside)

        for value in ("", "   ", "javascript:alert(1)", "data:image/png;base64,aaaa", "//cdn.example/logo.png", 12):
            with self.subTest(value=value):
                with mock.patch("apps.tenancy.services.tenant_logo", return_value=value):
                    aside = self.aside(self.html(self.olive_c, "/organizations/companies/"))
                self.assertNotIn("shell-tenant-logo", aside)
                self.assertNotIn("<img", aside)
                self.assertRegex(aside, r"</nav>\s*<div class=\"shell-sidebar-footer\">\s*<button id=\"shell-collapse\"")

    def test_collapsed_sidebar_hides_the_logo_and_keeps_the_rail(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/shell.css")).read()
        self.assertIn(".app-frame[data-collapsed] { grid-template-columns: 76px minmax(0, 1fr); }", css)
        self.assertIn("[data-collapsed] .shell-tenant-logo { display: none; }", css)
        block = css[css.index(".shell-tenant-logo {"):css.index(".app-frame[data-collapsed]")]
        image = re.search(r"\.shell-tenant-logo img \{([^}]*)\}", block).group(1)
        self.assertIn("max-width: 100%", image)
        self.assertIn("max-height: 37.52px", image)
        self.assertIn("width: auto", image)
        self.assertIn("height: auto", image)
        self.assertIn("object-fit: contain", image)
        self.assertIn("minmax(0, 1fr)", block)
        self.assertIn("flex: none", block)
        for banned in ("filter", "mask", "background", "object-fit: fill", "object-fit: cover"):
            self.assertNotIn(banned, block)
        script = open(finders.find("core/shell.js")).read()
        self.assertNotIn("shell-tenant-logo", script)
        self.assertIn('collapsed ? "Expand" : "Collapse"', script)

    def _logo_src(self, body):
        aside = self.aside(body)
        found = re.search(r'<div class="shell-tenant-logo">\s*<img src="([^"]+)" alt="Acme logo">', aside)
        self.assertIsNotNone(found, aside)
        self.assertTrue(found.group(1).startswith("/tenant-logo/?v="), found.group(1))
        self.assertRegex(aside, r"</button>\s*<div class=\"shell-tenant-logo\"")
        return found.group(1)

    def test_the_shell_renders_the_logo_saved_by_the_company_upload(self):
        """The signed-in shell shows the PNG the company save stored. The accessor is not mocked."""
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.console.tests.test_logo_theme import png
        from apps.core.models import LogoTheme, TenantLogo

        record = f"/organizations/companies/{self.w.acme_root.pk}/"
        gray = self.olive_c.post(record + "logo/", {"file": SimpleUploadedFile("gray.png", png((140, 140, 140, 255)))})
        self.assertEqual(gray.status_code, 400)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertNotIn("shell-tenant-logo", self.aside(self.html(self.olive_c, "/")))
        refused = self.sid_c.post(record + "logo/", {"file": SimpleUploadedFile("green.png", png((46, 140, 30, 255)))})
        self.assertEqual(refused.status_code, 404)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())

        data = png((46, 140, 30, 255))
        uploaded = self.olive_c.post(record + "logo/", {"file": SimpleUploadedFile("green.png", data)})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertNotIn("shell-tenant-logo", self.aside(self.html(self.olive_c, "/")))

        saved = self.olive_c.post(
            record + "logo/save/",
            {"primary": uploaded.json()["primary_hex"], "file": SimpleUploadedFile("green.png", data)},
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["logo"], tenancy.tenant_logo(self.w.acme))
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), data)

        src = None
        for path in ("/", "/settings/"):
            src = self._logo_src(self.html(self.olive_c, path))
            self.assertEqual(src, saved.json()["logo"])
        image = self.olive_c.get(src)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertEqual(image.content, data)
        self.assertEqual(Client().get(src).status_code, 302)

        page = self.html(self.olive_c, record)
        self.assertIn("Delete light-mode logo", page)
        globex, _, _ = self.w.second_tenant()
        TenantLogo.objects.create(tenant=globex, content=png((10, 20, 200, 255)))
        self.assertEqual(self.olive_c.get(src).content, data)

        removed = self.olive_c.post(record + "logo/light/remove/")
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertTrue(TenantLogo.objects.filter(tenant=globex).exists())
        cleared = self.aside(self.html(self.olive_c, "/"))
        self.assertNotIn("shell-tenant-logo", cleared)
        self.assertNotIn("<img", cleared)
        self.assertEqual(self.olive_c.get(src.split("?", 1)[0]).status_code, 404)

    def test_the_owner_removes_a_logo_stored_without_a_saved_theme(self):
        """Remove stays on the company record when a logo is stored and the theme row is not.

        A preview upload does not publish the sidebar. Once a file is stored without a saved theme,
        the owner can remove the slot and the next shell page has no logo.
        """
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.console.tests.test_logo_theme import png
        from apps.core.models import LogoTheme, TenantLogo

        record = f"/organizations/companies/{self.w.acme_root.pk}/"
        data = png((46, 140, 30, 255))
        uploaded = self.olive_c.post(record + "logo/", {"file": SimpleUploadedFile("green.png", data)})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertNotIn("shell-tenant-logo", self.aside(self.html(self.olive_c, "/")))
        self.assertNotIn("Delete light-mode logo", self.html(self.olive_c, record))

        TenantLogo.objects.create(tenant=self.w.acme, content=data)
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        src = self._logo_src(self.html(self.olive_c, "/"))
        page = self.html(self.olive_c, record)
        self.assertIn("Delete light-mode logo", page)
        self.assertNotIn("Palette primary", page)
        removed = self.olive_c.post(record + "logo/light/remove/")
        self.assertEqual(removed.status_code, 200, removed.content)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        cleared = self.aside(self.html(self.olive_c, "/"))
        self.assertNotIn("shell-tenant-logo", cleared)
        self.assertNotIn("<img", cleared)
        self.assertEqual(self.olive_c.get(src.split("?", 1)[0]).status_code, 404)
        self.assertNotIn("Delete light-mode logo", self.html(self.olive_c, record))


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome measure the logo layout")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class TenantLogoLayoutTests(StaticLiveServerTestCase, testkit.RealCommitTestCase):
    """The logo stays inside the sidebar, clear of Collapse, and leaves the 76px rail when collapsed."""

    def test_the_logo_fits_below_collapse_and_hides_when_the_rail_collapses(self):
        from playwright.sync_api import expect, sync_playwright

        from django.conf import settings

        world = testkit.World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        logo = "/static/core/img/junglestem-logo-light.png"

        def reader(tenant):
            return logo if tenant.pk == world.acme.pk else None

        def measure(page):
            return page.evaluate("""() => {
                const side = document.querySelector(".shell-sidebar").getBoundingClientRect();
                const collapse = document.getElementById("shell-collapse").getBoundingClientRect();
                const image = document.querySelector(".shell-tenant-logo img");
                const box = image ? image.getBoundingClientRect() : null;
                const style = image ? getComputedStyle(image) : null;
                const root = document.documentElement;
                return {
                    sideWidth: side.width, sideLeft: side.left, sideRight: side.right, sideBottom: side.bottom,
                    collapseLeft: collapse.left, collapseRight: collapse.right,
                    collapseTop: collapse.top, collapseBottom: collapse.bottom,
                    image: box && {
                        left: box.left, right: box.right, top: box.top, bottom: box.bottom,
                        width: box.width, height: box.height,
                        naturalWidth: image.naturalWidth, naturalHeight: image.naturalHeight,
                        filter: style.filter, mask: style.maskImage, objectFit: style.objectFit,
                    },
                    scrollWidth: root.scrollWidth, clientWidth: root.clientWidth,
                    collapsed: document.querySelector(".app-frame").hasAttribute("data-collapsed"),
                };
            }""")

        with mock.patch("apps.tenancy.services.tenant_logo", side_effect=reader), sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            try:
                for path in ("/", "/settings/"):
                    page.goto(self.live_server_url + path)
                    page.evaluate("document.documentElement.dataset.theme = 'light'")
                    image = page.locator(".shell-tenant-logo img")
                    expect(image).to_be_visible()
                    expect(image).to_have_attribute("src", logo)
                    box = measure(page)
                    self.assertFalse(box["collapsed"], path)
                    self.assertAlmostEqual(box["sideWidth"], 260, delta=1, msg=path)
                    self.assertEqual(box["image"]["naturalWidth"], 1024, path)
                    self.assertEqual(box["image"]["naturalHeight"], 333, path)
                    self.assertLessEqual(box["image"]["height"], 56.5, path)
                    self.assertGreater(box["image"]["width"], 0, path)
                    rendered = box["image"]["width"] / box["image"]["height"]
                    natural = box["image"]["naturalWidth"] / box["image"]["naturalHeight"]
                    self.assertAlmostEqual(rendered, natural, delta=0.05, msg=path)
                    self.assertGreaterEqual(box["image"]["left"], box["sideLeft"], path)
                    self.assertLessEqual(box["image"]["right"], box["sideRight"], path)
                    self.assertLessEqual(box["collapseBottom"], box["image"]["top"], path)
                    self.assertAlmostEqual(box["collapseLeft"], box["sideLeft"], delta=1, msg=path)
                    self.assertAlmostEqual(box["collapseRight"], box["sideRight"], delta=1, msg=path)
                    self.assertLessEqual(box["collapseBottom"], box["sideBottom"] + 1, path)
                    self.assertEqual(box["image"]["filter"], "none", path)
                    self.assertEqual(box["image"]["objectFit"], "contain", path)
                    self.assertIn(box["image"]["mask"], ("none", ""), path)
                    self.assertLessEqual(box["scrollWidth"], box["clientWidth"] + 1, path)

                page.get_by_role("button", name="Collapse", exact=True).click()
                expect(page.locator(".shell-tenant-logo")).to_be_hidden()
                expect(page.locator(".app-frame")).to_have_attribute("data-collapsed", "")
                collapsed = measure(page)
                self.assertTrue(collapsed["collapsed"])
                self.assertEqual(collapsed["collapseTop"], box["collapseTop"])
                self.assertAlmostEqual(collapsed["sideWidth"], 76, delta=1)
                self.assertAlmostEqual(collapsed["collapseLeft"], collapsed["sideLeft"], delta=1)
                self.assertAlmostEqual(collapsed["collapseRight"], collapsed["sideRight"], delta=1)
                self.assertLessEqual(collapsed["scrollWidth"], collapsed["clientWidth"] + 1)
                page.goto(self.live_server_url + "/")
                expect(page.locator(".shell-tenant-logo")).to_be_hidden()
                home = measure(page)
                self.assertTrue(home["collapsed"])
                self.assertAlmostEqual(home["sideWidth"], 76, delta=1)
                self.assertLessEqual(home["scrollWidth"], home["clientWidth"] + 1)
                page.get_by_role("button", name="Expand", exact=True).click()
                expect(page.locator(".shell-tenant-logo img")).to_be_visible()
                opened = measure(page)
                self.assertFalse(opened["collapsed"])
                self.assertEqual(opened["collapseTop"], home["collapseTop"])
                self.assertAlmostEqual(opened["sideWidth"], 260, delta=1)
                self.assertLessEqual(opened["collapseBottom"], opened["image"]["top"])
            finally:
                browser.close()


class MySettingsShellTests(ConsoleBase):
    def assertInShell(self, body):
        self.assertLess(body.index('class="shell-sidebar"'), body.index('<main id="main"'))
        self.assertIn('title="Users"', body)
        self.assertIn("Change password", body)

    def test_both_routes_render_in_the_shell(self):
        for path in ("/settings/", "/settings/security/"):
            self.assertInShell(self.html(self.olive_c, path))
        security = self.html(self.olive_c, "/settings/security/")
        self.assertIn('aria-label="Breadcrumb">/ Account / Security</nav>', security)

    def test_a_failed_and_a_successful_change_stay_in_the_shell(self):
        self.assertInShell(self.olive_c.post("/settings/security/", {"current": "wrong", "password": "x", "confirm": "y"}).content.decode())
        done = self.olive_c.post("/settings/security/", {"current": PW, "password": "a-Better-Pass-2026!", "confirm": "a-Better-Pass-2026!"}).content.decode()
        self.assertIn("Password changed.", done)
        self.assertInShell(done)

    def test_a_member_without_access_to_people_keeps_the_sidebar(self):
        body = self.html(signed_in("wes@acme.example"), "/settings/")
        self.assertIn('class="shell-sidebar"', body)
        self.assertIn('title="Home"', body)
        self.assertNotIn('title="Users"', body)


class TenantScopeOnlyTests(ConsoleBase):
    def test_a_single_tenant_owner_lands_in_their_tenant_and_the_console_has_no_platform_scope(self):
        self.assertIn("Acme", self.html(self.olive_c, "/"))  # the overview is at the root: no redirect, no tenant in the path
        for path in ("/", "/organizations/users/"):
            self.assertNotIn(">Platform<", self.html(self.olive_c, path))
        for path in ("/platform/", "/platform/monitor/logs/audit/"):
            self.assertEqual(self.olive_c.get(path).status_code, 404, path)  # not routed at all
        create_a_tenant = {"name": "Initech", "slug": "initech", "owner_name": "Peter", "owner_email": "peter@initech.example"}
        self.assertEqual(self.olive_c.post("/platform/", create_a_tenant).status_code, 404)
        self.assertIsNone(accounts.get_by_email("peter@initech.example"))

    def test_no_page_offers_to_create_a_tenant_or_read_across_tenants(self):
        for path in ("/", "/", "/organizations/users/", "/organizations/sites/", "/organizations/companies/", "/monitor/logs/audit/"):
            body = self.html(self.olive_c, path) if path != "/" else self.olive_c.get(path, follow=True).content.decode()
            self.assertNotIn("Create a tenant", body, path)
            self.assertNotIn("all tenants", body.lower(), path)

    def test_owner_only_controls_are_absent_for_everyone_else(self):
        for client, expect in ((self.olive_c, True), (self.sid_c, False)):
            person = self.html(client, f"/organizations/users/{self.wes.pk}/")
            self.assertEqual(">Deactivate<" in person, expect)
            self.assertEqual('form="user-edit" name="action" value="rename">Save</button>' in person, expect)
            sites = self.html(client, "/organizations/sites/")
            self.assertEqual("New Site" in sites, expect)
            detail = self.html(client, reverse("console:site_detail", args=[self.w.loc_north.pk]))
            self.assertEqual(">Deactivate<" in detail, expect)

    def test_the_account_controls_are_absent_on_your_own_page_and_for_accounts_that_reach_beyond_the_tenant(self):
        w = self.w
        self.assertNotIn(">Deactivate<", self.html(self.olive_c, f"/organizations/users/{w.olive.pk}/"))
        globex, gina, _ = w.second_tenant()
        access.invite_member(gina, globex, self.wes.email, "Wes")  # wes now reaches beyond Acme
        person = self.html(self.olive_c, f"/organizations/users/{self.wes.pk}/")
        self.assertNotIn(">Deactivate<", person)
        self.assertNotIn("Rename", person)
        posted = self.olive_c.post(f"/organizations/users/{self.wes.pk}/account/", {"action": "deactivate"})
        self.assertEqual(posted.status_code, 400)
        self.assertIn("outside your tenant", posted.content.decode())
        self.wes.refresh_from_db()
        self.assertTrue(self.wes.is_active)

    def test_absent_means_absent_never_disabled_or_greyed(self):
        pages = {self.olive_c: ["/", "/organizations/users/", f"/organizations/users/{self.wes.pk}/", f"/organizations/users/{self.olive_id()}/", "/organizations/sites/", "/organizations/companies/", "/monitor/logs/audit/"],
                 self.sid_c: ["/", "/organizations/users/", f"/organizations/users/{self.wes.pk}/", "/organizations/sites/", "/organizations/companies/"],
                 }
        for client, paths in pages.items():
            for path in paths:
                body = self.html(client, path)
                self.assertNotRegex(body, r"\bdisabled\b", path)
                self.assertNotIn("aria-disabled", body)

    def olive_id(self):
        return self.w.olive.pk

    def test_navigation_only_lists_sections_the_viewer_can_open(self):
        sid_home = self.html(self.sid_c, "/")
        self.assertIn('title="Users"', sid_home)
        self.assertNotIn(">User events<", sid_home)  # no identity.view at the corporate node
        self.assertEqual(self.sid_c.get("/monitor/logs/audit/").status_code, 404)
        stranger = signed_in(self.wes.email)
        wes_home = stranger.get("/")
        self.assertEqual(wes_home.status_code, 200)  # a member with no admin authority has nothing to administer
        self.assertNotIn("/organizations/users/", wes_home.content.decode())
        self.assertEqual(stranger.get("/organizations/users/").status_code, 404)

    def test_the_stacks_tenant_comes_from_the_deployment_and_another_tenant_is_not_reachable(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        gina_c = signed_in(gina.email)
        self.assertEqual(gina_c.get("/organizations/users/").status_code, 404)  # the stack's tenant is Acme (the oldest); Gina holds nothing there
        self.assertNotIn("Globex", self.html(self.olive_c, "/"))
        gwen = member(gina, globex, "gwen@globex.example")
        self.assertEqual(self.olive_c.get(f"/organizations/users/{gwen.pk}/").status_code, 404)  # not a member of Acme

    def test_a_stack_with_no_tenant_has_no_console(self):
        from unittest import mock
        with mock.patch("apps.tenancy.services.deployment_tenant", return_value=None):
            self.assertEqual(self.olive_c.get("/organizations/users/").status_code, 404)
            response = self.olive_c.get("/")  # the plain "nothing to administer" page
            self.assertContains(response, '<a href="/settings/">Account</a>', html=True)


class RootUrlTests(ConsoleBase):
    def test_pages_live_at_the_root_and_nothing_routes_a_tenant_prefix(self):
        from django.urls import reverse
        self.assertEqual(reverse("console:home"), "/")
        self.assertEqual(reverse("console:people"), "/organizations/users/")
        self.assertEqual(reverse("console:person", args=[self.wes.pk]), f"/organizations/users/{self.wes.pk}/")
        self.assertEqual(reverse("console:tenant_audit"), "/monitor/logs/audit/")
        for name in ("home", "sites", "people", "tenant_audit"):
            self.assertFalse(reverse(f"console:{name}").startswith("/t/"), name)

    def test_rendered_pages_carry_no_tenant_prefixed_link(self):
        for path in ("/", "/organizations/users/", f"/organizations/users/{self.wes.pk}/", "/organizations/sites/", "/organizations/companies/", "/monitor/logs/audit/"):
            self.assertNotIn("/t/", self.html(self.olive_c, path), path)

    def test_old_tenant_urls_redirect_to_the_same_path_without_the_prefix(self):
        for old, new in (("/t/acme/", "/"), ("/t/acme/people/", "/organizations/users/"), (f"/t/acme/people/{self.wes.pk}/", f"/organizations/users/{self.wes.pk}/"),
                         ("/t/whatever-slug/audit/", "/monitor/logs/audit/"), ("/t/acme/people/?q=a&b=2", "/organizations/users/?q=a&b=2")):
            response = Client().get(old)
            self.assertEqual((response.status_code, response["Location"]), (301, new), old)
        followed = self.olive_c.get("/t/acme/people/", follow=True)
        self.assertEqual((followed.redirect_chain, followed.status_code), ([("/organizations/users/", 301)], 200))

    def test_a_stale_post_to_an_old_url_keeps_its_method(self):
        response = self.olive_c.post(f"/t/acme/people/{self.wes.pk}/account/", {"action": "deactivate"})
        self.assertEqual((response.status_code, response["Location"]), (308, f"/organizations/users/{self.wes.pk}/account/"))

    def test_the_old_url_redirect_is_never_an_open_redirect(self):
        for evil in ("/t/acme//evil.example/", "/t/acme///evil.example/x", "/t/acme/%2Fevil.example/", "/t/acme/\\evil.example/", "/t/acme/%5Cevil.example/"):
            location = Client().get(evil)["Location"]
            self.assertTrue(location.startswith("/") and not location.startswith("//") and not location.startswith("/\\"), (evil, location))


class PeopleAndGrantsTests(ConsoleBase):
    def grant(self, client, user, node, role, hx=True):
        return client.post(f"/organizations/users/{user.pk}/grants/add/", {"node": str(node.pk), "role": role}, **(HX if hx else {}))

    def test_a_tenant_owner_grants_through_htmx_and_the_panel_swaps_without_a_full_page(self):
        w = self.w
        response = self.grant(self.olive_c, self.wes, w.north, "agora.right_view")
        body = response.content.decode()
        self.assertNotIn("<html", body)
        self.assertIn("Right: read", body)
        self.assertEqual({g.role for g in access.grants_of_user(w.olive, self.wes, w.acme)}, {"agora.right_view"})

    def test_the_superseded_app_roles_are_refused_through_the_console_too(self):
        w = self.w
        for role in ("moab.operator", "canopy.viewer"):
            body = self.grant(self.olive_c, self.wes, w.north, role).content.decode()
            self.assertIn("may not assign", body)
        self.assertEqual(access.grants_of_user(w.olive, self.wes, w.acme), [])

    def test_a_non_htmx_post_redirects_back_to_the_person(self):
        response = self.grant(self.olive_c, self.wes, self.w.north, "agora.right_view", hx=False)
        self.assertEqual(response.status_code, 302)

    def test_a_refused_grant_comes_back_as_a_message_in_the_same_panel(self):
        w = self.w
        body = self.grant(self.sid_c, self.wes, w.south, "agora.right_view").content.decode()  # sid administers North only
        self.assertIn('class="callout callout--negative" role="alert"', body)
        self.assertIn("may not assign", body)
        self.assertEqual(access.grants_of_user(w.olive, self.wes, w.acme), [])

    def test_the_forms_only_offer_what_the_viewer_may_assign(self):
        body = self.html(self.sid_c, f"/organizations/users/{self.wes.pk}/")
        options = re.search(r'<select name="node".*?</select>', body, re.S).group(0)
        self.assertIn("North", options)
        self.assertNotIn("South", options)
        self.assertNotIn(">Acme", options)
        roles = re.search(r'<select name="role".*?</select>', body, re.S).group(0)
        for absent in ("Tenant owner", "Tenant administrator", "Platform"):
            self.assertNotIn(absent, roles)
        self.assertIn("Tenant site user", roles)
        for retired in ("Moab", "Canopy"):
            self.assertNotIn(retired, roles)  # the app ladders are no longer offered to anyone
        owner_body = self.html(self.olive_c, f"/organizations/users/{self.wes.pk}/")
        owner_roles = re.search(r'<select name="role".*?</select>', owner_body, re.S).group(0)
        self.assertIn("Tenant administrator", owner_roles)
        self.assertNotIn("Tenant owner", owner_roles)  # nobody grants the owner seat
        self.assertIn("Rights override", owner_roles)  # the granular overrides sit in their own group

    def test_the_role_choices_follow_the_chosen_node(self):
        w = self.w
        at_root = self.olive_c.get(f"/organizations/users/{self.wes.pk}/roles-for/", {"node": str(w.acme_root.pk)}).content.decode()
        at_site = self.olive_c.get(f"/organizations/users/{self.wes.pk}/roles-for/", {"node": str(w.north.pk)}).content.decode()
        self.assertIn("Tenant administrator", at_root)
        self.assertNotIn("Tenant administrator", at_site)  # the root only: administrators are global
        self.assertIn("Tenant site manager", at_site)
        self.assertEqual(self.sid_c.get(f"/organizations/users/{self.wes.pk}/roles-for/", {"node": str(w.south.pk)}).content.decode().strip(), "")
        self.assertEqual(self.olive_c.get(f"/organizations/users/{self.wes.pk}/roles-for/", {"node": "not-a-uuid"}).content.decode().strip(), "")

    def test_there_is_no_way_to_edit_your_own_access_in_the_ui_or_by_posting(self):
        w = self.w
        body = self.html(self.olive_c, f"/organizations/users/{w.olive.pk}/")
        self.assertIn("You cannot change your own access", body)
        self.assertNotIn('name="role"', body)
        self.assertNotIn("Remove from", body)
        refused = self.grant(self.olive_c, w.olive, w.north, "agora.right_view")
        self.assertIn("cannot change your own access", refused.content.decode())
        self.assertEqual({g.role for g in access.grants_of_user(w.olive, w.olive, w.acme)}, {"agora.tenant_owner"})

    def test_revoking_is_offered_only_where_allowed_and_works_through_htmx(self):
        w = self.w
        access.grant_role(w.olive, self.wes, w.north, "agora.right_view")
        access.grant_role(w.olive, self.wes, w.south, "agora.right_view")
        sid_view = self.html(self.sid_c, f"/organizations/users/{self.wes.pk}/")
        self.assertEqual(sid_view.count("grants/revoke/"), 1 * 2)  # one form: action + hx-post, for North only
        self.assertIn("North", sid_view)
        self.assertNotIn("South", sid_view)  # outside sid's subtree: not even listed
        response = self.olive_c.post(f"/organizations/users/{self.wes.pk}/grants/revoke/", {"node": str(w.north.pk), "role": "agora.right_view"}, **HX)
        self.assertNotIn("<html", response.content.decode())
        self.assertEqual([(g.node_id, g.role) for g in access.grants_of_user(w.olive, self.wes, w.acme)], [(w.south.pk, "agora.right_view")])
        self.assertContains(response, "Removed access for")
        audit_id = re.search(r'name="undo" value="(\d+)"', response.content.decode()).group(1)
        restored = self.olive_c.post(f"/organizations/users/{self.wes.pk}/grants/add/", {
            "node": str(w.north.pk), "role": "agora.right_view", "undo": audit_id,
        }, **HX)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(
            {g.node_id for g in access.grants_of_user(w.olive, self.wes, w.acme)}, {w.north.pk, w.south.pk},
        )


    def test_posting_a_node_from_another_tenant_does_nothing(self):
        w = self.w
        globex, gina, groot = w.second_tenant()
        body = self.grant(self.olive_c, self.wes, groot, "agora.right_view").content.decode()
        self.assertIn("Choose a node", body)
        revoked = self.olive_c.post(f"/organizations/users/{self.wes.pk}/grants/revoke/", {"node": str(groot.pk), "role": "agora.right_view"}, **HX)
        self.assertIn("Unknown grant", revoked.content.decode())

    def test_invite_is_htmx_uniform_and_appears_in_the_list(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        known = self.olive_c.post("/organizations/users/invite/", {"name": "Gina", "email": gina.email}, **HX).content.decode()
        fresh = self.olive_c.post("/organizations/users/invite/", {"name": "New Person", "email": "newp@acme.example"}, **HX).content.decode()
        status_headline = r'role="status">[\s\S]*?<strong>([^<]+)</strong>'
        known_message = re.search(status_headline, known)
        fresh_message = re.search(status_headline, fresh)
        self.assertIsNotNone(known_message)
        self.assertIsNotNone(fresh_message)
        self.assertEqual(known_message.group(1), fresh_message.group(1))
        self.assertNotIn("<html", fresh)
        self.assertIn("newp@acme.example", fresh)

    def test_add_user_sends_no_email_and_invite_queues_the_password_link(self):
        client = self.sid_c
        page = reverse("console:people")
        add = reverse("console:user_create")
        self.assertContains(client.get(page), "New User")
        self.assertContains(client.get(add), "<h1>Add User</h1>", html=True)
        email = "new-sidecar@acme.example"
        response = client.post(add, {"name": "Sidecar Person", "email": email})
        user = accounts.get_by_email(email)
        detail = reverse("console:person", args=[user.pk])
        self.assertRedirects(response, detail)
        self.assertTrue(accounts.has_active_membership(user, self.w.acme))
        self.assertFalse(OutboxMessage.objects.filter(to_email=email).exists())
        self.assertContains(client.get(page), f'href="{detail}" data-shell-detail')
        invite = reverse("console:user_invite", args=[user.pk])
        self.assertContains(client.get(detail), ">Invite<")
        self.assertContains(client.post(invite), "Invitation queued")
        message = OutboxMessage.objects.get(to_email=email)
        self.assertEqual(message.kind, "invite")
        self.assertIn(accounts.set_password_url(user).rsplit("/", 2)[0] + "/", message.body)

    def test_a_site_user_has_no_invite_form_and_posting_one_is_refused_but_a_site_manager_may_invite(self):
        w = self.w
        ula = member(w.olive, w.acme, "ula@acme.example", (w.north, "agora.site_user"))
        ula_c = signed_in(ula.email)
        self.assertEqual(ula_c.get("/organizations/users/").status_code, 404)
        body = ula_c.post("/organizations/users/invite/", {"name": "N", "email": "n@x.example"}, **HX).content.decode()
        self.assertIn("may not invite", body)
        self.assertIsNone(accounts.get_by_email("n@x.example"))
        self.assertIn("New User", self.html(self.sid_c, "/organizations/users/"))
        self.sid_c.post("/organizations/users/invite/", {"name": "N", "email": "n@x.example"}, **HX)
        self.assertIsNotNone(accounts.get_by_email("n@x.example"))

    def test_removing_a_member_works_and_a_forbidden_one_explains_itself(self):
        w = self.w
        access.grant_role(w.olive, self.wes, w.north, "agora.right_view")
        self.assertEqual(self.olive_c.post(f"/organizations/users/{self.wes.pk}/remove/").status_code, 302)
        self.assertFalse(accounts.has_active_membership(self.wes, w.acme))
        undo = self.olive_c.session["removal_undo"]["fields"]["undo"]
        self.assertNotContains(self.olive_c.get(reverse("console:people")), self.wes.email)
        self.assertContains(self.olive_c.get(reverse("console:people"), {"state": "inactive"}, **HX), self.wes.email)
        response = self.olive_c.post(f"/organizations/users/{self.wes.pk}/remove/", {"undo": undo})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(accounts.has_active_membership(self.wes, w.acme))
        self.assertEqual({g.role for g in access.grants_of_user(w.olive, self.wes, w.acme)}, {"agora.right_view"})
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_admin"))  # a peer administrator: not theirs to remove
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        refused = signed_in(adam.email).post(f"/organizations/users/{co.pk}/remove/")
        self.assertEqual(refused.status_code, 400)
        self.assertTrue(accounts.has_active_membership(co, w.acme))

    def test_a_tenant_owner_deactivates_and_reactivates_an_account_from_the_console(self):
        url = f"/organizations/users/{self.wes.pk}/account/"
        self.assertEqual(self.olive_c.post(url, {"action": "deactivate"})["Location"], f"/organizations/users/{self.wes.pk}/")
        self.wes.refresh_from_db()
        self.assertFalse(self.wes.is_active)
        self.assertIn("account deactivated", self.html(self.olive_c, f"/organizations/users/{self.wes.pk}/"))
        self.assertIn(">Reactivate<", self.html(self.olive_c, f"/organizations/users/{self.wes.pk}/"))
        self.olive_c.post(url, {"action": "reactivate"})
        self.wes.refresh_from_db()
        self.assertTrue(self.wes.is_active)
        self.assertEqual(self.olive_c.post(url, {"action": "rename", "name": "Former employee 3"}).status_code, 302)
        self.wes.refresh_from_db()
        self.assertEqual((self.wes.name, self.wes.is_active), ("Former employee 3", True))

    def test_a_site_administrator_cannot_deactivate_anyone(self):
        refused = self.sid_c.post(f"/organizations/users/{self.ann.pk}/account/", {"action": "deactivate"})
        self.assertEqual(refused.status_code, 400)
        self.ann.refresh_from_db()
        self.assertTrue(self.ann.is_active)

    def test_an_owner_cannot_deactivate_themselves_from_the_console(self):
        refused = self.olive_c.post(f"/organizations/users/{self.w.olive.pk}/account/", {"action": "deactivate"})
        self.assertEqual(refused.status_code, 400)
        self.assertIn("cannot change your own account", refused.content.decode())

    def test_every_post_needs_a_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = self.olive_c.cookies
        for path in (f"/organizations/users/{self.wes.pk}/grants/add/", "/organizations/users/invite/", f"/organizations/users/{self.wes.pk}/remove/"):
            self.assertEqual(strict.post(path, {}).status_code, 403, path)


class CustomerSiteTests(ConsoleBase):
    """The Sites page is the one console surface for every location kind (#80): customer sites (ship-to addresses, no org node) are listed
    and added there, under the same data.* verbs the removed Locations page used."""

    ADDR = {"name": "Ship-to 9", "address_line1": "9 Dock St", "city": "Nampa", "region": "ID", "country": "us"}

    def setUp(self):
        super().setUp()
        self.mgr = member(self.w.olive, self.w.acme, "m@acme.example", *testkit.crud(self.w.acme_root))
        self.mgr_c = signed_in(self.mgr.email)

    def test_the_sites_page_lists_and_creates_a_customer_site_end_to_end(self):
        w = self.w
        c = self.mgr_c
        page = self.html(c, "/organizations/sites/")
        self.assertIn("New Site", page)
        detail = self.html(c, "/organizations/sites/create/")
        self.assertIn("Customer site", detail)
        self.assertIn("North", page)  # operating sites are still listed
        self.assertNotRegex(page, r'<select name="customer_company"')
        form = re.search(r'<form[^>]*action="/organizations/sites/customer/create/".*?</form>', detail, re.S).group(0)
        self.assertNotIn('name="company"', form)  # no company dropdown, and no time zone, contacts or references: name and address only
        for absent in ("timezone", "contacts", "external_refs", "kind"):
            self.assertNotIn(f'name="{absent}"', form)
        before = set(tenancy.nodes_of(w.acme))
        self.assertEqual(c.post("/organizations/sites/customer/create/", self.ADDR).status_code, 302)
        self.assertEqual(set(tenancy.nodes_of(w.acme)), before)  # no org node
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        self.assertEqual((loc.kind, loc.node_id, loc.country, loc.timezone, loc.tenant_id), ("customer_site", None, "US", "UTC", w.acme.pk))
        page = self.html(c, "/organizations/sites/")
        self.assertIn("Ship-to 9", page)
        self.assertIn("Ship-to address, no org node", page)
        self.assertIn("ship-to", page)
        self.assertIn("Customer site", page)
        bad = c.post("/organizations/sites/customer/create/", {**self.ADDR, "name": "Bad", "country": "USA"})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Ensure this value has at most 2 characters", status_code=400)
        self.assertEqual(c.post("/organizations/sites/customer/create/", {**self.ADDR, "name": "", "city": ""}).status_code, 400)

    def test_the_owner_can_add_a_customer_site_and_a_viewer_can_only_see_it(self):
        w = self.w
        self.assertEqual(self.olive_c.post("/organizations/sites/customer/create/", self.ADDR).status_code, 302)
        viewer = member(w.olive, w.acme, "v@acme.example", (w.acme_root, "agora.right_view"))
        viewer_c = signed_in(viewer.email)
        page = self.html(viewer_c, "/organizations/sites/")
        self.assertIn("Ship-to 9", page)  # data.view at the root lists it
        self.assertNotIn("Add a customer site", page)  # data.create is absent: the control is not rendered
        self.assertNotIn(">Retire<", page)
        self.assertEqual(viewer_c.post("/organizations/sites/customer/create/", {**self.ADDR, "name": "Rogue"}).status_code, 400)  # and the service refuses it
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        self.assertEqual(viewer_c.post(f"/organizations/sites/{loc.pk}/retire/").status_code, 404)
        self.assertNotIn("Rogue", self.html(self.olive_c, "/organizations/sites/"))

    def test_a_site_manager_reads_customer_sites_through_their_tenant_wide_view_and_cannot_add_or_retire(self):
        self.assertEqual(self.olive_c.post("/organizations/sites/customer/create/", self.ADDR).status_code, 302)
        page = self.html(self.sid_c, "/organizations/sites/")  # the site manager role carries tenant-wide data.view, as it did for the old Locations page
        self.assertIn("Ship-to 9", page)
        self.assertNotIn("Add a customer site", page)
        self.assertNotIn(">Retire<", page)
        self.assertEqual(self.sid_c.post("/organizations/sites/customer/create/", self.ADDR).status_code, 400)
        loc = next(l for l in locations.list_locations(self.mgr, self.w.acme) if l.name == "Ship-to 9")
        self.assertEqual(self.sid_c.post(f"/organizations/sites/{loc.pk}/retire/").status_code, 404)

    def test_a_customer_site_is_retired_from_the_sites_page(self):
        w = self.w
        c = self.mgr_c
        c.post("/organizations/sites/customer/create/", self.ADDR)
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        detail_url = reverse("console:site_detail", args=[loc.pk])
        self.assertIn(f'href="{detail_url}" data-shell-detail', self.html(c, "/organizations/sites/"))
        self.assertContains(c.get(detail_url), ">Deactivate<")
        self.assertEqual(c.post(detail_url, {"action": "deactivate"}).status_code, 302)
        self.assertEqual([l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9"], [])
        self.assertNotIn("Ship-to 9", self.html(c, "/organizations/sites/"))
        self.assertIn("Ship-to 9", self.html(c, "/organizations/sites/?state=inactive"))
        self.assertContains(c.get(detail_url), ">Reactivate<")
        self.assertEqual(c.post(detail_url, {"action": "reactivate"}).status_code, 302)
        self.assertIn("Ship-to 9", self.html(c, "/organizations/sites/"))

    def test_the_removed_locations_page_is_gone(self):
        w = self.w
        for path in ("/locations/", "/locations/create/", f"/locations/{w.loc_north.pk}/", f"/locations/{w.loc_north.pk}/archive/"):
            self.assertEqual(self.olive_c.get(path).status_code, 404, path)
            self.assertEqual(self.olive_c.post(path, {}).status_code, 404, path)
        from django.urls import NoReverseMatch, reverse
        for name in ("locations", "location_create", "location_edit", "location_archive"):
            with self.assertRaises(NoReverseMatch):
                reverse(f"console:{name}", **({"args": [w.loc_north.pk]} if name in ("location_edit", "location_archive") else {}))

    def test_the_tenant_owner_creates_a_site_from_the_sites_page_and_a_person_with_crud_rights_cannot_make_a_tenant_site(self):
        w = self.w
        data = {"company": str(w.acme_root.pk), "kind": "facility", "name": "East", "address_line1": "5 East Rd", "city": "Boise", "country": "US", "timezone": "America/Boise"}
        self.assertEqual(self.olive_c.post("/organizations/sites/create/", data).status_code, 302)
        self.assertIn("East", self.html(self.olive_c, "/organizations/sites/"))
        mgr = member(w.olive, w.acme, "m@acme.example", *testkit.crud(w.acme_root))
        mgr_c = signed_in(mgr.email)
        page = self.html(mgr_c, "/organizations/sites/create/")
        self.assertNotIn("(tenant company)", page)  # the tenant company is not in this person's Company list: shaping the org tree is the owner's
        self.assertEqual(mgr_c.post("/organizations/sites/create/", {**data, "name": "Rogue"}).status_code, 400)
        self.assertNotIn("Rogue", self.html(self.olive_c, "/organizations/sites/"))


class CompanyAndSiteLinkTests(ConsoleBase):
    """The owner's console direction on #48: a new site picks its company from the Company dropdown; the chain is user -> site -> company;
    the site timezone is a dropdown, not free text."""

    SITE = {"name": "Eagle Dock", "address_line1": "5 East Rd", "city": "Boise", "country": "US", "timezone": "America/Boise"}

    def test_a_site_is_linked_to_a_company_chosen_from_the_dropdown_and_a_client_site_needs_no_type(self):
        w = self.w
        self.assertEqual(self.olive_c.post("/organizations/companies/create/", {"name": "Eagle Foods"}).status_code, 302)
        company = next(n for n in tenancy.nodes_of(w.acme) if n.name == "Eagle Foods")
        page = self.html(self.olive_c, "/organizations/sites/create/")
        select = re.search(r'<select name="company".*?</select>', page, re.S).group(0)
        self.assertIn("Acme (tenant company)", select)
        self.assertIn("Eagle Foods", select)
        self.assertEqual(self.olive_c.post("/organizations/sites/create/", {**self.SITE, "company": str(company.pk)}).status_code, 302)
        dock = next(n for n in tenancy.nodes_of(w.acme) if n.name == "Eagle Dock")
        self.assertEqual((dock.parent_id, tenancy.node_class(dock)), (company.pk, "client_site"))
        self.assertEqual(locations.location_of_node(dock.pk).kind, "client_site")
        self.assertIn("Eagle Foods", self.html(self.olive_c, "/organizations/sites/"))  # the company shows beside its site

    def test_a_tenant_site_needs_its_type_and_a_made_up_company_is_refused(self):
        w = self.w
        bad = self.olive_c.post("/organizations/sites/create/", {**self.SITE, "name": "Plant", "company": str(w.acme_root.pk)})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Choose a production site or a facility", status_code=400)
        other = self.olive_c.post("/organizations/sites/create/", {**self.SITE, "name": "Plant", "company": str(w.north.pk)})  # a site is not a company
        self.assertEqual(other.status_code, 400)
        self.assertEqual([n.name for n in tenancy.nodes_of(w.acme) if n.name == "Plant"], [])

    def test_the_timezone_is_a_dropdown_of_zone_names_not_free_text(self):
        page = self.html(self.olive_c, "/organizations/sites/create/")
        select = re.search(r'<select name="timezone".*?</select>', page, re.S).group(0)
        for zone in ("America/Boise", "Europe/London", "UTC"):
            self.assertIn(f'value="{zone}"', select)
        self.assertNotRegex(page, r'<input[^>]*name="timezone"')
        bad = self.olive_c.post("/organizations/sites/create/", {**self.SITE, "name": "Zed", "company": str(self.w.acme_root.pk), "kind": "facility", "timezone": "Mars/Base"})
        self.assertEqual(bad.status_code, 400)

    def test_companies_have_their_own_section_and_the_sites_page_lists_only_sites(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        locations.create_client_site(w.olive, co, name="Eagle Dock", **testkit.ADDRESS)
        companies = self.html(self.olive_c, "/organizations/companies/")
        self.assertIn("Eagle Foods", companies)
        self.assertIn("Acme", companies)  # the tenant company heads the list
        self.assertIn("New Company", companies)
        self.assertNotIn("Eagle Dock", companies)
        sites = self.html(self.olive_c, "/organizations/sites/")
        self.assertIn("Eagle Dock", sites)
        self.assertNotIn("Add a client company", sites)
        self.assertNotRegex(sites, r"<td>Eagle Foods</td><td><span[^>]*>client</span></td><td></td>")  # a company is not a row of the sites table
        self.assertEqual(self.olive_c.post("/organizations/companies/create/", {"name": "Eagle Foods"}).status_code, 400)  # names are unique
        self.assertEqual(self.olive_c.post(f"/organizations/companies/{co.pk}/retire/").status_code, 302)
        self.assertIn("retired", self.html(self.olive_c, "/organizations/companies/?state=inactive"))

    def test_company_reactivation_leaves_sites_archived_until_reactivated_individually(self):
        world = self.w
        company = locations.create_company(world.olive, world.acme, "Eagle Foods")
        site = locations.create_client_site(world.olive, company, **self.SITE)
        company_url = reverse("console:company_detail", args=[company.pk])
        site_url = reverse("console:site_detail", args=[site.pk])
        client = self.olive_c
        self.assertRedirects(client.post(company_url, {"action": "save", "name": "Renamed Foods"}), company_url)
        self.assertRedirects(client.post(site_url, {**self.SITE, "action": "save", "name": "Renamed Dock"}), site_url)
        self.assertEqual(tenancy.get_node(site.node_id).name, "Renamed Dock")

        self.assertRedirects(client.post(company_url, {"action": "deactivate"}), company_url)
        self.assertEqual(client.post(site_url, {"action": "reactivate"}).status_code, 400)
        self.assertRedirects(client.post(company_url, {"action": "reactivate"}), company_url)
        self.assertTrue(tenancy.get_node(company.pk).is_active)
        site.refresh_from_db()
        self.assertIsNotNone(site.archived_at)
        self.assertFalse(tenancy.get_node(site.node_id).is_active)

        self.assertRedirects(client.post(site_url, {"action": "reactivate"}), site_url)
        site.refresh_from_db()
        self.assertIsNone(site.archived_at)
        self.assertTrue(tenancy.get_node(site.node_id).is_active)

    def test_the_company_section_offers_create_and_retire_only_to_whoever_may_act(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        page = self.html(self.sid_c, "/organizations/companies/")  # a site administrator may read the list
        self.assertNotIn("Add a client company", page)
        self.assertNotIn(">Retire<", page)
        self.assertEqual(self.sid_c.post("/organizations/companies/create/", {"name": "Rogue Co"}).status_code, 400)
        self.assertEqual(self.sid_c.post(f"/organizations/companies/{co.pk}/retire/").status_code, 404)
        self.assertEqual(signed_in(self.wes.email).get("/organizations/companies/").status_code, 404)

    def test_sidebar_places_home_then_the_v2_sections(self):
        response = self.olive_c.get("/")
        self.assertEqual(response.status_code, 200)
        body_context = response.context
        body = response.content.decode()
        labels = (
            "Home", "Monitor &amp; Manage", "Health &amp; Events", "Configure",
            "Organizations", "Get Help",
        )
        sidebar = body[body.index('aria-label="Primary"'):body.index("</aside>")]
        nav = sidebar[:sidebar.index("</nav>")]
        self.assertNotIn('title="Settings"', nav)
        self.assertNotIn('href="/settings/"', nav)
        profile = body[body.index('class="shell-profile"'):body.index('id="shell-search-trigger"')]
        self.assertRegex(profile, r'<a href="/settings/">(?:(?!</a>)[\s\S])*<span>Account</span></a>')
        offsets = [sidebar.index(f'title="{label}"') for label in labels]
        self.assertEqual(offsets, sorted(offsets))
        self.assertLess(sidebar.index('title="Workflow events"'), sidebar.index('title="User events"'))
        self.assertLess(sidebar.index('title="User events"'), sidebar.index('title="Endpoint events"'))
        monitor = next(group for group in body_context["shell_primary"] if group["label"] == "Monitor & Manage")
        self.assertEqual([child["label"] for child in monitor["children"]],
                         ["Analytics", "Programs", "Tasks", "Reports", "Logs", "Endpoint events"])
        telemetry = monitor["children"][-1]
        self.assertEqual([child["label"] for child in telemetry["children"]],
                         ["Twins", "Gateways", "Tags", "Sensors", "Devices"])
        configure = next(group for group in body_context["shell_primary"] if group["label"] == "Configure")
        configure_telemetry = next(child for child in configure["children"] if child["label"] == "Telemetry")
        self.assertEqual([child["label"] for child in configure_telemetry["children"]], ["Metrics"])
        self.assertLess(sidebar.index('title="MQTT"'), sidebar.index('title="Webhooks"'))
        self.assertLess(sidebar.index('title="Users"'), sidebar.index('title="Departments"'))
        self.assertLess(sidebar.index('title="Departments"'), sidebar.index('title="Sites"'))
        self.assertLess(sidebar.index('title="Sites"'), sidebar.index('title="Companies"'))
        help_menu = next(group for group in body_context["shell_bottom"] if group["label"] == "Get Help")
        self.assertEqual([item["label"] for item in help_menu["children"]],
                         ["User Guide", "Runbooks", "Privacy Policy"])
        self.assertNotIn('title="Data dictionary"', sidebar)
        self.assertNotIn('title="Style guide"', sidebar)
        self.assertIn('title="Twins"', sidebar)
        self.assertIn('title="Metrics"', sidebar)
        for absent in ('title="Device types"',
                       'title="Overview"', 'title="Canopy guide"', 'title="System overview"'):
            self.assertNotIn(absent, sidebar)

    def test_nav_glyphs_are_unique_and_only_groups_have_glyphs(self):
        body = self.html(self.olive_c, "/")
        nav = body[body.index('aria-label="Primary"'):body.index("</nav>")]

        groups = re.findall(r'<summary class="shell-link"[^>]*>(.*?)</summary>', nav, re.S)
        self.assertEqual(len(groups), 11)
        glyphs = []
        for group in groups:
            glyph = re.match(r"<svg.*?</svg>", group, re.S)
            self.assertIsNotNone(glyph, group)
            glyphs.append(re.sub(r"\s+", "", glyph.group(0)))
        self.assertEqual(len(glyphs), len(set(glyphs)), glyphs)
        leaves = re.findall(r'<a class="shell-link"[^>]*>(.*?)</a>', nav, re.S)
        self.assertIn("<span>Home</span>", leaves)
        self.assertNotIn("<span>Settings</span>", leaves)
        for leaf in leaves:
            self.assertNotIn("<svg", leaf)

    def test_only_the_open_leaf_is_selected_and_the_band_uses_theme_tokens(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/shell.css")).read()
        self.assertNotIn("data-active", css)
        selected = re.search(
            r"\.shell-navigation \.shell-link\[aria-current=\"page\"\] \{([^}]*)\}", css
        ).group(1)
        self.assertIn("background: var(--sel-bg)", selected)
        self.assertIn("color: var(--accent)", selected)
        self.assertIn("font-weight: 700", selected)
        self.assertNotRegex(selected, r"#[0-9a-fA-F]")
        square = css[css.index(".shell-navigation .shell-link,"):css.index(".shell-navigation li li >")]
        self.assertIn("border-radius: 0", square)
        self.assertIn("padding-inline: 28px", square)
        self.assertIn("min-height: 48px", square)
        self.assertIn("font-weight: 400", square)

        for depth, padding in enumerate((76, 124, 172), start=2):
            selector = ".shell-navigation " + " ".join(["li"] * depth)
            self.assertIn(
                f"{selector} > .shell-link,\n"
                f"{selector} > details > .shell-link {{ padding-inline-start: {padding}px; }}",
                css,
            )

        def rail(path):
            body = self.html(self.olive_c, path)
            return body[body.index('<aside class="shell-sidebar"'):body.index("</aside>")]

        def tag(source, title):
            found = re.search(rf'<a class="shell-link"[^>]*title="{title}"[^>]*>', source)
            self.assertIsNotNone(found, title)
            return found.group(0)

        home = rail("/")
        self.assertEqual(home.count('aria-current="page"'), 1)
        self.assertIn('aria-current="page"', tag(home, "Home"))
        self.assertIsNone(re.search(r"<summary[^>]*aria-current", home))
        self.assertNotIn("data-active", home)
        self.assertNotIn("<details open>", home)

        events = rail("/health/business-events/")
        self.assertEqual(events.count('aria-current="page"'), 1)
        self.assertIn('aria-current="page"', tag(events, "Business events"))
        self.assertRegex(events, r'<details open>\s*<summary class="shell-link" title="Health &amp; Events">')
        self.assertNotRegex(events, r'<summary class="shell-link" title="Health &amp; Events"[^>]*aria-current')
        self.assertRegex(events, r'<details>\s*<summary class="shell-link" title="Notifications">')
        self.assertRegex(events, r'<details>\s*<summary class="shell-link" title="Configure">')
        self.assertNotIn("data-active", events)

        settings_page = rail("/settings/")
        self.assertNotIn('aria-current="page"', settings_page)
        self.assertRegex(settings_page, r'<details>\s*<summary class="shell-link" title="Get Help">')
        self.assertNotIn("<details open>", settings_page)

    def test_devices_opens_its_catalog_and_mqtt_is_one_screen(self):
        devices = self.html(self.olive_c, "/monitor/telemetry/devices/")
        start = devices.index('aria-label="Device catalog"')
        catalog = devices[start:devices.index("</nav>", start)]
        for label in ("Devices", "Device types"):
            self.assertIn(f">{label}<", catalog)
        for label in ("Gateways", "Tags", "Sensors"):
            self.assertNotIn(f">{label}<", catalog)
        mqtt = self.html(self.olive_c, "/configure/conduits/mqtt/")
        self.assertIn("<h1>MQTT</h1>", mqtt)
        self.assertLess(mqtt.index("Broker configuration"), mqtt.index(">Credentials<"))
        self.assertIn("Issue credential", mqtt)
        self.assertIn('id="mqtt-passwd"', mqtt)
        self.assertIn('id="mqtt-acl"', mqtt)
        same = self.html(self.olive_c, "/observe/connections/broker/")
        self.assertIn("<h1>MQTT</h1>", same)
        self.assertIn("Broker configuration", same)
        self.assertIn("Issue credential", same)

    def test_a_published_process_becomes_a_runbook_when_the_page_opens(self):
        from apps.workflow.models import ProcessDefinition

        ProcessDefinition.objects.create(
            key="ship", version=1, process_id="ship", status="published",
            bpmn_xml="""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="ship" isExecutable="true">
    <bpmn:startEvent id="start"/>
    <bpmn:sequenceFlow id="a" sourceRef="start" targetRef="pack"/>
    <bpmn:userTask id="pack" name="Pack the order"/>
    <bpmn:sequenceFlow id="b" sourceRef="pack" targetRef="end"/>
    <bpmn:endEvent id="end"/>
  </bpmn:process>
</bpmn:definitions>
""",
        )
        body = self.html(self.olive_c, "/help/runbooks/")
        self.assertIn("Pack the order", body)
        self.assertIn("Person.", body)
        self.assertLess(body.index("Start."), body.index("Pack the order"))
        self.assertNotIn("No published process automations yet.", body)

    def test_analytics_keeps_the_question_box_at_the_bottom_with_clear_beside_it(self):
        body = self.html(self.olive_c, "/monitor/analytics/")
        self.assertLess(body.index('id="thread"'), body.index('class="ask-row"'))
        self.assertNotIn('id="scope-select"', body)
        self.assertEqual(body.count('id="open-scope"'), 1)
        self.assertNotIn("ABOS data", body)
        nav = re.search(r'<nav[^>]*class="shell-navigation".*?</nav>', body, re.S).group()
        self.assertNotIn("pinned views", nav.lower())
        row = body[body.index('class="ask-row"'):body.index('id="clear-board"')]
        self.assertIn('id="ask"', row)
        self.assertIn('id="add-document"', row)
        self.assertRegex(row, r'<button type="button" class="scope-button" id="open-scope"[^>]*><svg[^>]*>[\s\S]*?</svg>\s*</button>')
        self.assertLess(row.index('id="context-tiles"'), row.index('id="open-scope"'))
        self.assertLess(row.index('id="open-scope"'), row.index('id="ask"'))
        self.assertIn("Clear board", body[body.index('id="clear-board"'):body.index('id="clear-board"') + 80])
        self.assertIn('id="scope-card"', body)
        baseline = re.search(r'<button type="button" id="scope-baseline"[^>]*>', body)
        self.assertIsNotNone(baseline)
        self.assertIn('aria-current="true"', baseline.group(0))
        self.assertIn('aria-pressed="true"', baseline.group(0))
        self.assertIn('src="/static/core/img/suite-agora.png"', body)
        self.assertIn(">ABOS<", body)
        self.assertRegex(body, r'id="selector-integrations"[^>]*>\s*<button type="button" id="scope-baseline"')
        self.assertIn('<details class="scope-section" id="scope-apps" open>', body)
        for section in ("documents", "pins"):
            self.assertIn(f'<details class="scope-section" id="scope-{section}">', body)
        self.assertIn("canopy/registry.css", body)
        self.assertRegex(body, r'<button type="button" class="add" id="add-document" aria-label="Upload documents"')
        self.assertNotIn(">Add document<", body)
        crumb = re.search(r'aria-label="Breadcrumb">(.*?)</nav>', body).group(1)
        self.assertNotRegex(crumb, r">Home<")
        self.assertNotIn("<a", crumb)
        self.assertEqual(crumb, "/ Monitor &amp; Manage / Analytics")

    def test_a_clients_grant_row_names_the_company_its_site_sits_under(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        dock = locations.create_client_site(w.olive, co, name="Eagle Dock", **testkit.ADDRESS)
        cy = member(w.olive, w.acme, "cy@eagle.example", (dock.node, "agora.client_site_user"))
        body = self.html(self.olive_c, f"/organizations/users/{cy.pk}/")
        self.assertIn("Eagle Dock", body)
        self.assertIn("Eagle Foods", body)
        self.assertIn("Client user: read-only", body)
        options = re.search(r'<select name="node".*?</select>', body, re.S).group(0)
        self.assertIn("Eagle Foods", options)  # the only places on offer are inside their own company
        for absent in ("North", "South", "Acme"):
            self.assertNotIn(absent, options)
