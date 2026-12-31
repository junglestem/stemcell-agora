"""Read provenance from the checked-in standalone Floorplan export."""

import json
from functools import cache
from pathlib import Path

FLOORPLAN_EXPORT = Path(__file__).with_name("artifacts") / "floorplan.html"


@cache
def floorplan_provenance():
    graph_script = FLOORPLAN_EXPORT.read_text(encoding="utf-8").split(
        "<script>window.FLOORPLAN = ", 1
    )[1]
    graph, _ = json.JSONDecoder().raw_decode(graph_script)
    meta = graph["meta"]
    return {"generated_at": meta["generatedAt"], "commit": meta["repos"][0]["head"]}
