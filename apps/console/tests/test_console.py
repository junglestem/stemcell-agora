"""The one HTMX management UI, at tenant scope only (there is no platform scope). Out-of-scope controls are ABSENT from the page (not disabled, not greyed), the tenant
boundary answers 404, and the shell chrome follows the suite standard (icon bar on signed-in surfaces only)."""
import re

from django.test import Client, TestCase, override_settings

from apps.access import services as access
from apps.accounts import services as accounts
from apps.locations import services as locations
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
    def test_anonymous_surfaces_show_no_icon_bar_and_carry_the_favicon(self):
        anon = Client()
        for path in ("/login/", "/password/reset/"):
            body = anon.get(path).content.decode()
            self.assertNotIn("app-switcher", body, path)
            self.assertNotIn("app-tile", body, path)
            self.assertIn('rel="icon"', body)
            self.assertIn("core/img/favicon-32.png", body)
            self.assertIn("apple-touch-icon", body)
        self.assertIn("/login/", anon.get("/")["Location"])

    def test_the_icon_bar_is_on_signed_in_surfaces_in_fixed_order_left_of_the_profile(self):
        body = self.html(self.olive_c, "/")
        order = re.findall(r'data-app-id="(\w+)"', body)
        self.assertEqual(order, ["agora", "moab", "canopy", "bazaar"])
        self.assertLess(body.index("app-switcher"), body.index('class="profile"'))
        self.assertIn('id="profile-button"', body)
        switcher_end = body.index("</nav>", body.index("app-switcher"))
        between = body[switcher_end:body.index('class="profile"')]
        self.assertNotIn("<a ", between)
        self.assertNotIn("<button", between)
        menu = body[body.index('id="profile-menu"'):body.index("</header>")]
        self.assertIn("Sign out", menu)
        self.assertIn('<aside class="sidebar"', body)
        self.assertIn('aria-current="page"', body)
        self.assertEqual(body.count('<em class="brand-tagline">smarter systems, brilliant business.</em>'), 1)
        self.assertLess(body.index("brand-tagline"), body.index("app-switcher"))
        self.assertIn('aria-current="true"', body)
        self.assertEqual(re.search(r'<a class="app-tile" href="[^"]*" data-app-switcher data-app-id="agora" aria-current="true"', body) is not None, True)
        self.assertEqual(body.count('class="app-tile-off"'), 3)  # nothing else adopted: greyed, linking to junglestem.com
        self.assertIn("https://junglestem.com/moab/", body)

    def test_the_profile_menu_carries_help_after_the_separator_and_before_sign_out(self):
        # Canopy's pattern (templates/includes/profile_menu.html): the guide item sits after the last separator, before Sign out
        body = self.html(self.olive_c, "/")
        menu = body[body.index('id="profile-menu"'):body.index("</header>")]
        main = menu[:menu.index('id="theme-menu"')]
        self.assertIn('<a id="guide-item" role="menuitem" class="mi" href="/application/help/view">', main)
        self.assertLess(main.rindex('role="separator"'), main.index('id="guide-item"'))
        self.assertLess(main.index('id="guide-item"'), main.index("Sign out"))

    def test_the_profile_menu_carries_privacy_policy_in_the_bottom_group_between_help_and_sign_out(self):
        # #93, suite standard: same slot in Agora, Moab and Canopy; the website page is canonical and opens in a new tab
        body = self.html(self.olive_c, "/")
        menu = body[body.index('id="profile-menu"'):body.index("</header>")]
        main = menu[:menu.index('id="theme-menu"')]
        self.assertIn(
            '<a id="privacy-item" role="menuitem" class="mi" href="https://junglestem.com/privacy-policy/" target="_blank" rel="noopener">', main)
        self.assertIn("</svg>Privacy Policy</a>", main)
        self.assertLess(main.rindex('role="separator"'), main.index('id="privacy-item"'))
        self.assertLess(main.index('id="guide-item"'), main.index('id="privacy-item"'))
        self.assertLess(main.index('id="privacy-item"'), main.index("Sign out"))

    def test_the_help_page_renders_for_a_signed_in_user_and_not_for_an_anonymous_one(self):
        body = self.html(self.olive_c, "/application/help/view")
        self.assertIn("<h1>Help</h1>", body)
        self.assertIn('id="profile-menu"', body)
        anon = Client().get("/application/help/view")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login/", anon["Location"])

    def test_template_comments_are_hidden_on_console_home_and_login(self):
        for client, path, comment in (
            (self.olive_c, "/", "Right cluster, fixed order"),
            (Client(), "/login/", "Agora is the suite's issuer"),
        ):
            with self.subTest(path=path):
                body = self.html(client, path)
                self.assertNotIn(comment, body)
                self.assertNotIn("{#", body)
                self.assertNotIn("#}", body)

    @override_settings(SUITE_APPS='[{"id": "moab", "origin": "https://moab.acme.jstem.io"}, {"id": "canopy", "origin": "https://canopy.acme.jstem.io"}]', SUITE_DEPLOYMENT="Acme")
    def test_adoption_comes_from_the_deployments_registry(self):
        body = self.html(self.olive_c, "/")
        self.assertIn('href="https://moab.acme.jstem.io/" data-app-switcher data-app-id="moab"', body)
        self.assertIn('class="app-tile-off" href="https://junglestem.com/bazaar/"', body)
        registry = Client().get("/.well-known/stemcell-suite.json").json()
        self.assertEqual((registry["schema"], registry["deployment"]), (1, "Acme"))
        self.assertEqual([a["id"] for a in registry["apps"]], ["agora", "moab", "canopy"])

    def test_the_suite_registry_is_public_and_always_lists_agora(self):
        response = Client().get("/.well-known/stemcell-suite.json")
        self.assertEqual((response.status_code, response["Cache-Control"]), (200, "public, max-age=300"))
        self.assertEqual(response.json()["apps"], [{"id": "agora", "name": "Agora", "path": "/"}])

    def test_the_theme_tokens_and_both_logo_variants_are_wired(self):
        body = Client().get("/no-such-page/").content.decode()  # the 404 page keeps the header; the sign-in card has none
        self.assertIn("core/img/junglestem-logo.png", body)
        self.assertIn("core/img/junglestem-logo-light.png", body)
        self.assertIn("core/vendor/htmx.min.js", body)
        self.assertIn("hx-headers", body)

    def test_the_icon_assets_and_the_favicon_ship(self):
        from django.contrib.staticfiles import finders

        for name in ("suite-agora.png", "suite-moab.svg", "suite-canopy.svg", "suite-bazaar.png", "favicon-32.png", "apple-touch-icon.png"):
            self.assertIsNotNone(finders.find(f"core/img/{name}"), name)

    def test_there_is_no_django_admin(self):
        for path in ("/admin/", "/admin/login/", "/django-admin/"):
            self.assertEqual(self.olive_c.get(path).status_code, 404, path)


