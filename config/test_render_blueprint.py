"""render.yaml stub invariants: the resources it declares, one region, no previews, no credential value, no module flag.
Text-level checks (no YAML dependency in the app). Full schema validation is `tools/render/validate_blueprint.py`."""
import re
from pathlib import Path

from django.test import SimpleTestCase

TEXT = (Path(__file__).resolve().parent.parent / "render.yaml").read_text()
CODE = "\n".join(line.split("#", 1)[0].rstrip() for line in TEXT.splitlines())  # comments stripped


class RenderBlueprintStubTests(SimpleTestCase):
    def test_the_file_says_it_is_a_stub(self):
        self.assertIn("*** STUB ***", TEXT)

    def test_the_expected_resources_exist(self):
        self.assertEqual(re.findall(r"^  - type: (\w+)", CODE, re.M), ["web"])
        self.assertEqual(re.findall(r"^  - name: (agora-\S+)", CODE, re.M), ["agora-shared", "agora-db"])
        self.assertIn('postgresMajorVersion: "16"', CODE)  # the version CI runs against
        self.assertIn("ipAllowList: []", CODE)  # private network only
        self.assertNotRegex(CODE.lower(), r"type: (worker|cron|keyvalue)|redis")

    def test_web_serves_core_and_checks_health(self):
        self.assertIn("startCommand: gunicorn config.wsgi:application --bind 0.0.0.0:$PORT", CODE)
        self.assertIn("healthCheckPath: /healthz", CODE)
        self.assertIn("autoDeployTrigger: checksPass", CODE)
        self.assertRegex(CODE, r"- key: DATABASE_URL\n\s+fromDatabase:\n\s+name: agora-db\n\s+property: connectionString")

    def test_one_region_and_no_previews(self):
        self.assertEqual(set(re.findall(r"^\s+region: (\S+)", CODE, re.M)), {"ohio"})
        self.assertNotRegex(CODE, r"(?m)^\s*previews:")

    def test_no_credential_values_and_no_module_flags(self):
        self.assertNotIn("postgres://", CODE)
        self.assertNotRegex(CODE, r"(sk-|ghp_|github_pat_|gho_)")
        self.assertIn("generateValue: true", CODE)
        literals = dict(re.findall(r"- key: (\w+)\n\s+value: (.+)", CODE))
        self.assertEqual(literals, {"DJANGO_DEBUG": '"false"', "PYTHON_VERSION": '"3.12.12"'})
        self.assertNotRegex(CODE.lower(), r"admin_password|default_admin|install(ed)?_apps|enable_[a-z_]*module")
