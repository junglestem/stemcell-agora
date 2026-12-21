"""Datasets each collector poller declares.

A poller declares ``DATASETS``. The exposure contract reads the datasets ``poll``
passes to ``Record`` and fails when that set and this declaration differ. A name
in either set, and nowhere on the registered schema or the exclusion list, is an
omission.
"""
from apps.commondata.collector.pollers import REGISTRY


def datasets():
    """``{integration_key: frozenset[dataset]}`` for every registered poller."""
    found = {}
    missing = []
    for key, module in REGISTRY.items():
        declared = getattr(module, "DATASETS", None)
        if not declared:
            missing.append(key)
            continue
        found[key] = frozenset(declared)
    if missing:
        raise RuntimeError("collector pollers without DATASETS: " + ", ".join(missing))
    return found