class MySettingsShellTests(ConsoleBase):
    """My Settings and its Change password form are an accounts page drawn inside the console shell (#89): the left rail, the middle
    panel and the events panel all present, in that order, exactly as on a console page."""

    def assertInShell(self, body):
        rail, main, events = (body.find(marker) for marker in ('<aside class="sidebar"', '<main id="main"', 'id="rightbar"'))
        self.assertTrue(0 < rail < main < events, (rail, main, events))
        self.assertIn('<a href="/people/" class="sidebar-link" aria-label="People"', body)
        content = body[main:body.index("</main>")]
        self.assertIn("<h1>My Settings</h1>", content)
        self.assertIn("Change password", content)

    def test_both_routes_render_in_the_middle_panel_with_the_rail_intact(self):
        for path in ("/account/profile", "/account/password/"):
            self.assertInShell(self.html(self.olive_c, path))

    def test_a_failed_and_a_successful_change_stay_in_the_shell(self):
        self.assertInShell(self.olive_c.post("/account/password/", {"current": "wrong", "password": "x", "confirm": "y"}).content.decode())
        done = self.olive_c.post("/account/password/", {"current": PW, "password": "a-Better-Pass-2026!", "confirm": "a-Better-Pass-2026!"}).content.decode()
        self.assertIn("Password changed.", done)
        self.assertInShell(done)

    def test_a_member_with_no_console_sections_still_gets_the_rail_with_only_home(self):
        body = self.html(signed_in("wes@acme.example"), "/account/profile")
        self.assertIn('<aside class="sidebar"', body)
        self.assertIn('aria-label="Home"', body)
        self.assertNotIn('aria-label="People"', body)

    def test_the_rail_context_is_not_computed_for_other_pages(self):
        self.assertNotIn('<aside class="sidebar"', self.html(self.olive_c, "/application/help/view"))


