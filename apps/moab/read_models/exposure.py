"""Composer exposure derived from what each poller emits.

Every dataset ``poll`` passes to ``Record`` is in exactly one bucket: an entity
on the registered composer schema, or this exclusion registry with a reason.
The declaration ``DATASETS`` has to name that same set. The check fails when
a dataset is in neither bucket, in both, or when emission and the declaration
disagree. The health badge counts datasets that have stored facts against the
registered schema. The contract keeps counting emission.
"""
EXCLUSIONS = {
    ("meta", "insight_failure"): "Failed reads are collector health evidence.",
    ("analytics", "report_page"): (
        "Verbatim Data API response pages include nested rows, headers, and quota diagnostics. "
        "Stable report rows are exposed through their typed entities."
    ),
    ("analytics", "report_metadata"): (
        "Property-specific dimension and metric definitions drive acquisition, rather than reporting facts."
    ),
    ("analytics", "property"): (
        "Failure marker for a property poll that did not report. There is no settled payload to project."
    ),
}


def withholds_empty_object(payload):
    """True when a payload is still an empty object and has no scalar to project.

    stat_dpi and stat_sitedpi left the exclusion list when their typed reads
    started staging detail rows. The poller does not settle ``{}`` for those
    reads: an empty object becomes an empty observation. A current fact that
    is still ``{}``, or a report row that is only rollout identity, stays in
    place because that observation is a different dataset. The composer page
    drops a row with no typed scalar before it counts. This predicate remains
    the fixture check that ``{}`` itself is not detail.
    """
    return payload == {}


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


def dataset_badges(staged_by_key):
    """One E8c badge per integration: datasets staged N / exposed M.

    ``staged_by_key`` maps an integration to the dataset names that have stored
    facts. Exposed is the registered schema. A newly stored dataset changes N
    whether or not the poller catalog names it.
    """
    exposed, _unmapped = _schema_exposure()
    badges = {}
    for key in set(exposed) | set(staged_by_key):
        have = set(staged_by_key.get(key) or ())
        shown = set(exposed.get(key) or ())
        badges[key] = {
            "slug": "datasets",
            "label": "Datasets",
            "value": f"staged {len(have)} / exposed {len(shown)}",
            "tone": "positive" if have == shown else "info",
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


def entity_datasets(integration):
    """Map registered entities to their collector dataset, if bound."""
    from apps.moab.read_models.staged import PROJECTIONS
    from apps.moab.read_models.websites import DATASET_OF, KEY as WEBSITES

    if integration.key == WEBSITES:
        return {entity.name: DATASET_OF.get(entity.name) for entity in integration.schema.entities}
    book = PROJECTIONS.get(integration.key, {})
    return {entity.name: book.get(entity.name, (None,))[0] for entity in integration.schema.entities}


def _schema_exposure():
    from apps.moab import integrations
    from apps.moab.read_models.staged import DERIVED_PROJECTIONS

    exposed = {}
    unmapped = []
    for integration in integrations.catalog():
        datasets = set()
        for entity, dataset in entity_datasets(integration).items():
            if dataset:
                datasets.add(dataset)
            elif entity not in DERIVED_PROJECTIONS.get(integration.key, {}):
                unmapped.append((integration.key, entity))
        exposed[integration.key] = datasets
    return exposed, unmapped
