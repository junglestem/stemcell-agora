"""Kernel architecture rules that import-linter cannot express. Static (AST and settings only): runs in the `contracts` CI job with
no database.

1. No Django admin: not installed, not routed. One HTMX UI (apps.console) is the only management surface.
2. No identity boolean shortcuts: no is_platform_admin / is_staff / is_superuser anywhere. Platform authority is a platform
   tenant holding ordinary grants.
3. No licensing or entitlement machinery (owner ruling: billing lives outside the app): no such models, fields or catalog entries.
4. One policy path: the policy-free write primitives of accounts and tenancy are called only from the modules that sit behind
   the policy path (apps.access.services, apps.locations.services for its site nodes, and the bootstrap command).
5. No deletes: no model of the kernel defines a delete path in a service (rows are deactivated or archived; the database also
   refuses DELETE, see the migrations).
6. The custom user model is created by accounts' first migration.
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
BOOTSTRAP = "apps/access/management/commands/bootstrap_platform.py"
LOCATIONS = "apps/locations/services.py"
PRIMITIVES = {
    "accounts": {fn: {ACCESS, BOOTSTRAP} for fn in ("create_user", "set_active", "rename", "add_membership", "end_membership", "set_password")},
    "tenancy": {
        "create_tenant": {ACCESS, BOOTSTRAP},
        "set_tenant_active": {ACCESS},
        "create_site_node": {LOCATIONS},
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
        OAuth tokens and authorization grants on deactivation, and login-throttle rows."""
        sanctioned = {"apps/core/throttle.py": 2, "apps/access/services.py": 1, "apps/oidc/services.py": 2}
        seen = {}
        for rel, tree in local_sources():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "delete":
                    seen[rel] = seen.get(rel, 0) + 1
        self.assertEqual(seen, sanctioned)
