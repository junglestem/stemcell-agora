#!/usr/bin/env bash
# Safety net for a runner that died mid-job (kill -9, host reboot): remove sandboxes older than MAX_AGE_MIN (default 60).
# The EXIT trap in run-job.sh handles every normal ending; this only sweeps what a hard kill left behind. Run from cron/systemd timer.
set -euo pipefail
max_age=${MAX_AGE_MIN:-60}
cutoff=$(date -d "-${max_age} minutes" +%s)
for id in $(docker ps -aq --filter label=ci.sandbox=1); do
  created=$(date -d "$(docker inspect -f '{{.Created}}' "$id")" +%s)
  [ "$created" -lt "$cutoff" ] && docker rm -f -v "$id" >/dev/null && echo "reaped container $id"
done
for net in $(docker network ls -q --filter label=ci.sandbox=1); do
  docker network rm "$net" >/dev/null 2>&1 && echo "reaped network $net" || true
done
