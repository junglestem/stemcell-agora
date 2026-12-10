"""The Graph boundary (stemcell-agora #62): Microsoft Graph code and secrets live in `relay/` and nowhere else.

Agora's web and worker code submits by SMTP (apps.outbox, Django's SMTP backend); nothing under `apps/` or `config/` may talk Graph,
import MSAL, or read GRAPH_EMAIL_*. A text scan, because an import contract cannot see an HTTP URL or an environment name."""
import re
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = re.compile(r"graph\.microsoft\.com|login\.microsoftonline\.com|GRAPH_EMAIL|\bmsal\b|sendMail", re.I)
# These two assert the boundary itself, so they have to name what is forbidden (the Blueprint test names the env variables).
EXEMPT = {Path(__file__).resolve(), (ROOT / "config" / "test_render_blueprint.py").resolve()}


class GraphStaysInTheRelayTests(SimpleTestCase):
    def test_no_graph_code_or_secret_name_in_apps_or_config(self):
        offenders = []
        for folder in ("apps", "config"):
            for path in (ROOT / folder).rglob("*.py"):
                if path.resolve() not in EXEMPT and FORBIDDEN.search(path.read_text()):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_the_relay_is_the_one_place_that_has_it(self):
        self.assertTrue((ROOT / "relay" / "mailbox.py").exists())
        self.assertRegex((ROOT / "relay" / "mailbox.py").read_text(), r"graph\.microsoft\.com")
