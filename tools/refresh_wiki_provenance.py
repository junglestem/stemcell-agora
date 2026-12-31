#!/usr/bin/env python3
"""Refresh Wiki provenance from a full Git checkout and the existing Floorplan export."""

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.core.floorplan import FLOORPLAN_EXPORT, floorplan_graph_script, floorplan_provenance
from apps.core.wiki_provenance import WIKI_PROVENANCE

INTEGRATION_GUIDES = (
    "apps/core/guides.py",
    "apps/core/views.py",
    "apps/moab/integrations/",
    "apps/moab/read_models/staged.py",
    "apps/moab/read_models/websites.py",
    "apps/moab/semantics/wiki_pack.py",
    ":(glob)apps/moab/semantics/integrations/**/wiki/*.md",
    "apps/moab/services.py",
)
MODEL_DECLARATIONS = (
    ":(glob)apps/**/models.py",
    ":(glob)apps/**/models/**/*.py",
    ":(glob)apps/**/apps.py",
    "config/settings.py",
    "config/client_settings.py",
)
SECTION_INPUTS = {
    "dictionary": (*INTEGRATION_GUIDES, *MODEL_DECLARATIONS,
                   "apps/core/templates/core/dictionary.html", "apps/core/templates/core/provenance_tag.html"),
    "schema": (*INTEGRATION_GUIDES, *MODEL_DECLARATIONS,
               "apps/core/templates/core/schema_maps.html", "apps/core/templates/core/guide_definitions.html",
               "apps/core/schema_diagram.py", "apps/core/templates/core/schema_diagram.html"),
    "projections": (*INTEGRATION_GUIDES, "apps/core/templates/core/projections.html"),
    "components": ("apps/moab/component_help.py", "apps/moab/components/descriptors.py",
                   "apps/moab/components/descriptors/", "apps/moab/templates/moab/component_library.html"),
    "dashboards": ("apps/moab/component_help.py", "apps/moab/help_examples.py",
                   "apps/moab/templates/moab/dashboard_examples.html"),
    "style": (
        "apps/console/views.py",
        "apps/console/templates/console/style_guide.html",
        ":(glob)apps/console/templates/console/_guide_*.html",
        ":(glob)apps/console/templates/console/_partner_*.html",
        "apps/console/templates/console/_fields.html",
        "apps/console/templates/console/_integration_mark.html",
        "apps/console/templates/console/base.html",
        "apps/console/static/",
        "apps/core/static/core/base.css",
        "apps/core/static/core/shell.css",
        "apps/core/static/core/document-upload.css",
        "apps/core/templates/core/base.html",
        "apps/core/templates/core/callout.html",
        "apps/core/templates/core/updated_stamp.html",
        "apps/core/templates/core/provenance_tag.html",
        "apps/core/templates/core/labeled_value_badge.html",
        "apps/core/templates/core/card_glyph_heading.html",
        "apps/core/templates/core/primary_submit.html",
        "apps/core/templates/core/ghost_submit.html",
        "apps/core/templates/core/quiet_link.html",
        "apps/core/templates/core/stat_strip.html",
        "apps/core/templates/core/checkbox.html",
        "apps/core/templates/core/switch.html",
        "apps/core/templates/core/delete_button.html",
        "apps/core/templates/core/document_upload.html",
        "apps/core/templates/core/_logo_slot.html",
        "apps/core/templates/core/stat_table.html",
        "apps/core/templates/core/_stat_results.html",
        "apps/canopy/templates/canopy/device_catalog.html",
        "apps/canopy/templates/canopy/_registry_toolbar.html",
        "apps/intake/templates/intake/_progress.html",
        "apps/intake/templates/intake/_copy.html",
        "apps/intake/static/intake/form.css",
    ),
}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def source_stamp(root, paths):
    entry = git(root, "log", "-1", "--format=%cI %H", "HEAD", "--", *paths)
    if entry:
        timestamp, commit = entry.split()
        return {"generated_at": datetime.fromisoformat(timestamp).astimezone(UTC).isoformat(), "commit": commit}


def verify_floorplan(path):
    html = path.read_bytes()
    script = floorplan_graph_script(html)
    policy = re.search(rb'<meta http-equiv="Content-Security-Policy" data-floorplan-policy="export" content="([^"]+)"', html)
    digest = base64.b64encode(hashlib.sha256(script).digest())
    if policy is None or b"'sha256-" + digest + b"'" not in policy[1]:
        raise ValueError("Floorplan graph fingerprint does not match its embedded export policy")


def main():
    argparse.ArgumentParser(
        description=__doc__,
        epilog="Requires Python 3.12+ and full Git history. Reads apps/core/artifacts/floorplan.html "
               "(produced by the Floorplan app) and writes only apps/core/artifacts/wiki_provenance.json.",
    ).parse_args()
    if git(ROOT, "rev-parse", "--is-shallow-repository") == "true":
        raise SystemExit("Full Git history is required to determine Wiki source timestamps.")
    try:
        verify_floorplan(FLOORPLAN_EXPORT)
        floorplan = floorplan_provenance()
    except (OSError, ValueError, IndexError, KeyError) as error:
        raise SystemExit(f"Floorplan verification failed: {error}") from error

    sections = {}
    for section, paths in SECTION_INPUTS.items():
        stamp = source_stamp(ROOT, paths)
        if stamp:
            sections[section] = stamp
    record = {
        "index": {"generated_at": datetime.now(UTC).isoformat(timespec="seconds")},
        "floorplan": floorplan,
        "sections": sections,
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=WIKI_PROVENANCE.parent, delete=False) as output:
        json.dump(record, output, indent=2)
        output.write("\n")
    Path(output.name).chmod(0o644)
    Path(output.name).replace(WIKI_PROVENANCE)


if __name__ == "__main__":
    main()
