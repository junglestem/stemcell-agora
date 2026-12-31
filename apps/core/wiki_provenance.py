"""Read the checked-in Wiki source stamps. Refresh with tools/refresh_wiki_provenance.py."""

import json
from functools import cache
from pathlib import Path

WIKI_PROVENANCE = Path(__file__).with_name("artifacts") / "wiki_provenance.json"


@cache
def wiki_provenance():
    try:
        return json.loads(WIKI_PROVENANCE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def wiki_stamp(section):
    return wiki_provenance().get("sections", {}).get(section)
