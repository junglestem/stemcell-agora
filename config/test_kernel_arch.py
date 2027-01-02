"""Kernel architecture rules that import-linter cannot express. Static (AST and settings only): runs in the `contracts` CI job with
no database.

1. No Django admin: not installed, not routed. One HTMX UI (apps.console) is the only management surface.
2. No identity boolean shortcuts: no is_staff / is_superuser / is_admin anywhere. Authority is ordinary grants.
3. No licensing or entitlement machinery (owner ruling: billing lives outside the app): no such models, fields or catalog entries.
4. One policy path: the policy-free write primitives of accounts and tenancy are called only from the modules that sit behind
   the policy path (apps.access.services, apps.locations.services for its site nodes, and the bootstrap command).
5. No deletes: no model of the kernel defines a delete path in a service (rows are deactivated or archived; the database also
   refuses DELETE, see the migrations).
6. The custom user model is created by accounts' first migration.
7. No platform layer (issue #21): the tenant owner is the top in-app authority. Nothing in the catalog, models, routes, templates,
   commands or source names a platform role, permission, tenant, reach or scope, and tenant provisioning is reachable only from
   the deploy-time command.
"""
import ast
import re
from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver, get_resolver

ROOT = Path(settings.BASE_DIR) if hasattr(settings, "BASE_DIR") else Path(__file__).resolve().parent.parent
APPS_DIR = ROOT / "apps"

FORBIDDEN_FIELDS = {"is_platform_admin", "is_staff", "is_superuser", "is_admin"}
LICENSING_WORDS = re.compile(r"licen[sc]|entitle|subscription|billing|invoice|seat_?count|plan_?tier", re.I)

# (owning app, function) -> modules that may call it, relative to the repo root
ACCESS = "apps/access/services.py"
BOOTSTRAP = "apps/access/management/commands/bootstrap_tenant.py"
RESTORE = "apps/access/management/commands/restore_sole_tenant.py"
LOCATIONS = "apps/locations/services.py"
PRIMITIVES = {
    "accounts": {fn: {ACCESS} for fn in ("create_user", "set_active", "rename", "add_membership", "end_membership", "set_password")},
    # Deploy-time provisioning has no actor, so only the command may call it: no service, view or other app.
    # restore_sole_tenant (issue #32) is the one-off repair of a sole tenant the original platform-layer migration retired: also actor-less.
    "access": {"provision_tenant": {BOOTSTRAP}, "bootstrap_tenant": {BOOTSTRAP}, "restore_sole_tenant": {RESTORE}},
    "tenancy": {
        "create_tenant": {ACCESS},
        "set_tenant_active": {ACCESS},  # only access's actor-less restore_sole_tenant: a tenant is never retired or revived by a user
        "set_tenant_slug": {ACCESS},  # likewise (renames the reserved slug of the restored sole tenant)
        "create_site_node": {LOCATIONS},
        "create_company_node": {LOCATIONS},
        "retire_company_node": {LOCATIONS},
        "rename_node": {LOCATIONS},
        "set_node_active": {LOCATIONS},
    },
}
# accounts' own login/reset flows set a password by the user's own proof (a signed reset link): the one sanctioned exception.
OWN_APP_CALLERS = {"accounts": {"apps/accounts/views.py", "apps/accounts/forms.py"}}