class TenantScopeOnlyTests(ConsoleBase):
    def test_a_single_tenant_owner_lands_in_their_tenant_and_the_console_has_no_platform_scope(self):
        self.assertIn("Acme", self.html(self.olive_c, "/"))  # the overview is at the root: no redirect, no tenant in the path
        for path in ("/", "/people/"):
            self.assertNotIn(">Platform<", self.html(self.olive_c, path))
        for path in ("/platform/", "/platform/audit/"):
            self.assertEqual(self.olive_c.get(path).status_code, 404, path)  # not routed at all
        create_a_tenant = {"name": "Initech", "slug": "initech", "owner_name": "Peter", "owner_email": "peter@initech.example"}
        self.assertEqual(self.olive_c.post("/platform/", create_a_tenant).status_code, 404)
        self.assertIsNone(accounts.get_by_email("peter@initech.example"))

    def test_no_page_offers_to_create_a_tenant_or_read_across_tenants(self):
        for path in ("/", "/", "/people/", "/sites/", "/companies/", "/audit/"):
            body = self.html(self.olive_c, path) if path != "/" else self.olive_c.get(path, follow=True).content.decode()
            self.assertNotIn("Create a tenant", body, path)
            self.assertNotIn("all tenants", body.lower(), path)

    def test_owner_only_controls_are_absent_for_everyone_else(self):
        for client, expect in ((self.olive_c, True), (self.sid_c, False)):
            person = self.html(client, f"/people/{self.wes.pk}/")
            self.assertEqual("Deactivate account" in person, expect)
            self.assertEqual("Rename" in person, expect)
            sites = self.html(client, "/sites/")
            self.assertEqual("Add a site" in sites, expect)
            self.assertEqual(">Retire<" in sites, expect)

    def test_the_account_controls_are_absent_on_your_own_page_and_for_accounts_that_reach_beyond_the_tenant(self):
        w = self.w
        self.assertNotIn("Deactivate account", self.html(self.olive_c, f"/people/{w.olive.pk}/"))
        globex, gina, _ = w.second_tenant()
        access.invite_member(gina, globex, self.wes.email, "Wes")  # wes now reaches beyond Acme
        person = self.html(self.olive_c, f"/people/{self.wes.pk}/")
        self.assertNotIn("Deactivate account", person)
        self.assertNotIn("Rename", person)
        posted = self.olive_c.post(f"/people/{self.wes.pk}/account/", {"action": "deactivate"})
        self.assertEqual(posted.status_code, 400)
        self.assertIn("outside your tenant", posted.content.decode())
        self.wes.refresh_from_db()
        self.assertTrue(self.wes.is_active)

    def test_absent_means_absent_never_disabled_or_greyed(self):
        pages = {self.olive_c: ["/", "/people/", f"/people/{self.wes.pk}/", f"/people/{self.olive_id()}/", "/sites/", "/companies/", "/audit/"],
                 self.sid_c: ["/", "/people/", f"/people/{self.wes.pk}/", "/sites/", "/companies/"],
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
        self.assertIn(">People<", sid_home)
        self.assertNotIn(">Audit<", sid_home)  # no identity.view at the corporate node
        self.assertEqual(self.sid_c.get("/audit/").status_code, 404)
        stranger = signed_in(self.wes.email)
        wes_home = stranger.get("/")
        self.assertEqual(wes_home.status_code, 200)  # a member with no admin authority has nothing to administer
        self.assertNotIn("/people/", wes_home.content.decode())
        self.assertEqual(stranger.get("/people/").status_code, 404)

    def test_the_stacks_tenant_comes_from_the_deployment_and_another_tenant_is_not_reachable(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        gina_c = signed_in(gina.email)
        self.assertEqual(gina_c.get("/people/").status_code, 404)  # the stack's tenant is Acme (the oldest); Gina holds nothing there
        self.assertNotIn("Globex", self.html(self.olive_c, "/"))
        gwen = member(gina, globex, "gwen@globex.example")
        self.assertEqual(self.olive_c.get(f"/people/{gwen.pk}/").status_code, 404)  # not a member of Acme

    def test_a_stack_with_no_tenant_has_no_console(self):
        from unittest import mock
        with mock.patch("apps.tenancy.services.deployment_tenant", return_value=None):
            self.assertEqual(self.olive_c.get("/people/").status_code, 404)
            self.assertEqual(self.olive_c.get("/").status_code, 200)  # the plain "nothing to administer" page


class RootUrlTests(ConsoleBase):
    def test_pages_live_at_the_root_and_nothing_routes_a_tenant_prefix(self):
        from django.urls import reverse
        self.assertEqual(reverse("console:home"), "/")
        self.assertEqual(reverse("console:people"), "/people/")
        self.assertEqual(reverse("console:person", args=[self.wes.pk]), f"/people/{self.wes.pk}/")
        self.assertEqual(reverse("console:tenant_audit"), "/audit/")
        for name in ("home", "sites", "people", "tenant_audit"):
            self.assertFalse(reverse(f"console:{name}").startswith("/t/"), name)

    def test_rendered_pages_carry_no_tenant_prefixed_link(self):
        for path in ("/", "/people/", f"/people/{self.wes.pk}/", "/sites/", "/companies/", "/audit/"):
            self.assertNotIn("/t/", self.html(self.olive_c, path), path)

    def test_old_tenant_urls_redirect_to_the_same_path_without_the_prefix(self):
        for old, new in (("/t/acme/", "/"), ("/t/acme/people/", "/people/"), (f"/t/acme/people/{self.wes.pk}/", f"/people/{self.wes.pk}/"),
                         ("/t/whatever-slug/audit/", "/audit/"), ("/t/acme/people/?q=a&b=2", "/people/?q=a&b=2")):
            response = Client().get(old)
            self.assertEqual((response.status_code, response["Location"]), (301, new), old)
        followed = self.olive_c.get("/t/acme/people/", follow=True)
        self.assertEqual((followed.redirect_chain, followed.status_code), ([("/people/", 301)], 200))

    def test_a_stale_post_to_an_old_url_keeps_its_method(self):
        response = self.olive_c.post(f"/t/acme/people/{self.wes.pk}/account/", {"action": "deactivate"})
        self.assertEqual((response.status_code, response["Location"]), (308, f"/people/{self.wes.pk}/account/"))

    def test_the_old_url_redirect_is_never_an_open_redirect(self):
        for evil in ("/t/acme//evil.example/", "/t/acme///evil.example/x", "/t/acme/%2Fevil.example/", "/t/acme/\\evil.example/", "/t/acme/%5Cevil.example/"):
            location = Client().get(evil)["Location"]
            self.assertTrue(location.startswith("/") and not location.startswith("//") and not location.startswith("/\\"), (evil, location))


class PeopleAndGrantsTests(ConsoleBase):
    def grant(self, client, user, node, role, hx=True):
        return client.post(f"/people/{user.pk}/grants/add/", {"node": str(node.pk), "role": role}, **(HX if hx else {}))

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
        self.assertIn("flash error", body)
        self.assertIn("may not assign", body)
        self.assertEqual(access.grants_of_user(w.olive, self.wes, w.acme), [])

    def test_the_forms_only_offer_what_the_viewer_may_assign(self):
        body = self.html(self.sid_c, f"/people/{self.wes.pk}/")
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
        owner_body = self.html(self.olive_c, f"/people/{self.wes.pk}/")
        owner_roles = re.search(r'<select name="role".*?</select>', owner_body, re.S).group(0)
        self.assertIn("Tenant administrator", owner_roles)
        self.assertNotIn("Tenant owner", owner_roles)  # nobody grants the owner seat
        self.assertIn("Rights override", owner_roles)  # the granular overrides sit in their own group

    def test_the_role_choices_follow_the_chosen_node(self):
        w = self.w
        at_root = self.olive_c.get(f"/people/{self.wes.pk}/roles-for/", {"node": str(w.acme_root.pk)}).content.decode()
        at_site = self.olive_c.get(f"/people/{self.wes.pk}/roles-for/", {"node": str(w.north.pk)}).content.decode()
        self.assertIn("Tenant administrator", at_root)
        self.assertNotIn("Tenant administrator", at_site)  # the root only: administrators are global
        self.assertIn("Tenant site manager", at_site)
        self.assertEqual(self.sid_c.get(f"/people/{self.wes.pk}/roles-for/", {"node": str(w.south.pk)}).content.decode().strip(), "")
        self.assertEqual(self.olive_c.get(f"/people/{self.wes.pk}/roles-for/", {"node": "not-a-uuid"}).content.decode().strip(), "")

    def test_there_is_no_way_to_edit_your_own_access_in_the_ui_or_by_posting(self):
        w = self.w
        body = self.html(self.olive_c, f"/people/{w.olive.pk}/")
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
        sid_view = self.html(self.sid_c, f"/people/{self.wes.pk}/")
        self.assertEqual(sid_view.count("grants/revoke/"), 1 * 2)  # one form: action + hx-post, for North only
        self.assertIn("North", sid_view)
        self.assertNotIn("South", sid_view)  # outside sid's subtree: not even listed
        response = self.olive_c.post(f"/people/{self.wes.pk}/grants/revoke/", {"node": str(w.north.pk), "role": "agora.right_view"}, **HX)
        self.assertNotIn("<html", response.content.decode())
        self.assertEqual([(g.node_id, g.role) for g in access.grants_of_user(w.olive, self.wes, w.acme)], [(w.south.pk, "agora.right_view")])

    def test_posting_a_node_from_another_tenant_does_nothing(self):
        w = self.w
        globex, gina, groot = w.second_tenant()
        body = self.grant(self.olive_c, self.wes, groot, "agora.right_view").content.decode()
        self.assertIn("Choose a node", body)
        revoked = self.olive_c.post(f"/people/{self.wes.pk}/grants/revoke/", {"node": str(groot.pk), "role": "agora.right_view"}, **HX)
        self.assertIn("Unknown grant", revoked.content.decode())

    def test_invite_is_htmx_uniform_and_appears_in_the_list(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        known = self.olive_c.post("/people/invite/", {"name": "Gina", "email": gina.email}, **HX).content.decode()
        fresh = self.olive_c.post("/people/invite/", {"name": "New Person", "email": "newp@acme.example"}, **HX).content.decode()
        message = lambda b: re.search(r'role="status">(.*?)</p>', b).group(1)  # noqa: E731
        self.assertEqual(message(known), message(fresh))
        self.assertNotIn("<html", fresh)
        self.assertIn("newp@acme.example", fresh)

    def test_a_site_user_has_no_invite_form_and_posting_one_is_refused_but_a_site_manager_may_invite(self):
        w = self.w
        ula = member(w.olive, w.acme, "ula@acme.example", (w.north, "agora.site_user"))
        ula_c = signed_in(ula.email)
        self.assertEqual(ula_c.get("/people/").status_code, 404)
        body = ula_c.post("/people/invite/", {"name": "N", "email": "n@x.example"}, **HX).content.decode()
        self.assertIn("may not invite", body)
        self.assertIsNone(accounts.get_by_email("n@x.example"))
        self.assertIn("Invite someone", self.html(self.sid_c, "/people/"))
        self.sid_c.post("/people/invite/", {"name": "N", "email": "n@x.example"}, **HX)
        self.assertIsNotNone(accounts.get_by_email("n@x.example"))

    def test_removing_a_member_works_and_a_forbidden_one_explains_itself(self):
        w = self.w
        self.assertEqual(self.olive_c.post(f"/people/{self.wes.pk}/remove/").status_code, 302)
        self.assertFalse(accounts.has_active_membership(self.wes, w.acme))
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_admin"))  # a peer administrator: not theirs to remove
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        refused = signed_in(adam.email).post(f"/people/{co.pk}/remove/")
        self.assertEqual(refused.status_code, 400)
        self.assertTrue(accounts.has_active_membership(co, w.acme))

    def test_a_tenant_owner_deactivates_and_reactivates_an_account_from_the_console(self):
        url = f"/people/{self.wes.pk}/account/"
        self.assertEqual(self.olive_c.post(url, {"action": "deactivate"})["Location"], f"/people/{self.wes.pk}/")
        self.wes.refresh_from_db()
        self.assertFalse(self.wes.is_active)
        self.assertIn("account deactivated", self.html(self.olive_c, f"/people/{self.wes.pk}/"))
        self.assertIn("Reactivate account", self.html(self.olive_c, f"/people/{self.wes.pk}/"))
        self.olive_c.post(url, {"action": "reactivate"})
        self.wes.refresh_from_db()
        self.assertTrue(self.wes.is_active)
        self.assertEqual(self.olive_c.post(url, {"action": "rename", "name": "Former employee 3"}).status_code, 302)
        self.wes.refresh_from_db()
        self.assertEqual((self.wes.name, self.wes.is_active), ("Former employee 3", True))

    def test_a_site_administrator_cannot_deactivate_anyone(self):
        refused = self.sid_c.post(f"/people/{self.ann.pk}/account/", {"action": "deactivate"})
        self.assertEqual(refused.status_code, 400)
        self.ann.refresh_from_db()
        self.assertTrue(self.ann.is_active)

    def test_an_owner_cannot_deactivate_themselves_from_the_console(self):
        refused = self.olive_c.post(f"/people/{self.w.olive.pk}/account/", {"action": "deactivate"})
        self.assertEqual(refused.status_code, 400)
        self.assertIn("cannot change your own account", refused.content.decode())

    def test_every_post_needs_a_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = self.olive_c.cookies
        for path in (f"/people/{self.wes.pk}/grants/add/", "/people/invite/", f"/people/{self.wes.pk}/remove/"):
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
        page = self.html(c, "/sites/")
        self.assertIn("Add a customer site", page)
        self.assertIn("North", page)  # operating sites are still listed
        self.assertNotRegex(page, r'<select name="customer_company"')
        form = re.search(r'<form[^>]*action="/sites/customer/create/".*?</form>', page, re.S).group(0)
        self.assertNotIn('name="company"', form)  # no company dropdown, and no time zone, contacts or references: name and address only
        for absent in ("timezone", "contacts", "external_refs", "kind"):
            self.assertNotIn(f'name="{absent}"', form)
        before = set(tenancy.nodes_of(w.acme))
        self.assertEqual(c.post("/sites/customer/create/", self.ADDR).status_code, 302)
        self.assertEqual(set(tenancy.nodes_of(w.acme)), before)  # no org node
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        self.assertEqual((loc.kind, loc.node_id, loc.country, loc.timezone, loc.tenant_id), ("customer_site", None, "US", "UTC", w.acme.pk))
        page = self.html(c, "/sites/")
        self.assertIn("Ship-to 9", page)
        self.assertIn("Ship-to address, no org node", page)
        self.assertIn("ship-to", page)
        self.assertIn("Customer site", page)
        bad = c.post("/sites/customer/create/", {**self.ADDR, "name": "Bad", "country": "USA"})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Ensure this value has at most 2 characters", status_code=400)
        self.assertEqual(c.post("/sites/customer/create/", {**self.ADDR, "name": "", "city": ""}).status_code, 400)

    def test_the_owner_can_add_a_customer_site_and_a_viewer_can_only_see_it(self):
        w = self.w
        self.assertEqual(self.olive_c.post("/sites/customer/create/", self.ADDR).status_code, 302)
        viewer = member(w.olive, w.acme, "v@acme.example", (w.acme_root, "agora.right_view"))
        viewer_c = signed_in(viewer.email)
        page = self.html(viewer_c, "/sites/")
        self.assertIn("Ship-to 9", page)  # data.view at the root lists it
        self.assertNotIn("Add a customer site", page)  # data.create is absent: the control is not rendered
        self.assertNotIn(">Retire<", page)
        self.assertEqual(viewer_c.post("/sites/customer/create/", {**self.ADDR, "name": "Rogue"}).status_code, 400)  # and the service refuses it
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        self.assertEqual(viewer_c.post(f"/sites/{loc.pk}/retire/").status_code, 404)
        self.assertNotIn("Rogue", self.html(self.olive_c, "/sites/"))

    def test_a_site_manager_reads_customer_sites_through_their_tenant_wide_view_and_cannot_add_or_retire(self):
        self.assertEqual(self.olive_c.post("/sites/customer/create/", self.ADDR).status_code, 302)
        page = self.html(self.sid_c, "/sites/")  # the site manager role carries tenant-wide data.view, as it did for the old Locations page
        self.assertIn("Ship-to 9", page)
        self.assertNotIn("Add a customer site", page)
        self.assertNotIn(">Retire<", page)
        self.assertEqual(self.sid_c.post("/sites/customer/create/", self.ADDR).status_code, 400)
        loc = next(l for l in locations.list_locations(self.mgr, self.w.acme) if l.name == "Ship-to 9")
        self.assertEqual(self.sid_c.post(f"/sites/{loc.pk}/retire/").status_code, 404)

    def test_a_customer_site_is_retired_from_the_sites_page(self):
        w = self.w
        c = self.mgr_c
        c.post("/sites/customer/create/", self.ADDR)
        loc = next(l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9")
        self.assertIn(f'action="/sites/{loc.pk}/retire/"', self.html(c, "/sites/"))
        self.assertEqual(c.post(f"/sites/{loc.pk}/retire/").status_code, 302)
        self.assertEqual([l for l in locations.list_locations(self.mgr, w.acme) if l.name == "Ship-to 9"], [])
        self.assertIn("retired", self.html(c, "/sites/"))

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
        self.assertEqual(self.olive_c.post("/sites/create/", data).status_code, 302)
        self.assertIn("East", self.html(self.olive_c, "/sites/"))
        mgr = member(w.olive, w.acme, "m@acme.example", *testkit.crud(w.acme_root))
        mgr_c = signed_in(mgr.email)
        page = self.html(mgr_c, "/sites/")
        self.assertNotIn("(tenant company)", page)  # the tenant company is not in this person's Company list: shaping the org tree is the owner's
        self.assertEqual(mgr_c.post("/sites/create/", {**data, "name": "Rogue"}).status_code, 400)
        self.assertNotIn("Rogue", self.html(self.olive_c, "/sites/"))


class CompanyAndSiteLinkTests(ConsoleBase):
    """The owner's console direction on #48: a new site picks its company from the Company dropdown; the chain is user -> site -> company;
    the site timezone is a dropdown, not free text."""

    SITE = {"name": "Eagle Dock", "address_line1": "5 East Rd", "city": "Boise", "country": "US", "timezone": "America/Boise"}

    def test_a_site_is_linked_to_a_company_chosen_from_the_dropdown_and_a_client_site_needs_no_type(self):
        w = self.w
        self.assertEqual(self.olive_c.post("/companies/create/", {"name": "Eagle Foods"}).status_code, 302)
        company = next(n for n in tenancy.nodes_of(w.acme) if n.name == "Eagle Foods")
        page = self.html(self.olive_c, "/sites/")
        select = re.search(r'<select name="company".*?</select>', page, re.S).group(0)
        self.assertIn("Acme (tenant company)", select)
        self.assertIn("Eagle Foods", select)
        self.assertEqual(self.olive_c.post("/sites/create/", {**self.SITE, "company": str(company.pk)}).status_code, 302)
        dock = next(n for n in tenancy.nodes_of(w.acme) if n.name == "Eagle Dock")
        self.assertEqual((dock.parent_id, tenancy.node_class(dock)), (company.pk, "client_site"))
        self.assertEqual(locations.location_of_node(dock.pk).kind, "client_site")
        self.assertIn("Eagle Foods", self.html(self.olive_c, "/sites/"))  # the company shows beside its site

    def test_a_tenant_site_needs_its_type_and_a_made_up_company_is_refused(self):
        w = self.w
        bad = self.olive_c.post("/sites/create/", {**self.SITE, "name": "Plant", "company": str(w.acme_root.pk)})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Choose a production site or a facility", status_code=400)
        other = self.olive_c.post("/sites/create/", {**self.SITE, "name": "Plant", "company": str(w.north.pk)})  # a site is not a company
        self.assertEqual(other.status_code, 400)
        self.assertEqual([n.name for n in tenancy.nodes_of(w.acme) if n.name == "Plant"], [])

    def test_the_timezone_is_a_dropdown_of_zone_names_not_free_text(self):
        page = self.html(self.olive_c, "/sites/")
        select = re.search(r'<select name="timezone".*?</select>', page, re.S).group(0)
        for zone in ("America/Boise", "Europe/London", "UTC"):
            self.assertIn(f'value="{zone}"', select)
        self.assertNotRegex(page, r'<input[^>]*name="timezone"')
        bad = self.olive_c.post("/sites/create/", {**self.SITE, "name": "Zed", "company": str(self.w.acme_root.pk), "kind": "facility", "timezone": "Mars/Base"})
        self.assertEqual(bad.status_code, 400)

    def test_companies_have_their_own_section_and_the_sites_page_lists_only_sites(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        locations.create_client_site(w.olive, co, name="Eagle Dock", **testkit.ADDRESS)
        companies = self.html(self.olive_c, "/companies/")
        self.assertIn("Eagle Foods", companies)
        self.assertIn("Acme", companies)  # the tenant company heads the list
        self.assertIn("Add a client company", companies)
        self.assertNotIn("Eagle Dock", companies)
        sites = self.html(self.olive_c, "/sites/")
        self.assertIn("Eagle Dock", sites)
        self.assertNotIn("Add a client company", sites)
        self.assertNotRegex(sites, r"<td>Eagle Foods</td><td><span[^>]*>client</span></td><td></td>")  # a company is not a row of the sites table
        self.assertEqual(self.olive_c.post("/companies/create/", {"name": "Eagle Foods"}).status_code, 400)  # names are unique
        self.assertEqual(self.olive_c.post(f"/companies/{co.pk}/retire/").status_code, 302)
        self.assertIn("retired", self.html(self.olive_c, "/companies/"))

    def test_the_company_section_offers_create_and_retire_only_to_whoever_may_act(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        page = self.html(self.sid_c, "/companies/")  # a site administrator may read the list
        self.assertNotIn("Add a client company", page)
        self.assertNotIn(">Retire<", page)
        self.assertEqual(self.sid_c.post("/companies/create/", {"name": "Rogue Co"}).status_code, 400)
        self.assertEqual(self.sid_c.post(f"/companies/{co.pk}/retire/").status_code, 404)
        self.assertEqual(signed_in(self.wes.email).get("/companies/").status_code, 404)

    def test_the_rail_runs_home_people_sites_companies_then_audit_last(self):
        body = self.html(self.olive_c, "/")
        labels = re.findall(r'aria-label="([^"]+)"', body.split('aria-label="Primary"', 1)[1].split("</aside>", 1)[0])
        self.assertEqual([l for l in labels if l in ("Home", "People", "Sites", "Companies", "Audit")], ["Home", "People", "Sites", "Companies", "Audit"])
        self.assertEqual(labels[-1], "Audit")
        self.assertEqual(labels[:4], ["Home", "People", "Sites", "Companies"])
        self.assertNotIn("Locations", labels)  # Sites is the one surface for every location kind (#80)
        self.assertNotIn("/locations/", body)

    def test_a_clients_grant_row_names_the_company_its_site_sits_under(self):
        w = self.w
        co = locations.create_company(w.olive, w.acme, "Eagle Foods")
        dock = locations.create_client_site(w.olive, co, name="Eagle Dock", **testkit.ADDRESS)
        cy = member(w.olive, w.acme, "cy@eagle.example", (dock.node, "agora.client_site_user"))
        body = self.html(self.olive_c, f"/people/{cy.pk}/")
        self.assertIn("Eagle Dock", body)
        self.assertIn("Eagle Foods", body)
        self.assertIn("Client user: read-only", body)
        options = re.search(r'<select name="node".*?</select>', body, re.S).group(0)
        self.assertIn("Eagle Foods", options)  # the only places on offer are inside their own company
        for absent in ("North", "South", "Acme"):
            self.assertNotIn(absent, options)
