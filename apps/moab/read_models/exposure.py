"""Composer exposure derived from what each poller emits.

Every dataset ``poll`` passes to ``Record`` is in exactly one bucket: an entity
on the registered composer schema, or this exclusion registry with a reason.
The declaration ``DATASETS`` has to name that same set. The check fails when
a dataset is in neither bucket, in both, or when emission and the declaration
disagree. The health badge counts the same staged and exposed sets.
"""
EXCLUSIONS = {
    ("analytics", "property"): (
        "Failure marker for a property poll that did not report. There is no settled payload to project."
    ),
    ("cpanel", "dns_zone"): (
        "Failure marker when a zone cannot be parsed. Settled zone lines are staged as dns_record."
    ),
    ("prism", "influx_readings"): (
        "Influx path cut by owner ruling. The window record is not a composer binding."
    ),
    ("prism", "influx_newest"): (
        "Influx path cut by owner ruling. The newest-point marker is not a composer binding."
    ),
}


def exposure_problems():
    """Names of emitted datasets that are not exactly one of exposed or excluded."""
    from apps.moab.read_models.staged import PROJECTIONS

    staged, problems = _staged()
    exposed, unmapped = _schema_exposure()
    for key, entity in unmapped:
        problems.append(f"{key}.{entity}: registered entity has no dataset mapping")

    for (key, dataset), reason in sorted(EXCLUSIONS.items()):
        if not str(reason).strip():
            problems.append(f"{key}.{dataset}: exclusion has no reason")
        if dataset not in staged.get(key, ()):
            problems.append(f"{key}.{dataset}: exclusion is not a staged dataset")

    for key, entities in PROJECTIONS.items():
        seen = {}
        for entity, (dataset, spec) in entities.items():
            if dataset in seen:
                problems.append(f"{key}.{dataset}: two projections ({seen[dataset]} and {entity})")
            seen[dataset] = entity
            if not str(spec).strip():
                problems.append(f"{key}.{dataset}: projection has no scalar fields")
            if dataset not in staged.get(key, ()):
                problems.append(f"{key}.{dataset}: projection is not a staged dataset")
    for key, datasets in exposed.items():
        if key in PROJECTIONS:
            continue
        for dataset in sorted(datasets - staged.get(key, set())):
            problems.append(f"{key}.{dataset}: projection is not a staged dataset")

    for key, names in staged.items():
        shown = exposed.get(key)
        if shown is None:
            problems.append(f"{key}: no projection book for the collector catalog")
            shown = set()
        held = {dataset for name, dataset in EXCLUSIONS if name == key}
        for dataset in sorted(names - shown - held):
            problems.append(f"{key}.{dataset}: staged dataset is neither exposed nor excluded")
        for dataset in sorted(shown & held):
            problems.append(f"{key}.{dataset}: staged dataset is both exposed and excluded")
    return problems


def coverage_map():
    """``{integration: (staged_count, exposed_count)}`` from emission and the registered schema."""
    staged, _problems = _staged()
    exposed, _unmapped = _schema_exposure()
    return {key: (len(names), len(names & exposed.get(key, set()))) for key, names in staged.items()}


def dataset_badges():
    """One E8c badge per integration: datasets staged N / exposed M."""
    badges = {}
    for key, (staged, exposed) in coverage_map().items():
        tone = "positive" if staged == exposed else "info"
        badges[key] = {
            "slug": "datasets",
            "label": "Datasets",
            "value": f"staged {staged} / exposed {exposed}",
            "tone": tone,
        }
    return badges


def _staged():
    """Datasets each poller emits, and where that set disagrees with its catalog."""
    from apps.commondata.services import collector_emission

    staged = {}
    problems = []
    for key, row in collector_emission().items():
        emitted, names, unread = row["emitted"], row["declared"], row["unread"]
        if unread:
            problems.append(f"{key}: poller emission could not be read ({'; '.join(unread)})")
            staged[key] = set(names) | set(emitted)
            continue
        staged[key] = set(emitted)
        for dataset in sorted(set(emitted) - set(names)):
            problems.append(f"{key}.{dataset}: poller emits a dataset that is not in its catalog")
        for dataset in sorted(set(names) - set(emitted)):
            problems.append(f"{key}.{dataset}: catalog names a dataset the poller does not emit")
    return staged, problems


def _schema_exposure():
    """Datasets bound to an entity that is actually on the registered schema.

    Websites keeps its own schema. A dataset counts only when one of that
    schema's entities maps to it. Removing the entity drops the dataset even
    if the mapping table still names it.
    """
    from apps.moab import integrations
    from apps.moab.read_models.staged import PROJECTIONS
    from apps.moab.read_models.websites import DATASET_OF, KEY as WEBSITES

    exposed = {}
    unmapped = []
    for integration in integrations.catalog():
        datasets = set()
        book = None if integration.key == WEBSITES else PROJECTIONS.get(integration.key)
        for entity in integration.schema.entities:
            if integration.key == WEBSITES:
                dataset = DATASET_OF.get(entity.name)
            elif book is not None:
                binding = book.get(entity.name)
                dataset = binding[0] if binding else None
            else:
                dataset = None
            if not dataset:
                unmapped.append((integration.key, entity.name))
            else:
                datasets.add(dataset)
        exposed[integration.key] = datasets
    return exposed, unmapped
