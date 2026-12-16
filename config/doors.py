"""Shared-session parent for the Agora, Canopy, and Moab doors (OQ-G1)."""


def shared_cookie_domain(module_host: str, issuer_host: str) -> str:
    """Return `.<stack>.jstem.io` when both doors sit on that stack, otherwise "".

    A parent of only `jstem.io` is refused: that cookie would cross stacks.
    Local hosts never share a parent.
    """
    left = _labels(module_host)
    right = _labels(issuer_host)
    if not left or not right or left == right:
        return ""
    shared = []
    for a, b in zip(reversed(left), reversed(right)):
        if a != b:
            break
        shared.append(a)
    shared.reverse()
    if shared[-2:] != ["jstem", "io"] or len(shared) < 3:
        return ""
    if len(left) <= len(shared) or len(right) <= len(shared):
        return ""
    return "." + ".".join(shared)


def _labels(host: str) -> list[str]:
    host = (host or "").strip().lower()
    if not host or " " in host or host.startswith("["):
        return []
    return host.split(":")[0].strip(".").split(".")
