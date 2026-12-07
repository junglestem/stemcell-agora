# Agora

Agora is jungleSTEM's business operations product: formulation, production, orders, and the workflow/rules engine for process manufacturers — built first for Eagle Bridges as its BatchMaster replacement. It also carries the suite's kernel tier: central identity (RBAC + SSO), the CRM location registry, and the notification substrate shared by Canopy and Moab.

Design record: junglestem/jstem-devops #53 (opportunity + rulings), #52 (workflow engine spike), #51 (Canopy platform direction), #25 (SSO pattern). This repo holds the code and its own docs; decisions live in the record.

Status: bootstrap (Dec 7, 2026). The repo is a scaffold: a Django skeleton, CI, and docs. There is no identity, no workflow engine and no business logic yet.

Documentation front door: [docs/index.md](docs/index.md) (product definition, module map, design-record links).

## Shape

A Django modular monolith in the STEMcell pattern (mirrors stemcell-moab): server-rendered templates with HTMX, Postgres, UTC stored and viewer-local displayed. A module is present when its app is in `INSTALLED_APPS`; there are no feature flags. Local apps call each other only through `apps.<app>.services` (`lint-imports` enforces it).

| Path | What |
| --- | --- |
| `config/` | settings, root URLconf, WSGI |
| `apps/core/` | the single installed app: placeholder for the kernel tier; `/healthz`, base layout, theme, time helpers |
| `docs/` | front door, wiki layers, planning (kernel report, S0 spike report), work logs |
| `spikes/` | throwaway spike code (S0: OIDC issuer + failover on the scaffold); not imported by `apps/` or `config/` |
| `tools/`, `security/` | CI helpers and the tracked pip-audit suppressions (empty) |
| `render.yaml` | **stub** Render Blueprint (web + Postgres) for later deploy work |

## Develop

```sh
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # set DJANGO_SECRET_KEY; secrets live in env/vault only, never in the repo
python manage.py migrate && python manage.py test
lint-imports                  # architecture contracts
python manage.py runserver    # http://127.0.0.1:8000/ and /healthz
```

No Postgres server on the machine? `uv pip install --python .venv/bin/python pgserver==0.1.4 && python tools/localdb.py`
starts a bundled PostgreSQL and prints the `DATABASE_URL` to use.

Dependencies are declared in `pyproject.toml`; `requirements.txt` and `requirements-dev.txt` are the pinned locks that CI, pip-audit and Render install (regenerate with the `uv pip compile` commands in `pyproject.toml`).

## CI

One workflow, five required checks named exactly: `contracts`, `tests`, `sec-gitleaks`, `sec-pip-audit`, `sec-semgrep`, on `[self-hosted, herd]` runners. Secrets are env/vault only; gitleaks gates every commit.
