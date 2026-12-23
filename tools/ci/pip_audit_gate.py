"""Run `pip-audit --strict` on the runtime dependencies with tracked suppressions.

Every suppression in security/pip-audit-ignores.txt must carry a reason, a tracking
issue (#N) and an unexpired expiry date; anything else fails the check. A pip-audit
error (network, resolution) is a non-zero exit and therefore also fails the check.
"""
import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IGNORES = ROOT / "security" / "pip-audit-ignores.txt"
REQUIREMENTS = ROOT / "requirements.txt"


def load_ignores(today: datetime.date) -> list[str]:
    ids, errors = [], []
    for number, raw in enumerate(IGNORES.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split("|")]
        if len(fields) != 5 or not all(fields):
            errors.append(f"{IGNORES.name}:{number}: need 'ID | package | reason | issue | expiry'")
            continue
        vuln_id, _package, _reason, issue, expiry = fields
        if not re.fullmatch(r"#\d+", issue):
            errors.append(f"{IGNORES.name}:{number}: tracking issue must look like #123, got {issue!r}")
        try:
            expires = datetime.date.fromisoformat(expiry)
        except ValueError:
            errors.append(f"{IGNORES.name}:{number}: expiry must be YYYY-MM-DD, got {expiry!r}")
            continue
        if expires < today:
            errors.append(f"{IGNORES.name}:{number}: suppression for {vuln_id} expired on {expiry}")
        ids.append(vuln_id)
    if errors:
        sys.exit("\n".join(errors))
    return ids


def main() -> int:
    # The runtime lock already pins transitive dependencies. Audit it directly
    # so collection does not bootstrap another pip environment on the runner.
    command = ["pip-audit", "--strict", "--no-deps", "--disable-pip", "-r", str(REQUIREMENTS)]
    for vuln_id in load_ignores(datetime.date.today()):
        command += ["--ignore-vuln", vuln_id]
    return subprocess.run(command).returncode


if __name__ == "__main__":
    sys.exit(main())
