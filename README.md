# Agora

Agora is jungleSTEM's business operations product: formulation, production, orders, and the workflow/rules engine for process manufacturers — built first for Eagle Bridges as its BatchMaster replacement. It also carries the suite's kernel tier: central identity (RBAC + SSO), the CRM location registry, and the notification substrate shared by Canopy and Moab.

Design record: junglestem/jstem-devops #53 (opportunity + rulings), #51 (Canopy platform direction), #25 (SSO pattern). The workflow-engine spike moved from jstem-devops #52 to stemcell-agora #15. #52 is historical and is not the open spike of record. This repo holds the code and its own docs; decisions live in the record.

Status: kernel K1 (Dec 7, 2026): the skinny standalone kernel is built: identity, org-tree RBAC, locations, the OIDC issuer, the identity sync feed with push-on-change to registered consumers, break-glass access and the outbox. The workflow engine core (`apps.workflow`, SpiffWorkflow embedded; engines step E2, stemcell-agora #86) is built per the execution spec; the rules engine, evidence tables, effects and Huey worker, publish pipeline and admin surfaces are later steps (the open spike of record is stemcell-agora #15). There is no formulation, production or orders logic yet.

Documentation front door: [docs/index.md](docs/index.md) (product definition, module map, design-record links).

## Shape

A Django modular monolith in the STEMcell pattern (mirrors stemcell-moab): server-rendered templates with HTMX, Postgres, UTC stored and viewer-local displayed. A module is present when its app is in `INSTALLED_APPS`; there are no feature flags. Local apps call each other only through `apps.<app>.services` (`lint-imports` enforces it).

| Path | What |
| --- | --- |
| `config/` | settings, root URLconf, WSGI, `testkit.py` (shared test fixtures), architecture tests |
| `apps/core/` | the shell: `/healthz`, base layout and theme, favicon, the suite icon bar, time helpers, login throttle |
| `apps/outbox/` | transactional email: enqueue in the caller's transaction, drain by command (submits to the relay) |
| `relay/` | the suite mail relay: a private SMTP-submission service that alone talks Microsoft Graph, one credential per submitting service ([docs/mail-relay.md](docs/mail-relay.md)) |
| `apps/tenancy/` | tenants and the org tree (corporate root, site children) |
| `apps/accounts/` | the custom user model, memberships, local sign-in and password flows |
| `apps/access/` | the central role catalog, the grant resolver, **the single policy path** and the append-only audit |
| `apps/locations/` | the one location model; a production site is a location type; client companies' sites and the site-kind rules |
| `apps/units/` | units, containers and quantity patterns (Operations/Units): authored by the tenant owner, read-only for tenant administrators, read by consumer stacks at `/sync/v1/reference/units`; [docs/units.md](docs/units.md) |
| `apps/logs/` | the admin logs: business-process audit trail, 48-hour read-only view, 12-month retention |
| `apps/rules/` | the rules engine core (GoRules ZEN, embedded): immutable versioned decision definitions, JDM lint, and `evaluate` (fail closed, returns the decision evidence); [spec §4](docs/planning/engines-execution-spec.md) |
| `apps/oidc/` | the OIDC issuer (django-oauth-toolkit), the ruling-5 identity sync feed, and the push worker (`push_changes`) |
| `apps/breakglass/` | the one CLI-provisioned break-glass account and its narrow, fully logged console |
| `apps/console/` | the one HTMX management UI, at tenant scope (the tenant owner is the top in-app authority; there is no platform layer) |
| `docs/` | front door, wiki layers, design notes, planning (kernel committee report, S0 spike report, engines committee report and execution spec), work logs |
| `spikes/` | throwaway spike code (S0: OIDC issuer, claims inheritance, and ruling-5 failover on the scaffold); kept outside the installed apps |
| `tools/`, `security/` | CI helpers and the tracked pip-audit suppressions |
| `render.yaml` | Render Blueprint (web, push worker, mail relay, outbox cron, Postgres), prepared for the first deployment, not yet applied (owner steps: [docs/deploy.md](docs/deploy.md)) |
| `tools/smoke_launch.py` | launch smoke test: drives a running deployment over HTTP and checks the database |

## Develop

```sh
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # set DJANGO_SECRET_KEY; secrets live in env/vault only, never in the repo
python manage.py migrate && python manage.py test        # about two minutes: PBKDF2 hashing dominates
python manage.py bootstrap_tenant --tenant-name "Your Co" --owner-email you@example.com --owner-name You   # the tenant and its first owner
lint-imports                  # architecture contracts
python manage.py runserver    # http://127.0.0.1:8000/ and /healthz
```

No Postgres server on the machine? `uv pip install --python .venv/bin/python pgserver==0.1.4 && python tools/localdb.py`
starts a bundled PostgreSQL and prints the `DATABASE_URL` to use.

Dependencies are declared in `pyproject.toml`; `requirements.txt` and `requirements-dev.txt` are the pinned locks that CI, pip-audit and Render install (regenerate with the `uv pip compile` commands in `pyproject.toml`).

## CI

One workflow, five required checks named exactly: `contracts`, `tests`, `sec-gitleaks`, `sec-pip-audit`, `sec-semgrep`, on `[self-hosted, herd]` runners. The `tests` job runs in a per-job container on a private Docker network with its own Postgres, reached as `postgres:5432`; no service port is published on the host. Secrets are env/vault only; gitleaks gates every commit.
