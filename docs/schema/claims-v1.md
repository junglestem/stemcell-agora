# Claims v1

The claim set carried by the OIDC ID token and `/userinfo`, and by every user row of the identity feed (`apps/oidc/claims.py`: one builder, so the three cannot disagree). A change to this shape is a new version, announced in [../sync-feed.md](../sync-feed.md) and [../oidc-clients.md](../oidc-clients.md) first.

```json
{
  "sub": "0c5e5d3a-0b1d-4a52-9d6a-4f3c2b1a0e9d",
  "email": "olive@acme.example",
  "name": "Olive Owner",
  "grants": {
    "moab.operator": ["9b21…", "c47e…"],
    "moab.viewer":   ["c47e…"]
  }
}
```

| Claim | |
| --- | --- |
| `sub` | the user's permanent id (a UUID). Never reused, never changed; users are deactivated, never deleted. Key everything by it. |
| `email`, `name` | display and contact. Email can change; `sub` cannot. A pseudonymized user keeps the `sub`. |
| `grants` | `{role key: [node id, …]}`. **Effective and expanded:** a role held at a corporate node is listed at every active site below it, never above or beside it. A role reached by two paths appears once. No deny rules exist. |

Rules:

- **Per-audience filtering.** A token issued to the Moab client holds only `moab.*` roles; Canopy's holds only `canopy.*`. The platform module (`agora.*`) is never an audience: platform and tenant-administration roles never appear in any token or feed.
- **Inactive means empty.** A deactivated user, a user whose membership in the node's tenant ended, and grants on a retired node or tenant all yield no entry. A newly created site appears in the next token of a corporate-level holder with no re-grant; revocation shows in the next token.
- **Size.** The claim is O(roles × sites): about 4 KB per role at 100 sites (UUID node ids). Fine for tens of sites; plan a size alarm before hundreds.
- **Role keys** are `<module>.<role>` from the central catalog (`apps/access/catalog.toml`), a repo file changed by pull request. Canopy's keys (`canopy.admin`, `canopy.manager`, `canopy.viewer`) are confirmed against Canopy's own roles; Moab's `owner` and `operator` are confirmed and `moab.viewer` is a placeholder until the Moab cutover. See [../consumer-contract.md](../consumer-contract.md).
- **Matching** is a string comparison: `node_id in grants[role]`. A relying party does not traverse the org tree.
