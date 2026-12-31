import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from apps.moab.components import descriptors
from config.testkit import World


class ComponentHelpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["slug"])
        cls.owner = world.olive

    def test_guide_links_to_signed_in_library_with_every_component(self):
        url = reverse("component_library")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("core:wiki_index")), f'href="{url}"')

        response = self.client.get(url)
        names = {path.stem for path in descriptors.DESCRIPTOR_DIR.glob("[!_]*.json")}
        self.assertContains(response, f"{len(names)} OpenUI components")
        shown = [item["name"] for item in response.context["components"]]
        self.assertEqual(shown, sorted(names, key=str.casefold))
        for name in names:
            self.assertContains(response, f"<h2>{name}</h2>")

    def test_descriptor_added_to_fixture_registry_appears_on_next_request(self):
        self.client.force_login(self.owner)
        url = reverse("component_library")
        with TemporaryDirectory() as directory:
            registry = shutil.copytree(descriptors.DESCRIPTOR_DIR, f"{directory}/descriptors")
            registry = Path(registry)
            with patch.object(descriptors, "DESCRIPTOR_DIR", registry):
                self.assertNotContains(self.client.get(url), "FixtureNote")
                fixture = json.loads((registry / "NoteCard.json").read_text())
                fixture.update(name="FixtureNote", summary="A fixture-only component summary.")
                (registry / "FixtureNote.json").write_text(json.dumps(fixture))
                with patch.object(descriptors, "COMPONENTS", (*descriptors.COMPONENTS, "FixtureNote")):
                    response = self.client.get(url)
                self.assertContains(response, "<h2>FixtureNote</h2>")
                self.assertContains(response, fixture["summary"])
