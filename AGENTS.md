# Agent entry point

This repo is **stemcell-agora** (Agora: formulation, production, orders and the workflow engine for process manufacturers, plus the suite's kernel tier).
Start at [README.md](README.md). Documentation front door: [docs/index.md](docs/index.md). Decisions live in the design record, jstem-devops #53.

- Agora follows the STEMcell Django pattern as implemented in stemcell-moab: modular monolith, server-rendered templates + HTMX, Postgres.
- Governing goal: reduce the footprint of what we build and manage. Every dependency needs a reason.
- Apps cross-call only through `apps.<app>.services` (enforced by `lint-imports`). App presence is
  `INSTALLED_APPS` membership, never a flag (enforced by `config/test_arch12_registration.py`).
- Times: UTC stored, viewer-local displayed.
- Secrets are env/vault only. Never commit a key; gitleaks gates every commit.
- State: the kernel K1 is built (identity, org-tree RBAC, locations, OIDC issuer, sync feed + push-on-change, break-glass, outbox, and the suite mail relay in `relay/`: SMTP in, Graph out, the only holder of the Graph secret). All grant and membership changes go through `apps.access.services`. `apps.workflow` (engines E2: definitions, instances, handler registry, the transactional runner; [docs/workflow.md](docs/workflow.md)) is built; the rules engine core `apps.rules` (engines E1: ZEN decision definitions and `evaluate`, no workflow integration yet) is built; evidence tables, effects/Huey worker and publish pipeline are later steps (the open spike of record is stemcell-agora #15, moved from jstem-devops #52). No business logic yet.
- Work logs: `docs/worklog/<session-id>.md`, one per session; PR bodies carry `Session: <session-id>`.
