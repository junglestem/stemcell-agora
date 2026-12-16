"""Bind an upstream account, site, or project before a fact is given the integration's visibility.

``collector_integration.target_scope`` names the upstream identity this row is allowed to publish.
A record from any other account, site, or project is dropped before staging, so it never becomes
a fact on the integration's org node.

A source object that carries an identity must declare that same identity. A missing declaration,
or a declaration that disagrees with the object, is rejected. An object that names nothing is the
whole integration, and that is allowed only while the row itself names nothing.
"""

SCOPE_KEYS = ("account", "site", "project")

# Top-level fields that are an account or a site. Nested copies are not an identity: the adapter
# declares the identity it queried, and these fields have to agree with that declaration.
_PAYLOAD_FIELDS = (
    ("location_id", "site"),
    ("ownerId", "account"),
    ("RealmId", "account"),
    ("realmId", "account"),
    # Plaid's verified item. account_id is membership inside that item, not a second account.
    ("item_id", "account"),
)


def scope_values(target_scope, key):
    if not isinstance(target_scope, dict):
        return []
    raw = target_scope.get(key)
    if raw in (None, ""):
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [str(item) for item in items if item not in (None, "")]


def scope_allows(target_scope, record_scope, *, attempt=False, payload=None):
    """Whether this observation may be written on the integration's node.

    Bookkeeping for a failed attempt has no upstream identity. Every other row must declare each
    identity its payload names, and every declared identity must be listed on the row.
    """
    if attempt:
        return True
    valid, declared = _declared(record_scope)
    if not valid:
        return False
    valid, identities = _payload_identity(payload)
    if not valid:
        return False
    for key, value in identities.items():
        if declared.get(key) != value:
            return False
    if not declared:
        return not any(scope_values(target_scope, key) for key in SCOPE_KEYS)
    return all(value in scope_values(target_scope, key) for key, value in declared.items())


def _declared(record_scope):
    """(valid, mapping). An empty declaration is valid and names no identity."""
    if not record_scope:
        return True, {}
    if not isinstance(record_scope, dict):
        return False, {}
    found = {}
    for key, value in record_scope.items():
        if key not in SCOPE_KEYS or isinstance(value, (list, tuple, dict)) or value in (None, ""):
            return False, {}
        found[key] = str(value)
    return True, found


def _payload_identity(payload):
    """(valid, mapping). Two fields for one identity have to agree."""
    if not isinstance(payload, dict):
        return True, {}
    found = {}
    for field, key in _PAYLOAD_FIELDS:
        if field not in payload:
            continue
        value = payload[field]
        if value in (None, ""):
            continue
        if isinstance(value, (list, tuple, dict)):
            return False, {}
        text = str(value)
        if key in found and found[key] != text:
            return False, {}
        found[key] = text
    return True, found
