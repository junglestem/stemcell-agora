#!/usr/bin/env bash
set -euo pipefail

# Run as charlie on herd box 1. Keep the scratch checkout for diagnosis.
export PATH="$HOME/.local/bin:$PATH"
export GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1 FLOORPLAN_UNATTENDED=1
repo=junglestem/stemcell-agora
plugin="$HOME/.codex/plugins/cache/floorplan/floorplan/0.11.0/skills/floorplan"
mode=${1:---publish}
case "$mode:$#" in
    --publish:0|--publish:1|--dry-run:3) ;;
    *) echo "Usage: $0 [--publish | --dry-run TARGET_REF COMPARISON_REF]" >&2; exit 2 ;;
esac

scratch=$(mktemp -d "${TMPDIR:-/tmp}/wiki-floorplan.XXXXXXXX")
trap 'status=$?; if (( status != 0 )); then echo "Floorplan scratch: $scratch" >&2; fi' EXIT
git clone --quiet "https://github.com/$repo.git" "$scratch/repo"
cd "$scratch/repo"
git fetch --quiet origin main
base=$(git rev-parse origin/main)
target=$(git rev-parse --verify --end-of-options "${2:-origin/main}^{commit}")
reference=$(git rev-parse --verify --end-of-options "${3:-origin/main}^{commit}")
git switch --quiet -C main "$target"
artifact=apps/core/artifacts/floorplan.html
manifest=apps/core/artifacts/wiki_provenance.json

codex --ask-for-approval never exec --sandbox workspace-write - >"$scratch/build.log" 2>&1 <<PROMPT
Read $plugin/SKILL.md and perform a full first-run rebuild using its scripts, including completed architecture and file and route descriptions. Never run refresh.mjs or build.mjs --artifact. Write only within floorplan/. Do not open a server or export. Finish with the normal build and a valid floorplan/index.html.

Apply this exact trial steering:
One Django instance with three product modules (Moab = Analytics, Canopy = Digital Twins, the Agora platform apps) plus workflow (SpiffWorkflow) and rules (GoRules ZEN); map full-page views AND HTMX partial endpoints (hx-get/post/put/delete/patch) from templates to URLs, views, and models; every app's services.py is a first-class part of its app, not a helper; apps/commondata/tasks.py is the Huey task home (the collector) — Huey/Redis treated as an external async boundary; the commondata integration catalog's external APIs shown as external services; the Moab composer/read layer named as its own part; ignore migrations/, staticfiles/, __pycache__/; docs tree left off the map; "use code with caution."
PROMPT

test -z "$(git status --porcelain --untracked-files=all -- . ':(exclude)floorplan')"
# The normal build copies serve.mjs and its sibling modules into floorplan/.
cmp "$plugin/assets/serve.mjs" floorplan/serve.mjs
node floorplan/serve.mjs --export "$PWD/floorplan/wiki.html" --include flows,notes,recent,health >>"$scratch/build.log"
git show "$reference:$artifact" >"$scratch/reference.html"
graph_match=$(python3 - "$scratch/reference.html" floorplan/wiki.html <<'PY'
import json
import sys
from pathlib import Path


def read_graph(path):
    payload = Path(path).read_text().split("<script>window.FLOORPLAN = ", 1)[1].split(";</script>", 1)[0]
    graph = json.loads(payload)
    meta = graph["meta"]
    meta.pop("generatedAt", None)
    meta.pop("scanAt", None)
    meta.get("exported", {}).pop("at", None)
    return graph


print("yes" if read_graph(sys.argv[1]) == read_graph(sys.argv[2]) else "no")
PY
)
if [[ "$mode" == --dry-run ]]; then
    sha256sum "$scratch/reference.html" floorplan/wiki.html
    [[ "$graph_match" == yes ]]
    exit
fi
if [[ "$graph_match" == yes ]]; then
    exit 0
fi

[[ "$(gh api user --jq .login)" == jstem-herd ]]
git fetch --quiet origin main
[[ "$(git rev-parse origin/main)" == "$base" ]] || {
    echo "main advanced during the rebuild. Rerun against the new head." >&2
    exit 1
}
cp floorplan/wiki.html "$artifact"
python3 - "$artifact" "$manifest" "$target" <<'PY'
import json
import sys
from pathlib import Path

artifact, manifest = map(Path, sys.argv[1:3])
target = sys.argv[3]
payload = artifact.read_text().split("<script>window.FLOORPLAN = ", 1)[1].split(";</script>", 1)[0]
meta = json.loads(payload)["meta"]
if [repo["head"] for repo in meta["repos"]] != [target]:
    raise SystemExit("Export does not map the requested commit")
provenance = json.loads(manifest.read_text())
provenance["floorplan"] = {"generated_at": meta["generatedAt"], "commit": target}
manifest.write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + "\n")
PY
branch="chore/floorplan-artifact-regen-$(date -u +%Y%m%d)"
git switch --quiet -c "$branch"
git add -- "$artifact" "$manifest"
git commit -m "Regenerate Wiki Floorplan" >>"$scratch/build.log"
git push origin "HEAD:refs/heads/$branch"
checksum=$(sha256sum "$artifact")
gh pr create --repo "$repo" --base main --head "$branch" \
    --title "Regenerate Wiki Floorplan" \
    --body "Full Floorplan 0.11.0 rebuild of \`$target\` for the ABOS Wiki. Replaces the exported HTML and its provenance. Refs #848.

Export SHA-256 is \`${checksum%% *}\`. Scratch checkout and build log are retained on herd box 1 under \`$scratch\`."
