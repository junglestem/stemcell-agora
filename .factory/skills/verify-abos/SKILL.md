---
name: verify-abos
description: Verify deployed ABOS through signed-in browser journeys. Use for release verification, ABOS UI changes, or scheduled feature map maintenance.
---

## Launch

Open a fresh browser context at the deployment URL in `/home/charlie/.t3/verify-abos.env` (`ABOS_VERIFY_URL`). That file is the saved login for a tenant-owner account. Read `ABOS_VERIFY_EMAIL` and `ABOS_VERIFY_PASSWORD` in the browser runner at execution time. Never copy those values into the skill, the feature map, evidence, a pull request, a comment, a tool argument, or a screenshot. At `/login/`, fill Email and Password, then activate Sign in. Landing on `/` is not readiness. Readiness is a visible signed-in shell and Integration health at `/health/integration-health/` with its controls rendered.

## Doctor

From the repo root:

```sh
.factory/skills/verify-abos/doctor
```

The script reads `ABOS_VERIFY_URL` and requests `/healthz`. Success prints `ABOS health returned HTTP 200`. It does not sign in and it does not change data. A green doctor does not prove the UI is usable.

## Drive

Follow [the feature map](features/README.md). Each surface file has the route and the stable handles. Check the deployment, tenant, dataset, and viewport before recording a result. If they differ from the target, record the blocker.

Apply the rendered standards procedure in the map. Record pass, defect, inapplicable, or blocked only for a rule you can resolve. The E1–E24 prose inventory is not in this repo. A missing inventory is a blocked verdict, not a pass.

Do not invent controls, fixtures, or status text. Do not edit product code from this skill.

## Evidence

Record the pass under `evidence/`. Include the UTC time, the viewport, that the URL came from `ABOS_VERIFY_URL` (not the URL itself), the action, the resulting route pattern and visible outcome, and the standards measurements. Omit tenant-specific identifiers, counts, configuration values, and per-record statuses from text and screenshots. Link redacted screenshots. Capture the tag, role, type, and computed bounds for the controls you checked. For a mutation, show that it survived a reload. For a read-only path, state that no setting or record changed. Name a missing fixture, an unavailable surface, or a product defect.

The [initial deployment pass](evidence/initial-pass.md) is the handover proof. A later scheduled pass adds its own evidence file. Do not rewrite a failed or blocked result into a pass.

On a scheduled pass, drive every mapped feature:

- clean: the journeys and the resolvable standards checks passed
- changed: this directory needs an update. At most one pull request, confined to `.factory/skills/verify-abos/`
- blocked: name the blocker and keep the evidence

Report a product regression with evidence. Leave the product change to the responsible pull request.

## Cleanup

Close dialogs, sign out, and close the browser context. Sign out from `summary[aria-label="Account menu"]`, then the Log out button in `details.shell-account`. Do not screenshot that open menu. It shows the account email. Delete only records, files, and settings this run created, and only through a documented control. Confirm the fixture and its cleanup path before writing. If cleanup is not available, do not create the record. Mark that action blocked. After sign-out, open `/health/integration-health/` and confirm the redirect to `/login/`.

## Helpers

The doctor script above is the only helper. It is executable. The Doctor section shows the invocation.
