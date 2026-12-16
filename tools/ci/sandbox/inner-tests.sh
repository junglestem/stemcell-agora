#!/usr/bin/env bash
# Runs INSIDE the job container: the same commands the tests job ran on the host, in the same order.
set -euo pipefail
mkdir -p "$HOME"
# /work is root-owned in the image while the copied checkout belongs to the runner uid; git refuses that without this.
git config --global --add safe.directory /work
python -m venv /tmp/venv
# shellcheck disable=SC1091
. /tmp/venv/bin/activate

echo "::group::pip install"
pip install --quiet -r requirements.txt
echo "::endgroup::"

python manage.py check
python manage.py makemigrations --check --dry-run

# Deploy-posture check (a key-less issuer fails closed; the CI key is generated here, never stored).
OIDC_RSA_PRIVATE_KEY="$(python manage.py generate_oidc_key)" python manage.py check --deploy --fail-level ERROR

# Connect as the actual deployment logins on the sandbox's primary database.
python tools/ci/verify_phase_a.py

# Test suite (RBAC semantics, sync feed, issuer, break-glass, console, locations, outbox).
python manage.py test --noinput
