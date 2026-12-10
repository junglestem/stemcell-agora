# Operations / Units, Containers & Patterns (issue #52)

Units and measures are application configuration. They moved out of Canopy: **Agora authors them, the suite's other stacks read them** (the same direction as sites: Agora provides, Canopy binds and reads, never authors). Code: `apps/units`; pages: the **Units** section of the console (`/units/`).

## What it is

| Entity | What it holds |
| --- | --- |
| **Unit** | What a quantity is measured in: `code` (the stable key consumers bind to; lowercase letters, digits, underscores; never changes), `name`, `name_plural`, `symbol`, `active`. |
| **Container** | A vessel type that holds a **default amount of one unit** (a drum holds 55 gal): `code`, `name`, `unit`, `default_amount`, `active`. The code and the unit never change. |
| **Pattern** | How a quantity is formatted and validated for one **(context, unit[, container])**: `int_digits` (1-12), `scale` (decimal places, 0-6), `step`, `min_value`, `max_value` (null = as much as the width allows), `grouping`. The `nn.d` mask is a derived display, never stored. |

`context` is a free code naming where a quantity is entered or shown (`default`, `fill`, `threshold`, `total`, or one a module defines). One table; patterns are never columns on a unit or container.

### The override rule

For `(context, unit, container)` the pattern is, in order:

1. the **container's own** pattern for that context, else
2. the **unit's** pattern for that context, else
3. the **unit's `default`** pattern.

A unit is created together with its default pattern and that pattern cannot be deleted, so rule 3 always resolves. Nothing falls back to a built-in pattern. A container measured in another unit is invalid. `apps.units.services.resolve_pattern(tenant, context, unit, container=None)` is the one implementation; tests: `apps/units/tests/test_units.py` (`PatternOverrideRuleTests`).

Consistency rules, enforced in the service and (where a row can express it) by database constraints: a unit has one pattern per context and one per (context, container); `min_value >= 0`, `step > 0`, `max_value >= min_value`; every number fits the pattern's width and has at most `scale` decimal places; a **container's default amount must fit the pattern it resolves to for the `fill` context** (the amount a container fills with), so a pattern change or delete that would strand a container default is refused and says which container.

