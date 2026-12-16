"""The monitored sites (public websites). All are devops-domain and public: their up/down state is not sensitive."""
from dataclasses import dataclass

SOURCE = "adapter_health"
CADENCE_SECONDS = 300  # declared per signal; owner ruling 2026-12-03: five minutes on all websites
RETENTION_DAYS = 30  # staging history (HealthObservation); chart points keep 90 days of raw rows (telemetry.RAW_RETENTION_DAYS)
LEVELS = ("dns", "tls", "http", "app")  # stack order, lowest first


@dataclass(frozen=True)
class Site:
    slug: str
    name: str
    url: str
    aliases: tuple[str, ...] = ()

    @property
    def host(self) -> str:
        return self.url.split("//", 1)[1].split("/", 1)[0]

    def key(self, level: str, signal: str) -> str:
        return f"devops.{self.slug}.{level}.{signal}"


SITES = (
    Site("junglestem-com", "junglestem.com", "https://junglestem.com", aliases=("main site",)),
    Site("peachcounty-gov", "peachcounty.gov", "https://peachcounty.gov"),
    Site("fvmethodist-org", "fvmethodist.org", "https://fvmethodist.org"),
    Site("prism-jstem-io", "prism.jstem.io", "https://prism.jstem.io"),
    Site("gacooling-com", "gacooling.com", "https://www.gacooling.com/"),  # Georgia Cooling, legacy client site on Wix
    Site("appalachian-ministry-com", "appalachian-ministry.com", "https://www.appalachian-ministry.com/"),  # Appalachian Mountain Ministry, legacy client site on Wix
)

# (level, signal, kind, description template)
LEVEL_ENDPOINTS = (
    ("dns", "resolve", "health.level", "DNS level of {name}: does the hostname resolve, and how fast."),
    ("tls", "handshake", "health.level", "TLS level of {name}: does the TLS handshake complete with a valid, unexpired certificate."),
    ("http", "status", "health.level", "HTTP level of {name}: does the site answer, with what status and latency."),
    ("app", "body", "health.level", "Application level of {name}: does the response body look like a real web page."),
)


def by_slug(slug: str) -> Site | None:
    return next((s for s in SITES if s.slug == slug), None)
