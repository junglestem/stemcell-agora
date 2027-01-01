# Rebuild the Wiki Floorplan

Nightly docs sweep step 5C runs [the rebuild script](../tools/rebuild_wiki_floorplan.sh)
on herd box 1 as `charlie`, with GitHub authenticated as `jstem-herd`.
The box needs the pinned Floorplan plugin (0.11.0), its authenticated Codex CLI,
Node.js, Python 3, Git and GitHub CLI.

After the script is on `main`, run from the sweep worker using its existing
Tailscale proxy configuration and the pinned SSH host key.

```sh
ssh -T -o BatchMode=yes \
  -o UserKnownHostsFile=/home/hatch/.ssh/known_hosts \
  -i /home/hatch/.ssh/id_ed25519 rexy@jstem-devops \
  'sudo -n -H -u charlie bash -o pipefail -c "gh api -H Accept:application/vnd.github.raw+json repos/junglestem/stemcell-agora/contents/tools/rebuild_wiki_floorplan.sh?ref=main | bash -s -- --publish"'
```

The script fetches current `main` into a scratch clone, runs the full #722
rebuild and exports through `serve.mjs --export`. It exits silently when the
parsed graphs match after ignoring `meta.generatedAt`, `meta.scanAt`, and
`meta.exported.at`. A graph difference opens an unmerged PR to `main` on
`chore/floorplan-artifact-regen-YYYYMMDD` (UTC), changing the Wiki HTML and the
`floorplan` provenance entry. Review an existing same-day replacement before
another publication attempt. The scratch directory and its build log are
retained for diagnosis. ABOS serves the checked-in artifact read-only.

For a read-only historical check, replace `--publish` with
`--dry-run 5a9c32a4 acce426d` in the same command. In dry-run mode the script
prints the SHA-256 of the reference artifact and of the fresh export, in that
order, and uses the same graph comparison for its exit status. Floorplan
0.11.0 stamps the scan, build and export with wall-clock times, so the HTML
checksums can differ even when the graphs match.
