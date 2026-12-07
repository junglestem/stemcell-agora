"""Role catalog: a repo file, per the report (§2.7). Role key -> module is the whole schema in the spike."""

ROLES = {
    "moab.owner": "moab",
    "moab.operator": "moab",
    "moab.viewer": "moab",
    "canopy.operator": "canopy",
    "canopy.viewer": "canopy",
}


def module_of(role: str) -> str:
    return ROLES[role]
