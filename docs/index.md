# Documentation index

Start here. Every document collection in this repo is linked from this page, and every collection is added here when it is created.

## Product definition

Agora is jungleSTEM's business operations product for process manufacturers, built first for Eagle Bridges as its BatchMaster replacement. It covers **formulation** (a versioned formulation library, batch scaling), **production** (production runs with QC checkpoints; the workflow instance's audit trail is the electronic batch record) and **orders** (external order/CRM ingest into order workflows), all on a business rules/workflow engine. It also hosts the suite's **kernel tier**: central identity (RBAC + SSO), the CRM location registry, and the notification substrate shared by Canopy and Moab.

Scope discipline: operational back office only. Financials stay in the client's accounting system of record, joined by an integration seam; no general ledger. Inventory (RFID) is explicitly later. Modules go live one at a time (strangler pattern). Decisions live in the design record below, not in this repo.

## Module map

A module is present when its app is in `INSTALLED_APPS`; there are no feature flags. Cross-app calls go only through `apps.<app>.services` (enforced by `lint-imports`).

| Module | Status | Role |
| --- | --- | --- |
| `apps.core` | **installed** (scaffold) | Placeholder for the kernel tier: `/healthz`, the base layout and theme, UTC/viewer-local time helpers. No identity yet. |
| identity (kernel) | planned | Central identity, RBAC, SSO across STEMcell apps (#25). One identity instance per client stack (ruling 1); Agora is the sole writer and apps carry a read-only synced cache (ruling 5). The S0 spike proved the core; K1 is not started. |
| locations (kernel) | planned | CRM location registry. |
| notifications (kernel) | planned | Notification substrate shared by Canopy and Moab. Alerts ship through Canopy/Grafana rather than a notifier of our own (#52). |
| formulation | planned | Versioned formulation library, batch scaling. |
| production | planned | Production runs, QC checkpoints, the electronic batch record. |
| orders | planned | External order/CRM ingest into order workflows. |
| workflow / rules | planned, **not decided** | GoRules ZEN + SpiffWorkflow is the candidate pair; the engine spike (#52) is still open, so nothing is integrated. |

## Design record (jstem-devops)

- [#53](https://github.com/junglestem/jstem-devops/issues/53) — opportunity and rulings: the BatchMaster replacement for Eagle Bridges
- [#52](https://github.com/junglestem/jstem-devops/issues/52) — workflow engine spike (ZEN + SpiffWorkflow vs the Eagle Bridges use case); open
- [#51](https://github.com/junglestem/jstem-devops/issues/51) — Canopy platform direction (the stack Agora's notifications and twin state ride on)
- [#25](https://github.com/junglestem/jstem-devops/issues/25) — SSO and app-switcher pattern across STEMcell apps

## Planning

- [Kernel committee report](planning/kernel-committee-report.md) — the approved synthesis for the kernel tier (identity, RBAC, locations, notifications), with the owner's six rulings (§6) and the amendment log (§8)
- [Kernel S0 spike report](planning/kernel-s0-spike-report.md) — OIDC issuer, inheritance in claims, and the ruling-5 failover proven on the scaffold; findings and the recommended shape for K1 (code: [`spikes/kernel_s0/`](../spikes/kernel_s0/README.md), throwaway-grade)

## Repo

- [README](../README.md) — what Agora is, its shape, and how to develop it
- [Agent entry point](../AGENTS.md) — the short version for agents landing in this repo
- [Work logs](worklog/) — one log per session, `<session-id>.md`; PR bodies carry the matching `Session:` line

## Knowledge base

- [Wiki](wiki/README.md) — the compiled wiki
- [Inbox](inbox/README.md) — notes dropped for ingest
- [Raw sources](raw/README.md) — source documents, read-only
- [Schema](schema/README.md) — the documentation standard
