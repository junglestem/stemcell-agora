"""Bind an upstream account, site, or project before a fact is given the integration's visibility.

``collector_integration.target_scope`` names the upstream identity this row is allowed to publish.
A record from any other account, site, or project is dropped before staging, so it never becomes
a fact on the integration's org node.
"""

SCOPE_KEYS = ("account", "site", "project")


def scope_values(target_scope, key):
    if not isinstance(target_scope, dict):
        return []
    raw = target_scope.get(key)
    if raw in (None, ""):
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [str(item) for item in items if item not in (None, "")]


def scope_allows(target_scope, record_scope, *, attempt=False):
    """A collector bookkeeping row has no upstream identity.

    Any other row is visible on the integration's node only when every upstream identity it names
    is listed in ``target_scope``. A row that names nothing is the whole integration, and that is
    allowed only while the integration itself names nothing.
    """
    if attempt:
        return True
    bound = any(scope_values(target_scope, key) for key in SCOPE_KEYS)
    if not record_scope:
        return not bound
    if not isinstance(record_scope, dict):
        return False
    for key, value in record_scope.items():
        if key not in SCOPE_KEYS or str(value) not in scope_values(target_scope, key):
            return False
    return True
