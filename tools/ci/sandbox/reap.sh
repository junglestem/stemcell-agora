#!/usr/bin/env bash
# Safety net for a runner that died mid-job (kill -9, host reboot).
# A finished sandbox (its job container has exited or died) is removed at once, containers then
# network, so a cancelled job does not keep a Docker subnet. Containers still running after
# MAX_AGE_MIN (default 60) are removed too. The EXIT trap in run-job.sh handles every normal
# ending. Run from cron/systemd timer, or `reap.sh --finished-only` before a job allocates a network.
set -euo pipefail

reap_finished_sandboxes() {
  local id status job
  local -a finished=()
  while read -r id; do
    [ -n "$id" ] || continue
    status=$(docker inspect -f '{{.State.Status}}' "$id" 2>/dev/null || true)
    case "$status" in
      exited|dead)
        job=$(docker inspect -f '{{index .Config.Labels "ci.job"}}' "$id" 2>/dev/null || true)
        [ -n "$job" ] && finished+=("$job")
        ;;
    esac
  done < <(docker ps -aq --filter label=ci.sandbox=1 --filter name=ci-job-)
  [ "${#finished[@]}" -eq 0 ] && return 0
  for job in "${finished[@]}"; do
    local -a ids=()
    while read -r id; do
      [ -n "$id" ] && ids+=("$id")
    done < <(docker ps -aq --filter label=ci.job="$job")
    [ "${#ids[@]}" -eq 0 ] || docker rm -f -v "${ids[@]}" >/dev/null 2>&1 || true
    docker network rm "ci-net-$job" >/dev/null 2>&1 || true
    echo "reaped finished sandbox $job"
  done
}

reap_finished_sandboxes
[ "${1:-}" = "--finished-only" ] && exit 0

max_age=${MAX_AGE_MIN:-60}
cutoff=$(date -d "-${max_age} minutes" +%s)
for id in $(docker ps -aq --filter label=ci.sandbox=1); do
  created=$(date -d "$(docker inspect -f '{{.Created}}' "$id")" +%s)
  [ "$created" -lt "$cutoff" ] && docker rm -f -v "$id" >/dev/null && echo "reaped container $id"
done
for net in $(docker network ls -q --filter label=ci.sandbox=1); do
  docker network rm "$net" >/dev/null 2>&1 && echo "reaped network $net" || true
done