Units and containers are **retired** (`active: false`), never deleted: a retired row leaves the pickers and still resolves for records that carry it. A retired unit cannot have active containers. Only a pattern row can be deleted (not a unit's default). Every change writes an audit entry in the same transaction (`unit.*`, `container.*`, `pattern.*`, `units.seed`), shown in the console's Audit page.

## Who may view and who may author

Built on the grant machinery as it stands: two permissions in the central catalog (`apps/access/catalog.toml`), checked at the tenant's corporate node.

| Permission | Held by | Lets the holder |
| --- | --- | --- |
| `units.view` | `agora.tenant_owner`, `agora.tenant_admin` | open the Units section and its pages (read-only) |
| `units.manage` | `agora.tenant_owner` **only** | add, edit, retire and restore units and containers, save and delete patterns, load the starter set |

A tenant administrator therefore gets the read-only view the permissions model (#48) asks for, and authoring is the tenant owner's (the jungleSTEM-side seat). Anyone else (a site-scoped administrator, a locations or app-role holder) gets a 404 on every Units route. Every service write re-checks `units.manage` regardless of what the page showed, writes by a viewer change nothing and leave no audit row (`AuthorVersusReadBoundaryTests`, `apps/console/tests/test_units_pages.py`).

The #48 permissions model dropped the old catalog invariant "an identity-class role carries only `identity.*` permissions" (administrators now hold business-data and configuration permissions by design), so the `CONFIG_PREFIXES` allowance this page once described is gone; `units.view` and `units.manage` are ordinary catalog permissions (the owner carries both, the tenant administrator `units.view`; the site manager carries neither).

**Where #48's model slots in.** #48 defines tiers (jungleSTEM user / tenant owner, tenant admin, site manager, ...) and a read-only "application configuration" bucket that will also hold status definitions, workflows, rules, alert and gateway config. The #48 landing mapped the two names as shipped in #52: `units.manage` is the tenant owner's alone and `units.view` is the tenant administrator's (the site manager carries neither), and the Units pages check at the corporate node. The `UNITS`-style checks in `apps/units/services.py` (`VIEW`, `MANAGE`) and the console's `units_scope` needed no change. Nothing in `apps/units` knows about tiers; it only asks `access` for the two permissions.

## The read path for consumer stacks (Canopy, Moab)

**A pull endpoint on the same sync credential as the identity feed.** `GET {issuer}/sync/v1/reference/units`, authenticated with a registered sync client's `client_credentials` token carrying `sync:read` (exactly the credential and scope Canopy already uses for `/sync/v1/feed`; no new client, no new scope). A user's token, a web client's, or a token without `sync:read` gets 401/403. The endpoint is read-only (405 for any write method).

- It returns the **whole document** for the stack's tenant, current at call time, in a stable order. It is small (dozens of rows), so there is no cursor and nothing to replay.
- The three sets (units, containers, patterns) are read from one database snapshot (REPEATABLE READ, read only), so the document is always internally consistent: every pattern names a unit and container that is in the same document, however writes interleave with the read.
- `etag` (also the `ETag` header) is a hash of the content: it changes exactly when the data does. Send it back as `If-None-Match` and get `304` with no body when nothing changed.
- Inactive units and containers are included with `active: false`, because they still resolve for records that carry them.
- **Consumers apply the override rule themselves** from the `patterns` list (the rule above); the document carries the rows, not their resolution.
- Decimals are plain strings, never floats or exponent notation.

How a consumer should use it: fetch on boot and on a schedule (revalidating with `If-None-Match` is cheap), keep the last good copy, and keep serving it when Agora is unreachable, the same posture as the identity cache. Canopy binds to unit and container **codes**; it never writes them. Inside Agora, modules call `apps.units.services` (`resolve_pattern`, `reference_snapshot`) directly.

Not built, by design for now: **push-on-change** for reference data (identity changes are pushed; unit changes are rare configuration edits, and revalidation is one conditional GET). If Canopy needs it, the existing push worker and its NOTIFY wake-up are the place to extend; file it on this issue.

```json
{
  "version": 1,
  "tenant": "0b5c…",
  "etag": "9f2c…",
  "units": [{"code": "gal", "name": "Gallon", "name_plural": "Gallons", "symbol": "gal", "active": true}],
  "containers": [{"code": "drum", "name": "Drum", "unit": "gal", "default_amount": "55", "active": true}],
  "patterns": [
    {"context": "default", "unit": "gal", "container": null, "int_digits": 6, "scale": 1, "step": "1", "min_value": "0.1", "max_value": null, "grouping": true},
    {"context": "fill", "unit": "gal", "container": "drum", "int_digits": 3, "scale": 0, "step": "1", "min_value": "1", "max_value": "60", "grouping": false}
  ]
}
```

(`apps/oidc/tests/test_reference_units.py` checks this example has the live document's keys.)

## The starter set

`apps/units/starter.toml` is the **generic** reference set as template data: the set Canopy carries today (unit `gal`, containers `drum` = 55 and `bucket` = 5, patterns `default` / `fill` / `threshold` / `total`). It is only ever **copied** into the instance's own rows:

- `manage.py seed_units` (deploy time, after `bootstrap_tenant`; actor-less and audited like it), or the **Load the starter set** button on the Units page (tenant owner), which appears only while the tenant has no units.
- It does nothing once the tenant has any unit, so an instance that adjusted, retired or deleted a template row is never put back.
- From then on the rows are ordinary: the instance adjusts, adds and retires them in the console. **Client-specific units, containers and patterns are authored in the deployed instance and never land in this repo.**
