"""Display names for the collector's frozen website slugs."""
import json
from dataclasses import dataclass
from pathlib import Path

CADENCE_SECONDS = 300
LEVELS = ("dns", "tls", "http", "app")


@dataclass(frozen=True)
class Site:
    slug: str
    name: str


SITES = tuple(Site(**row) for row in json.loads(Path(__file__).with_suffix(".json").read_text()))
