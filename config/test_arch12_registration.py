"""ARCH-12: local app registration is complete, honest, and routed.

Runs in the `contracts` CI job (no database needed). Rules, checked both ways:

1. Parity: every on-disk local app package (a directory under apps/ with apps.py) is in
   INSTALLED_APPS, and every installed local app exists on disk.
2. Routing: an app that ships a urls.py must be included in the root URLconf. Apps
   without urls.py are exempt.
3. Honest registration: app registration must not be gated on settings flags or on
   INSTALLED_APPS membership tricks. INSTALLED_APPS must be a literal list of strings
   and local apps (apps.*) may only appear in that literal, never added, removed, or
   filtered conditionally.
"""
import ast
import importlib
import importlib.util
from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver

LOCAL_PREFIX = "apps."
MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "__setitem__", "__delitem__"}


def _is_local(value) -> bool:
    return isinstance(value, str) and value.startswith(LOCAL_PREFIX)


def _mentions_name(node: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


def _local_strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and _is_local(n.value)]


def registration_problems(source: str, name: str = "INSTALLED_APPS") -> list[str]:
    """Static analysis of a settings module: how INSTALLED_APPS is built."""
    tree = ast.parse(source)
    problems: list[str] = []
    top_level_assigns = [
        n for n in tree.body
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
    ]
    if len(top_level_assigns) != 1:
        problems.append(f"{name} must be assigned exactly once at module level (found {len(top_level_assigns)}).")
    for assign in top_level_assigns:
        value = assign.value
        if not (isinstance(value, ast.List) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts)):
            problems.append(f"line {assign.lineno}: {name} must be a literal list of strings, not computed.")
    allowed = {id(a) for a in top_level_assigns}

    for node in ast.walk(tree):
        # Conditions that read INSTALLED_APPS or gate on it (membership tricks).
        if isinstance(node, (ast.If, ast.IfExp, ast.While)) and _mentions_name(node.test, name):
            problems.append(f"line {node.lineno}: control flow depends on {name} membership.")
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)) and _mentions_name(node, name):
            problems.append(f"line {node.lineno}: {name} is filtered or rebuilt by a comprehension.")
        if isinstance(node, ast.Delete) and _mentions_name(node, name):
            problems.append(f"line {node.lineno}: {name} is modified with del.")
        # Re-assignment or augmentation outside the single literal.
        if isinstance(node, ast.Assign) and id(node) not in allowed and any(_mentions_name(t, name) for t in node.targets):
            problems.append(f"line {node.lineno}: {name} is re-assigned or item-assigned after its definition.")
        if isinstance(node, ast.AugAssign) and _mentions_name(node.target, name):
            if _local_strings(node.value) or not isinstance(node.value, ast.List):
                problems.append(f"line {node.lineno}: local apps may not be added to {name} after its definition.")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and _mentions_name(node.func.value, name)
            and node.func.attr in MUTATORS
        ):
            if node.func.attr in {"remove", "pop", "clear", "__delitem__"} or _local_strings(node):
                problems.append(f"line {node.lineno}: {name}.{node.func.attr}() changes local app registration.")
    # Local apps added under a condition (any If/Try/For/While/With ancestor).
    for parent in ast.walk(tree):
        if isinstance(parent, (ast.If, ast.Try, ast.For, ast.While, ast.With)):
            for stmt in ast.walk(parent):
                touches = (
                    (isinstance(stmt, ast.AugAssign) and _mentions_name(stmt.target, name))
                    or (isinstance(stmt, ast.Call) and isinstance(stmt.func, ast.Attribute)
                        and _mentions_name(stmt.func.value, name) and stmt.func.attr in MUTATORS)
                    or (isinstance(stmt, ast.Assign) and id(stmt) not in allowed
                        and any(_mentions_name(t, name) for t in stmt.targets))
                )
                if touches and _local_strings(stmt):
                    problems.append(f"line {stmt.lineno}: local app registration is conditional.")
    return sorted(set(problems))


def disk_apps(base_dir: Path) -> set[str]:
    return {
        f"{LOCAL_PREFIX}{p.parent.name}"
        for p in (base_dir / "apps").glob("*/apps.py")
    }


def installed_local_apps() -> set[str]:
    return {cfg.name for cfg in django_apps.get_app_configs() if cfg.name.startswith(LOCAL_PREFIX)}


def routed_modules(urlconf) -> set[str]:
    """Dotted names of every URLconf module reachable from the root URLconf."""
    found: set[str] = set()

    def walk(patterns):
        for entry in patterns:
            if isinstance(entry, URLResolver):
                module = entry.urlconf_module
                found.add(getattr(module, "__name__", str(module)))
                walk(entry.url_patterns)
            elif isinstance(entry, URLPattern):
                continue

    root = importlib.import_module(urlconf) if isinstance(urlconf, str) else urlconf
    walk(root.urlpatterns)
    return found


class AppRegistrationParityTests(SimpleTestCase):
    def test_disk_and_installed_apps_match_both_ways(self):
        disk, installed = disk_apps(Path(settings.BASE_DIR)), installed_local_apps()
        self.assertFalse(disk - installed, f"On-disk apps missing from INSTALLED_APPS: {sorted(disk - installed)}")
        self.assertFalse(installed - disk, f"Installed apps missing on disk: {sorted(installed - disk)}")

    def test_apps_with_urls_py_are_included_in_root_urlconf(self):
        base = Path(settings.BASE_DIR)
        routed = routed_modules(settings.ROOT_URLCONF)
        unrouted = sorted(
            app for app in installed_local_apps()
            if (base / app.replace(".", "/") / "urls.py").exists() and f"{app}.urls" not in routed
        )
        self.assertFalse(unrouted, f"Installed apps with urls.py not included in {settings.ROOT_URLCONF}: {unrouted}")

    def test_registration_is_not_gated(self):
        spec = importlib.util.find_spec(settings.SETTINGS_MODULE)
        problems = registration_problems(Path(spec.origin).read_text())
        self.assertFalse(problems, "INSTALLED_APPS registration is not honest:\n  " + "\n  ".join(problems))


class RegistrationDetectorSelfTests(SimpleTestCase):
    """The gate detector itself must catch the tricks it exists for."""

    BASE = 'INSTALLED_APPS = ["django.contrib.auth", "apps.a"]\n'

    def test_literal_list_and_third_party_conditional_are_fine(self):
        self.assertEqual(registration_problems(self.BASE + 'if DEBUG:\n    INSTALLED_APPS += ["django_extensions"]\n'), [])

    def test_flag_gated_local_app_is_flagged(self):
        self.assertTrue(registration_problems(self.BASE + 'if FLAG:\n    INSTALLED_APPS += ["apps.b"]\n'))
        self.assertTrue(registration_problems(self.BASE + 'if FLAG:\n    INSTALLED_APPS.append("apps.b")\n'))

    def test_membership_tricks_are_flagged(self):
        self.assertTrue(registration_problems(self.BASE + 'if "apps.a" in INSTALLED_APPS:\n    X = 1\n'))
        self.assertTrue(registration_problems(self.BASE + 'INSTALLED_APPS.remove("apps.a")\n'))
        self.assertTrue(registration_problems('INSTALLED_APPS = [a for a in LIST if FLAG]\n'))
        self.assertTrue(registration_problems(self.BASE + 'INSTALLED_APPS = INSTALLED_APPS + ["apps.b"]\n'))
        self.assertTrue(registration_problems(self.BASE + 'INSTALLED_APPS += get_extra_apps()\n'))
