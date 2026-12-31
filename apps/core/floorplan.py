"""Read the standalone Floorplan export, written only by the Floorplan app.

Run `python tools/refresh_wiki_provenance.py` to verify this export's embedded
graph fingerprint and refresh the Wiki provenance record from Git history.
"""

import json
from functools import cache
from pathlib import Path

FLOORPLAN_EXPORT = Path(__file__).with_name("artifacts") / "floorplan.html"
GRAPH_PREFIX = b"window.FLOORPLAN = "


def floorplan_graph_script(html: bytes) -> bytes:
    return GRAPH_PREFIX + html.split(b"<script>" + GRAPH_PREFIX, 1)[1].split(b"</script>", 1)[0]


@cache
def floorplan_provenance():
    script = floorplan_graph_script(FLOORPLAN_EXPORT.read_bytes())
    graph, _ = json.JSONDecoder().raw_decode(script[len(GRAPH_PREFIX):].decode("utf-8"))
    meta = graph["meta"]
    return {"generated_at": meta["generatedAt"], "commit": meta["repos"][0]["head"]}
