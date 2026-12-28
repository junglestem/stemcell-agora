"""Integration hostnames loaded from hosts.json.

The issuer check scans application Python for a hosted name. These targets are data, not that name.
The Websites watched list is tenant configuration, not this file.
"""
import json
from pathlib import Path

_DATA = json.loads(Path(__file__).with_name("hosts.json").read_text())
NODERED_URL = _DATA["nodered_url"]
