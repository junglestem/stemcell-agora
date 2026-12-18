from uuid import UUID
from dataclasses import dataclass

DOMAINS = ("devops", "finance", "prism", "canopy")


@dataclass(frozen=True)
class Scope:
    """What one viewer may see. Built by `access`, consumed by everyone else (plain data, no behaviour
    that needs another app)."""

    role: str
    read_domains: frozenset
    write_domains: frozenset = frozenset()
    can_check_now: bool = False
    owner_sub: str = ""  # the viewer's own Agora `sub` (empty for nobody signed in): what makes a per-user source (an uploaded document, #321) readable by its owner and nobody else

    operations_read_nodes: frozenset[UUID] = frozenset()

    integration_keys: frozenset[str] = frozenset()
    fact_grants: frozenset = frozenset()

    def can_read(self, domain: str) -> bool:
        return domain in self.read_domains
