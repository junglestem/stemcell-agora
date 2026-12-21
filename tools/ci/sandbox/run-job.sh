#!/usr/bin/env bash
# Run the tests job inside a per-job container (the container-tier CI standard, jstem-devops #54).
#
# One invocation = one disposable sandbox:
#   - a private Docker network, named for this job, with nothing published to the host (no host ports);
#   - a Postgres 16 sidecar on that network, reachable only as `postgres:5432`, data on tmpfs;
#   - a Redis sidecar on that network, reachable only as `redis:6379`, for the collector Huey worker;
#   - a job container on the same network: non-root, all capabilities dropped, no docker socket, no host mounts,
#     no runner environment or token; the checkout is copied in (docker cp), never bind-mounted, so nothing the
#     job writes lands in the runner's persistent workspace;
#   - an EXIT/INT/TERM trap that removes all three, so teardown happens at job end whether the job passed, failed or was cancelled.
# Two invocations on one host share nothing but the daemon: different networks, names, filesystems.
# When the daemon's predefined address pools are fully subnetted, reclaim empty sandbox networks
# left by a hard-killed job, then allocate an explicit /24 outside those pools.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
workspace=${GITHUB_WORKSPACE:-$(git -C "$here" rev-parse --show-toplevel)}
job="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$(date +%s)-$$"
net="ci-net-$job"
pg="ci-pg-$job"
rd="ci-redis-$job"
ctr="ci-job-$job"
img="agora-ci:$(sha256sum "$here/Dockerfile" | cut -c1-12)"
labels=(--label "ci.sandbox=1" --label "ci.job=$job")

MEM_LIMIT=${SANDBOX_MEMORY:-3g}
CPU_LIMIT=${SANDBOX_CPUS:-4}

# Workflow env wins. Defaults let a local invocation reach the same throwaway CI settings.
: "${DJANGO_SECRET_KEY:=ci-only-not-a-secret}"
: "${AGORA_ISSUER:=https://agora.ci.jstem.io}"

declare -A secs
mark=$(date +%s.%N)
lap() { local now; now=$(date +%s.%N); secs[$1]=$(awk -v a="$now" -v b="$mark" 'BEGIN{printf "%.1f", a-b}'); mark=$now; }

started=0
teardown() {
  local rc=$?
  trap - EXIT INT TERM
  [ "$started" = 1 ] && [ -z "${secs[run]:-}" ] && lap run   # a failed or cancelled run still reports how long it ran
  mark=$(date +%s.%N)
  docker rm -f -v "$ctr" "$pg" "$rd" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  lap teardown
  echo "sandbox-timing job=$job network=${secs[network]:-0} postgres=${secs[postgres]:-0} redis=${secs[redis]:-0} image=${secs[image]:-0} copy_in=${secs[copy_in]:-0} run=${secs[run]:-0} teardown=${secs[teardown]:-0} (seconds)"
  exit "$rc"
}
trap teardown EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# bash only runs a trap between commands, so long-running docker calls below are run as a background child and waited
# on: `wait` is interrupted by a trapped signal, which is what makes cancelling the step tear the sandbox down at once.

# Empty sandbox networks younger than this are a sibling job that has created its network
# and not yet attached Postgres. Leave those alone.
SANDBOX_NET_RECLAIM_AGE=${SANDBOX_NET_RECLAIM_AGE:-120}

reclaim_stale_sandbox_networks() {
  local id name created age attached now
  now=$(date +%s)
  for id in $(docker network ls -q --filter label=ci.sandbox=1); do
    name=$(docker network inspect -f '{{.Name}}' "$id")
    [ "$name" = "$net" ] && continue
    created=$(date -d "$(docker network inspect -f '{{.Created}}' "$id")" +%s)
    age=$((now - created))
    [ "$age" -ge "$SANDBOX_NET_RECLAIM_AGE" ] || continue
    attached=$(docker network inspect -f '{{len .Containers}}' "$id")
    [ "$attached" = "0" ] || continue
    echo "reclaiming stale sandbox network $name (${age}s, no containers)" >&2
    docker network rm "$id" >/dev/null || true
  done
}

free_sandbox_subnet() {
  local ids="" used="" routes=""
  ids=$(docker network ls -q)
  if [ -n "$ids" ]; then
    used=$(docker network inspect $ids --format '{{range .IPAM.Config}}{{.Subnet}}{{"\n"}}{{end}}')
  fi
  routes=$(ip -4 route show 2>/dev/null || true)
  USED="$used" ROUTES="$routes" python3 - <<'PY'
import ipaddress
import os
import sys

nets = []
for line in os.environ.get("USED", "").splitlines() + os.environ.get("ROUTES", "").splitlines():
    token = line.split()[0] if line.split() else ""
    if token in ("", "default", "null"):
        continue
    try:
        net = ipaddress.ip_network(token, strict=False)
    except ValueError:
        continue
    if net.version != 4 or net.prefixlen == 0:
        continue
    nets.append(net)
for third in (250, 251, 252):
    for host in range(256):
        cand = ipaddress.ip_network(f"10.{third}.{host}.0/24")
        if any(cand.overlaps(net) for net in nets):
            continue
        print(cand)
        sys.exit(0)
sys.exit(1)
PY
}

