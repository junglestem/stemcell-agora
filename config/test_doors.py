from django.test import SimpleTestCase, modify_settings


class ClosedDoorTests(SimpleTestCase):
    def test_both_closed_doors_redirect_root_and_deep_links(self):
        for host, deep_link in (
            ("moab.junglestem.jstem.io", "/monitor/analytics/sources/documents/?q=a%2Fb&sort=asc"),
            ("canopy.junglestem.jstem.io", "/monitor/telemetry/gateways/42/?q=a%2Fb&sort=asc"),
        ):
            for path in ("/", deep_link):
                with self.subTest(host=host, path=path):
                    response = self.client.get(path, HTTP_HOST=host, secure=True)
                    self.assertRedirects(
                        response, f"https://agora.junglestem.jstem.io{path}",
                        status_code=301, fetch_redirect_response=False,
                    )

    @modify_settings(ALLOWED_HOSTS={"append": "agora.junglestem.jstem.io"})
    def test_agora_serves_normally(self):
        host = "agora.junglestem.jstem.io"
        response = self.client.get("/", HTTP_HOST=host, secure=True)
        self.assertRedirects(response, "/login/?next=/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/login/", HTTP_HOST=host, secure=True), "Sign in")
