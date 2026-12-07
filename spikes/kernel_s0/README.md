# Kernel S0 spike (throwaway-grade)

Proves the kernel's risky core on the scaffold; the findings are in
[docs/planning/kernel-s0-spike-report.md](../../docs/planning/kernel-s0-spike-report.md). Nothing here is production code and
nothing here is imported by `apps/` or `config/` (the scaffold stays identity-free; `lint-imports` does not see this tree).

| Path | What |
| --- | --- |
| `issuer/` | the Agora stack: `django-oauth-toolkit` OIDC issuer, custom user model, org tree, role catalog, inheritance expansion (`claims.py`), the single write path (`services.py`), the one-way identity feed (`views.py`) |
| `rp/` | a Moab-shaped client stack: OIDC relying party, **no user table**, read-only identity cache, cached login, sync worker (`manage.py sync_identity`) |
| `run_spike.py` | stands up both stacks as real processes with separate databases, drives them like a browser, kills the issuer, and prints PASS / FAIL / LIMIT / INFO per check |

```sh
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements-spike.txt
.venv/bin/python spikes/kernel_s0/run_spike.py [--json results.json]   # ~1 minute; exit 1 on any FAIL
```

The harness starts its own PostgreSQL (the `pgserver` wheel) in a temp directory, generates the RSA signing key and every
secret at run time (nothing is committed), and removes everything on exit (`--keep` leaves the temp directory).
The issuer's `iss` is the fictional `https://agora.s0spike.jstem.io`; the harness maps that host to localhost.
