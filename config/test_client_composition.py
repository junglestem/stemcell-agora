"""Client deployments omit the intake app. jungleSTEM's settings list stays the one Django holds."""
from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver


def _paths(patterns):
    found = []
    for entry in patterns:
        if isinstance(entry, URLResolver):
            found.extend(_paths(entry.url_patterns))
        elif isinstance(entry, URLPattern):
            found.append(str(entry.pattern))
    return found


class ClientCompositionTests(SimpleTestCase):
    def test_client_settings_drop_intake_without_touching_the_jungle_list(self):
        from django.conf import settings as live

        from config import settings as cfg

        before = cfg.INSTALLED_APPS
        import config.client_settings as client
        import config.client_shell_urls
        import config.shell_urls

        self.assertIs(cfg.INSTALLED_APPS, before)
        self.assertIs(live.INSTALLED_APPS, before)
        self.assertIn("apps.intake", cfg.INSTALLED_APPS)
        self.assertNotIn("apps.intake", client.INSTALLED_APPS)
        self.assertIsNot(client.INSTALLED_APPS, cfg.INSTALLED_APPS)
        self.assertEqual(client.ROOT_URLCONF, "config.client_urls")
        self.assertTrue(any("client-intake" in item for item in _paths(config.shell_urls.urlpatterns)))
        self.assertFalse(any("client-intake" in item for item in _paths(config.client_shell_urls.urlpatterns)))
