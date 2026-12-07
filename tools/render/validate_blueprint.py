"""Validate render.yaml against Render's published Blueprint JSON schema.

Run by hand before a Blueprint change merges (not in CI: it needs the network and two packages the app does not
ship):

    uv run --with pyyaml --with jsonschema python tools/render/validate_blueprint.py [render.yaml]

Exit 0 and "valid" means the file is a well-formed Blueprint. It does not prove Render will accept every value
(plan availability, account limits); the live Blueprint instance does that.
"""
import json
import sys
import urllib.request
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

SCHEMA_URL = "https://render.com/schema/render.yaml.json"


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else "render.yaml")
    with urllib.request.urlopen(SCHEMA_URL, timeout=30) as response:  # noqa: S310 (fixed https URL)
        schema = json.load(response)
    document = yaml.safe_load(path.read_text())
    errors = sorted(Draft202012Validator(schema).iter_errors(document), key=lambda e: list(e.path))
    for error in errors:
        print(f"{path}: {list(error.path)}: {error.message[:300]}")
    print("valid" if not errors else f"{len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