def local_sources(include_tests: bool = False):
    for path in sorted(APPS_DIR.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if "/migrations/" in rel:
            continue
        if not include_tests and ("/tests/" in rel or rel.endswith("/tests.py")):
            continue
        yield rel, ast.parse(path.read_text(), filename=rel)


def primitive_calls(tree: ast.AST):
    """(app, function, lineno) for every call of a policy-free primitive, via a services-module alias or a from-import."""
    aliases, direct = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split(".")
            if len(parts) == 2 and parts[0] == "apps":  # from apps.tenancy import services as tenancy
                for a in node.names:
                    if a.name == "services":
                        aliases[a.asname or a.name] = parts[1]
            if len(parts) == 3 and parts[0] == "apps" and parts[2] == "services":  # from apps.tenancy.services import create_tenant
                for a in node.names:
                    direct[a.asname or a.name] = (parts[1], a.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in aliases:
                yield aliases[f.value.id], f.attr, node.lineno
            elif isinstance(f, ast.Name) and f.id in direct:
                yield direct[f.id][0], direct[f.id][1], node.lineno


class NoAdminTests(SimpleTestCase):
    def test_the_django_admin_is_not_installed(self):
        self.assertNotIn("django.contrib.admin", settings.INSTALLED_APPS)
        self.assertFalse([a for a in settings.INSTALLED_APPS if "admin" in a.split(".")[-1] and not a.startswith("apps.")])

    def test_nothing_is_routed_to_an_admin_site(self):
        def walk(patterns, prefix=""):
            for p in patterns:
                text = prefix + str(p.pattern)
                if isinstance(p, URLResolver):
                    yield from walk(p.url_patterns, text)
                elif isinstance(p, URLPattern):
                    yield text, p

        for route, pattern in walk(get_resolver().url_patterns):
            self.assertFalse(route.startswith("admin"), route)
            self.assertNotIn("django.contrib.admin", getattr(pattern.callback, "__module__", ""), route)

    def test_dot_management_ui_is_not_mounted(self):
        # DOT's application/token management views are a second identity write path: only protocol endpoints are routed.
        routes = {str(p.pattern) for p in get_resolver().url_patterns}
        flat = " ".join(routes)
        for banned in ("applications/", "authorized_tokens/"):
            self.assertNotIn(banned, flat)


class NoShortcutTests(SimpleTestCase):
    def test_no_model_carries_an_admin_flag(self):
        for model in django_apps.get_models():
            names = {f.name for f in model._meta.get_fields()}
            self.assertFalse(names & FORBIDDEN_FIELDS, f"{model.__module__}.{model.__name__}: {names & FORBIDDEN_FIELDS}")

    def test_the_user_model_is_not_a_permissions_mixin(self):
        from django.contrib.auth.models import PermissionsMixin

        user = django_apps.get_model(settings.AUTH_USER_MODEL)
        self.assertFalse(issubclass(user, PermissionsMixin))
        self.assertEqual(user._meta.label, "accounts.User")

    def test_no_source_names_an_admin_flag(self):
        for rel, tree in local_sources():
            for node in ast.walk(tree):
                name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
                self.assertNotIn(name, FORBIDDEN_FIELDS, f"{rel}:{getattr(node, 'lineno', '?')}")

    def test_the_accounts_first_migration_creates_the_user_model(self):
        source = (APPS_DIR / "accounts/migrations/0001_initial.py").read_text()
        self.assertRegex(source, r"CreateModel\(\s*name=['\"]User['\"]")
        self.assertNotIn("is_superuser", source)


class NoLicensingTests(SimpleTestCase):
    def test_no_model_or_field_is_about_licensing_or_billing(self):
        for model in django_apps.get_models():
            if not model.__module__.startswith("apps."):
                continue
            for name in [model.__name__] + [f.name for f in model._meta.get_fields()]:
                self.assertIsNone(LICENSING_WORDS.search(name), f"{model.__module__}.{model.__name__}.{name}")

    def test_the_role_catalog_has_no_entitlements(self):
        text = (APPS_DIR / "access/catalog.toml").read_text()
        # comments may explain the ruling; entries may not use the vocabulary
        body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertIsNone(LICENSING_WORDS.search(body))


class PolicyPathTests(SimpleTestCase):
    def test_policy_free_primitives_are_called_only_from_behind_the_policy_path(self):
        problems = []
        for rel, tree in local_sources():
            own_app = rel.split("/")[1]
            for app, fn, line in primitive_calls(tree):
                allowed = PRIMITIVES.get(app, {}).get(fn)
                if allowed is None or app == own_app and rel.startswith(f"apps/{app}/services.py"):
                    continue
                if rel in allowed or (app == own_app and rel in OWN_APP_CALLERS.get(app, ())):
                    continue
                problems.append(f"{rel}:{line} calls {app}.{fn}")
        self.assertEqual(problems, [], "write through apps.access.services (the single policy path), not around it")

    def test_the_scan_catches_a_violation(self):
        tree = ast.parse("from apps.tenancy import services as t\nfrom apps.accounts.services import set_active as sa\nt.create_tenant('x')\nsa(1, False)\n")
        self.assertEqual(sorted((a, f) for a, f, _ in primitive_calls(tree)), [("accounts", "set_active"), ("tenancy", "create_tenant")])

    def test_nothing_deletes_identity_rows(self):
        """Users, memberships, tenants, nodes and locations are deactivated or archived, never deleted (the database refuses it too).
        The only `.delete()` calls are on credentials and bookkeeping: a revoked grant row (the audit entry keeps the history),
        OAuth tokens and authorization grants on deactivation, login-throttle rows, a quantity pattern row (apps.units: application configuration, audited;
        units and containers are retired, never deleted), an unreferenced Canopy gateway explicitly deleted through the registry,
        and audited deletions of Smart Board policy revisions after the permanent original. Moab also deletes cleared or expired
        board state, owner-deleted document uploads and their staged tables, and the previous generated leaderboard standings.
        Withdrawing an answer vote keeps the row, with an empty vote, so the export still has the trail.
        Audited dashboard template deletions remove either the entire template or a single revision after the original.
        The owner can remove the one generated logo theme and its saved logo file; those rows are not identity records.
        A logo with no usable color drops that theme and keeps the file.
        Intake removes expired rate-limit hits, withdrawn department, integration, and question selections,
        and workflow document rows containing the files removed through the intake's resume link.
        The admin log's 12-month trim is a SQL DELETE in logs.services, not an ORM `.delete()`; the database trigger still
        refuses to delete a log entry any younger."""
        sanctioned = {
            "apps/core/services.py": 3,
            "apps/core/throttle.py": 2,
            "apps/access/services.py": 1,
            "apps/oidc/services.py": 2,
            "apps/units/services.py": 1,
            "apps/tenancy/services.py": 1,
            "apps/canopy/services.py": 1,
            "apps/intake/services.py": 9,  # Includes permanent deletion of archived intakes.
            "apps/moab/boards/services.py": 2,
            "apps/moab/documents/services.py": 1,
            "apps/moab/document_views.py": 1,
            "apps/moab/query_views.py": 1,
            "apps/moab/dashboard_templates.py": 2,
        }
        seen = {}
        for rel, tree in local_sources():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "delete":
                    seen[rel] = seen.get(rel, 0) + 1
        self.assertEqual(seen, sanctioned)


# --- no platform layer (issue #21) -------------------------------------------------------------------------------------------
# The owner's ruling: with one suite instance per client and first-owner provisioning at bootstrap, there is no in-app platform layer.
# These tests assert the ABSENCE of every piece that used to implement one, so it cannot quietly come back.
PLATFORM_WORD = re.compile(r"platform", re.I)
REMOVED_IDENTIFIERS = {
    "is_platform", "platform_tenant", "platform_permissions", "platform_roles", "platform_required", "platform_home", "platform_audit",
    "reach_all", "PLATFORM", "PLATFORM_ADMIN", "bootstrap_platform", "create_tenant_as", "set_tenant_active_as", "_actor_tenant",
}
CATALOG_FILE = APPS_DIR / "access/catalog.toml"
# The one place that may name a removed identifier: the upgrade test rebuilds the OLD schema (the `is_platform` column) to prove the
# migration retires a legacy platform tenant. Everything else, tests included, must stay clean.
IDENTIFIER_ALLOWLIST = {"apps/access/tests/test_upgrade.py"}


class NoPlatformLayerTests(SimpleTestCase):
    def catalog(self):
        from apps.access import catalog as cat

        return cat.load()

    def test_the_catalog_has_no_platform_role_permission_scope_or_reach(self):
        catalog = self.catalog()
        for key, role in catalog.roles.items():
            self.assertIsNone(PLATFORM_WORD.search(key), key)
            for permission in role.permissions:
                self.assertIsNone(PLATFORM_WORD.search(permission), f"{key}: {permission}")
            self.assertEqual({f for f in vars(role)} & {"scope", "reach", "reach_all"}, set(), key)
        for removed in ("agora.platform_admin", "agora.platform_support"):
            self.assertIsNone(catalog.role(removed))
        self.assertEqual(set(catalog.modules), {"agora", "moab", "canopy"})
        body = "\n".join(line for line in CATALOG_FILE.read_text().splitlines() if not line.lstrip().startswith("#"))
        self.assertIsNone(PLATFORM_WORD.search(body))
        self.assertNotRegex(body, r"(?m)^\s*(scope|reach)\s*=")

    def test_a_catalog_that_reintroduces_scope_or_reach_is_refused(self):
        from apps.access import catalog as cat

        text = CATALOG_FILE.read_text()
        for field in ('scope = "platform"', 'reach = "all"'):
            with self.assertRaises(cat.CatalogError, msg=field):
                cat.parse(text.replace('label = "Tenant owner"', f'label = "Tenant owner"\n{field}', 1))

    def test_the_top_in_app_authority_is_the_tenant_owner_and_holds_the_account_lifecycle_alone(self):
        catalog = self.catalog()
        # The only roles allowed to deactivate accounts or shape the org tree: the tenant owner, and nobody else.
        for permission in ("identity.accounts.manage", "identity.sites.manage"):
            self.assertEqual({k for k, r in catalog.roles.items() if permission in r.permissions}, {"agora.tenant_owner"}, permission)
        # No role may be granted that the tenant owner cannot grant: nothing sits above the owner.
        owner = catalog.roles["agora.tenant_owner"]
        for key, role in catalog.roles.items():
            self.assertLessEqual(role.can_grant, owner.can_grant | {"agora.tenant_owner"}, key)

    def test_no_model_has_a_platform_field_and_no_model_is_a_platform_model(self):
        for model in django_apps.get_models():
            if model.__module__.startswith("apps."):
                self.assertIsNone(PLATFORM_WORD.search(model.__name__), model.__name__)
                for field in model._meta.get_fields():
                    self.assertIsNone(PLATFORM_WORD.search(field.name), f"{model.__name__}.{field.name}")
                for constraint in model._meta.constraints:
                    self.assertIsNone(PLATFORM_WORD.search(constraint.name), constraint.name)

    def test_no_route_serves_a_platform_scope(self):
        def routes(patterns, prefix=""):
            for p in patterns:
                text = prefix + str(p.pattern)
                if isinstance(p, URLResolver):
                    yield from routes(p.url_patterns, text)
                elif isinstance(p, URLPattern):
                    yield text, p.name or ""

        for route, name in routes(get_resolver().url_patterns):
            self.assertIsNone(PLATFORM_WORD.search(route), route)
            self.assertIsNone(PLATFORM_WORD.search(name), name)

    def test_no_template_command_or_source_file_is_named_for_the_platform(self):
        for path in APPS_DIR.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and "/migrations/" not in path.as_posix():
                self.assertIsNone(PLATFORM_WORD.search(path.name), path.as_posix())

    def test_no_source_names_a_removed_platform_identifier(self):
        for rel, tree in local_sources(include_tests=True):
            if rel in IDENTIFIER_ALLOWLIST:
                continue
            for node in ast.walk(tree):
                names = {node.attr} if isinstance(node, ast.Attribute) else {node.id} if isinstance(node, ast.Name) else \
                    {node.name} if isinstance(node, (ast.FunctionDef, ast.ClassDef)) else {k.arg for k in node.keywords} if isinstance(node, ast.Call) else set()
                self.assertFalse(names & REMOVED_IDENTIFIERS, f"{rel}:{getattr(node, 'lineno', '?')}: {names & REMOVED_IDENTIFIERS}")

    def test_no_template_names_a_platform_scope_or_permission(self):
        for path in (APPS_DIR / "console/templates").rglob("*.html"):
            self.assertIsNone(PLATFORM_WORD.search(path.read_text()), path.as_posix())

    def test_no_service_authorizes_on_a_platform_permission(self):
        """Permission strings are data in the catalog; a call that names one in code would be a ghost of the removed layer."""
        for rel, tree in local_sources(include_tests=True):
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.match(r"platform\.", node.value):
                    self.fail(f"{rel}:{node.lineno}: {node.value!r}")

    def test_tenant_provisioning_is_reachable_only_from_the_deploy_time_command(self):
        """The one actor-less write: nothing in the web UI or any service may create a tenant or an owner. (The PRIMITIVES table in
        the policy-path test enforces the callers; this asserts the table says so and that the web layer exposes no such route.)"""
        self.assertEqual(PRIMITIVES["access"], {"provision_tenant": {BOOTSTRAP}, "bootstrap_tenant": {BOOTSTRAP}, "restore_sole_tenant": {RESTORE}})
        self.assertEqual(PRIMITIVES["tenancy"]["create_tenant"], {ACCESS})
        self.assertTrue((ROOT / BOOTSTRAP).exists())
        self.assertTrue((ROOT / RESTORE).exists())
        self.assertFalse((APPS_DIR / "access/management/commands/bootstrap_platform.py").exists())
        for rel, tree in local_sources():
            if rel.startswith("apps/console/"):
                for app, fn, line in primitive_calls(tree):
                    self.assertNotIn(fn, {"provision_tenant", "bootstrap_tenant", "create_tenant", "restore_sole_tenant"}, f"{rel}:{line}")

    def test_the_detector_catches_a_reintroduced_identifier(self):
        tree = ast.parse("def platform_home(request):\n    return access.platform_permissions(request.user)\n")
        hits = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertEqual(hits & REMOVED_IDENTIFIERS, {"platform_home", "platform_permissions"})