create_sandbox_network() {
  local errfile subnet
  errfile=$(mktemp)
  if docker network create "${labels[@]}" "$net" >/dev/null 2>"$errfile"; then
    rm -f "$errfile"
    return 0
  fi
  cat "$errfile" >&2
  if ! grep -q "fully subnetted" "$errfile"; then
    rm -f "$errfile"
    return 1
  fi
  : >"$errfile"
  echo "address pools are full; reclaiming empty sandbox networks older than ${SANDBOX_NET_RECLAIM_AGE}s" >&2
  reclaim_stale_sandbox_networks
  if docker network create "${labels[@]}" "$net" >/dev/null 2>"$errfile"; then
    rm -f "$errfile"
    return 0
  fi
  cat "$errfile" >&2
  if ! grep -q "fully subnetted" "$errfile"; then
    rm -f "$errfile"
    return 1
  fi
  rm -f "$errfile"
  subnet=$(free_sandbox_subnet) || {
    echo "no free subnet for the sandbox network" >&2
    return 1
  }
  echo "address pools are full; creating $net with subnet $subnet" >&2
  docker network create "${labels[@]}" --subnet "$subnet" "$net" >/dev/null
}

echo "::group::Sandbox: private network and Postgres"
echo "host=$(hostname) machine-id=$(cat /etc/machine-id)"
create_sandbox_network
lap network
docker run -d --name "$pg" --network "$net" --network-alias postgres "${labels[@]}" \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add SETGID --cap-add SETUID \
  --security-opt no-new-privileges --memory 1g --pids-limit 512 \
  --tmpfs /var/lib/postgresql/data:rw,mode=1777,size=1g \
  -e POSTGRES_USER=agora -e POSTGRES_PASSWORD=agora -e POSTGRES_DB=agora \
  timescale/timescaledb:2.32.2-pg16 -c timescaledb.license=apache >/dev/null
for i in $(seq 1 60); do
  docker exec "$pg" pg_isready -h 127.0.0.1 -U agora -d agora >/dev/null 2>&1 && break
  [ "$i" = 60 ] && { echo "postgres did not become ready" >&2; docker logs "$pg" >&2; exit 1; }
  sleep 1
done
docker exec "$pg" psql -v ON_ERROR_STOP=1 -U agora -d template1 \
  -c "CREATE EXTENSION IF NOT EXISTS timescaledb WITH SCHEMA public" >/dev/null
lap postgres
# redis:7-alpine is the sidecar image. The Python client pin is redis==8.2.0 (Canopy's pin). No host port.
# The image entrypoint starts as root and calls setpriv to become redis, which needs CAP_SETUID. This sidecar
# drops every capability, so that call exits with "setresuid failed" and the server never listens. Start
# redis-server directly as the image's redis user instead.
docker run -d --name "$rd" --network "$net" --network-alias redis "${labels[@]}" \
  --user redis --entrypoint redis-server \
  --cap-drop ALL --security-opt no-new-privileges \
  --memory 256m --pids-limit 256 \
  redis:7-alpine >/dev/null
for i in $(seq 1 30); do
  docker exec "$rd" redis-cli ping 2>/dev/null | grep -q PONG && break
  [ "$i" = 30 ] && { echo "redis did not become ready" >&2; docker logs "$rd" >&2; exit 1; }
  sleep 1
done
lap redis
echo "network=$net postgres=$pg redis=$rd (no host ports published)"
echo "published-ports=[$(docker port "$pg" | tr '\n' ' ')] redis=[$(docker port "$rd" | tr '\n' ' ')]"
echo "port-bindings=$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$pg")"
echo "networks=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$pg")"
echo "::endgroup::"

echo "::group::Sandbox: CI image $img"
if ! docker image inspect "$img" >/dev/null 2>&1; then
  echo "building $img (cold: first run on this host, or the Dockerfile changed)"
  docker build --quiet -t "$img" "$here"
fi
lap image
echo "::endgroup::"

echo "::group::Sandbox: copy the checkout in"
docker create --name "$ctr" --network "$net" "${labels[@]}" \
  --user "$(id -u):$(id -g)" \
  --cap-drop ALL --security-opt no-new-privileges \
  --memory "$MEM_LIMIT" --memory-swap "$MEM_LIMIT" --cpus "$CPU_LIMIT" --pids-limit 2048 \
  --tmpfs /tmp:rw,exec,mode=1777,size=2g \
  -e HOME=/tmp/home -e CI=true -e GITHUB_ACTIONS=true -e PYTHONUNBUFFERED=1 \
  -e DJANGO_SECRET_KEY="$DJANGO_SECRET_KEY" -e AGORA_ISSUER="$AGORA_ISSUER" \
  -e DATABASE_URL=postgres://agora:agora@postgres:5432/agora \
  -e REDIS_URL=redis://redis:6379/0 \
  "$img" bash tools/ci/sandbox/inner-tests.sh >/dev/null
docker cp "$workspace/." "$ctr:/work"
lap copy_in
echo "job-container=$ctr port-bindings=$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$ctr")"
echo "::endgroup::"

echo "Sandbox: running the tests job inside $ctr"
started=1
docker start -a "$ctr" &
attach=$!
wait "$attach" && rc=0 || rc=$?
lap run
[ "$rc" = 0 ] || exit "$rc"
