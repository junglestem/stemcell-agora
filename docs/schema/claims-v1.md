# Claims v1

The claim set carried by the OIDC ID token and `/userinfo`, and by every user row of the identity feed (`apps/oidc/claims.py`: one builder, so the three cannot disagree). A change to this shape is a new version, announced in [../sync-feed.md](../sync-feed.md) and [../oidc-clients.md](../oidc-clients.md) first.

```json
{
  "sub": "0c5e5d3a-0b1d-4a52-9d6a-4f3c2b1a0e9d",
  "email": "olive@acme.example",
  "name": "Olive Owner",
  "grants": {},
  "tier": "tenant_owner",
  "rights": {
    "view": ["9b21…", "c47e…", "d83a…"]
  }
}
```

| Claim | |
| --- | --- |
| `sub` | the user's permanent id (a UUID). Never reused, never changed; users are deactivated, never deleted. Key everything by it. |
| `email`, `name` | display and contact. Email can change; `sub` cannot. A pseudonymized user keeps the `sub`. |
| `tier` | the highest tier the user holds, or `""` (empty string) when the audience does not reach them (never `null`: a JWT library rejects a null claim value). Tenant side, highest first: `tenant_owner`, `tenant_admin`, `site_manager`, `site_user`. Client side: `client_manager`, `client_site_user`. An account is one side or the other. |
| `rights` | `{verb: [node id, …]}` with the verbs `view`, `update`, `create`, `delete`: the nodes at which the user may do that. **Effective and expanded:** computed from the user's effective `data.*` permissions after inheritance (a grant at the corporate node covers every active site and client site below it), the tenant-wide read a tenant account has (`tenant_read`), and the client read-only cut-down, so a per-user `right_*` override shows up here like any role. A verb the audience may not use is absent. `{}` when the audience does not reach the user. |
| `grants` | `{role key: [node id, …]}`, **legacy**: the audience's own stored roles (`canopy.*`, `moab.*`), expanded the same way. Nothing can grant those roles any more, and a stored row adds no node to `rights` and entitles nobody. Kept so a consumer that still reads it keeps working; new code reads `tier` and `rights`. |

Rules:

- **One policy path, one builder.** `tier` and `rights` are the output of the same permission model the Agora console uses (`apps/access`), expanded once by `apps/oidc/claims.py`, and carried identically in the ID token, `/userinfo` and the `users[]` rows of the feed and the push. Authorization in a consumer is a string match: `node_id in rights[verb]`. A consumer never walks the tree and never expands inheritance.
- **Audience projection** (Option A, owner ruling Dec 9, 2026). Canopy's reach is the **tenant owner and the tenant administrator**, and the rights it is shown are **`view` only**: the nodes they can read (every node of the tenant, client companies and sites included). Site managers, site users and client users are **absent from Canopy**: `tier` `""`, `rights` `{}`, no entitlement. Moab's reach is **every tier with at least read access**, the client tiers included (a client manager sees their company's sites, a client site user their assigned sites), restricted to the nodes the user can read, **`view` only**: no write verb ever appears in either audience's `rights`. The tenant owner is in both: the seat holds every permission, bootstrap grants it nothing else, and nobody may grant it anything later. A stored `moab.*` or `canopy.*` row adds no node.
- **Entitlement follows reach.** A user is entitled to an audience exactly when `tier` is not empty there. The password grant, the reset endpoints and the feed's `password_hash` all use that test; an empty `grants` map never withholds it.
- **Per-audience filtering of `grants`.** `grants` holds only the audience's own roles (`moab.*` for Moab, `canopy.*` for Canopy). The kernel module (`agora.*`) is never an audience: its role keys never appear in any token or feed. `tier` and `rights` carry the effect of those roles, not their keys.
- **Inactive means empty.** A deactivated user, a user whose membership in the node's tenant ended, and grants on a retired node or tenant all yield no entry (`tier` `""`, `rights` `{}`). A newly created site appears in the next token of a corporate-level holder with no re-grant; revocation shows in the next token.
- **Size.** `rights` is O(verbs shown × sites): about 4 KB per verb at 100 sites (UUID node ids), and both audiences are shown one verb. Fine for tens of sites; plan a size alarm before hundreds.
- **Role keys** are `<module>.<role>` from the central catalog (`apps/access/catalog.toml`), a repo file changed by pull request. The `canopy.*` and `moab.*` keys stay defined only so rows stored before Option A are still read into `grants`; no role may grant them and they are not migrated. See [../consumer-contract.md](../consumer-contract.md).
- **Matching** is a string comparison: `node_id in rights[verb]`. A relying party does not traverse the org tree.
- **Compatibility.** `tier` and `rights` are additive: a consumer that ignores them sees the v1 shape it already had. Discovery's `claims_supported` lists them.
