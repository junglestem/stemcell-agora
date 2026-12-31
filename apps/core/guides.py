"""Helpers the shared shell uses when a page renders. Nothing here is written back.

The schema dictionary walks the installed models. `steps_from_bpmn` turns one process
definition into an ordered step list. The workflow app calls it from its services seam
when the runbooks page renders.
"""
import xml.etree.ElementTree as ET

from django.apps import apps

from .schema_diagram import layout_schema_diagram

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
NS = {"bpmn": BPMN}
STEP_KINDS = {
    "startEvent": "Start",
    "endEvent": "End",
    "userTask": "Person",
    "serviceTask": "Automatic",
    "exclusiveGateway": "Decision",
    "parallelGateway": "Parallel",
    "inclusiveGateway": "Inclusive",
    "eventBasedGateway": "Wait for one",
    "intermediateCatchEvent": "Wait",
    "intermediateThrowEvent": "Send",
    "boundaryEvent": "Boundary",
    "callActivity": "Call",
    "scriptTask": "Script",
    "businessRuleTask": "Rule",
    "manualTask": "Manual",
    "task": "Task",
    "subProcess": "Subprocess",
    "receiveTask": "Receive",
    "sendTask": "Send",
}


def schema_dictionary(*, documentation=False):
    """One entry per installed product model, in label order. Reverse relations are omitted."""
    entries = []
    for model in apps.get_models():
        if not model.__module__.startswith("apps."):
            continue
        fields = []
        for field in (*model._meta.concrete_fields, *model._meta.many_to_many):
            related = getattr(field, "related_model", None)
            fields.append({
                "name": field.name,
                "kind": field.get_internal_type(),
                "related": related._meta.label if related is not None else "",
                "null": bool(getattr(field, "null", False)),
                **({"key": ("abos", model._meta.label, field.name),
                    "description": field.help_text,
                    "primary_key": field.primary_key,
                    "unique": field.unique,
                    "target_field": getattr(getattr(field, "target_field", None), "name", "")
                    if related is not None and not field.many_to_many else ""} if documentation else {}),
            })
        entries.append({
            "label": model._meta.label,
            "name": str(model._meta.verbose_name),
            "table": model._meta.db_table,
            "fields": fields,
        })
    entries.sort(key=lambda entry: entry["label"])
    return entries


def steps_from_bpmn(xml_text):
    """Ordered steps of one process, following sequence flows from each start event."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    process = root.find("bpmn:process", NS)
    if process is None:
        return []
    nodes = {}
    for child in list(process):
        tag = child.tag.rsplit("}", 1)[-1]
        if tag not in STEP_KINDS or not child.get("id"):
            continue
        nodes[child.get("id")] = {
            "name": child.get("name") or child.get("id"),
            "kind": STEP_KINDS[tag],
        }
    outgoing = {}
    incoming = set()
    for flow in process.findall("bpmn:sequenceFlow", NS):
        source, target = flow.get("sourceRef"), flow.get("targetRef")
        if source and target:
            outgoing.setdefault(source, []).append(target)
            incoming.add(target)
    starts = [node_id for node_id, node in nodes.items() if node["kind"] == "Start"]
    if not starts:
        starts = [node_id for node_id in nodes if node_id not in incoming]
    ordered = []
    seen = set()
    queue = list(starts)
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        if current in nodes:
            ordered.append(nodes[current])
        for nxt in outgoing.get(current, []):
            if nxt not in seen:
                queue.append(nxt)
    for node_id, node in nodes.items():
        if node_id not in seen:
            ordered.append(node)
    return ordered


def _catalog_groups(abos_sections, integration_sections):
    return [
        {"label": "Agora Business Operating System (ABOS)", "sections": abos_sections},
        {
            "label": "Application Integrations",
            "sections": sorted(integration_sections, key=lambda section: section["label"].casefold()),
        },
    ]


def dictionary_sections(integrations):
    """Project the two data families into the same grouped index."""
    product = [
        {
            "label": entry["label"], "table": entry["table"],
            "fields": [{**field, "label": field["name"]} for field in entry["fields"]],
        }
        for entry in schema_dictionary(documentation=True)
    ]
    sections = []
    for integration in integrations:
        entries = []
        for entity in integration.schema.entities:
            entries.append({
                "label": entity.name,
                "description": entity.description,
                "qualifier": entity.currency_field,
                "fields": [
                    {"label": field.name, "kind": field.type, "related": field.ref,
                     "description": field.description, "values": field.values, "origin": field.origin}
                    for field in entity.fields
                ],
            })
        sections.append({
            "key": integration.key,
            "label": integration.display_name,
            "description": integration.description,
            "notes": integration.schema.notes,
            "entries": entries,
            "relationships": integration.schema.relationships,
        })
    return _catalog_groups([{"entries": product}], sections)


def projection_sections(integrations):
    """The published read-model shape, including paths and explicit origins."""
    sections = []
    for integration in integrations:
        entries = []
        for entity in sorted(integration.schema.entities, key=lambda item: item.name):
            if not entity.dataset:
                continue
            entries.append({
                "label": entity.name,
                "dataset": entity.dataset,
                "description": entity.description,
                "fields": entity.fields,
            })
        sections.append({
            "key": integration.key,
            "label": integration.display_name,
            "entries": entries,
            "notes": integration.schema.notes if entries else (),
        })
    return _catalog_groups([], sections)


def schema_sections(integrations):
    """Build groups and directed edges from the declarations in each namespace."""
    product = schema_dictionary(documentation=True)
    models = {
        ("abos", row["label"]): {"label": row["label"], "description": row["name"], "fields": row["fields"]}
        for row in product
    }
    endpoints = dict(models)
    edges = []
    for row in product:
        for field in row["fields"]:
            key = field["key"]
            endpoints[key] = {"label": ".".join(key[1:])}
            if field["related"]:
                target = ("abos", field["related"])
                if field["target_field"]:
                    target += (field["target_field"],)
                edges.append((key, target, field["kind"], field["description"]))
    # The text and diagram share these edges, including the documented endpoint boundary.
    abos_edges = [edge for edge in dict.fromkeys(edges) if edge[1] in endpoints]
    abos_sections = []
    for app_label in dict.fromkeys(key[1].split(".", 1)[0] for key in models):
        entries = {key: entry for key, entry in models.items() if key[1].startswith(app_label + ".")}
        abos_sections.append({
            "label": apps.get_app_config(app_label).verbose_name,
            "entries": _schema_entries(entries, endpoints, abos_edges),
        })
    sections = []
    for integration in integrations:
        prefix = ("integration", integration.key)
        entries = {}
        endpoints = {}
        edges = []
        for entity in integration.schema.entities:
            key = (*prefix, entity.name)
            entries[key] = endpoints[key] = {"label": entity.name, "description": entity.description}
            for field in entity.fields:
                field_key = (*key, field.name)
                endpoints[field_key] = {"label": ".".join(field_key[2:])}
                if field.ref:
                    edges.append((field_key, (*prefix, *field.ref.split(".")), "Reference", ""))
        for relation in integration.schema.relationships:
            edges.append((
                (*prefix, *relation.source.split(".")), (*prefix, *relation.target.split(".")),
                "Declared relationship" if "." in relation.target else "Derivation", relation.description,
            ))
        sections.append({
            "key": integration.key,
            "label": integration.display_name,
            "description": integration.description if entries else "",
            "entries": _schema_entries(entries, endpoints, dict.fromkeys(edges)),
        })
    groups = _catalog_groups(abos_sections, sections)
    if abos_sections:
        groups[0]["diagram"] = layout_schema_diagram(abos_sections, abos_edges)
    return groups


def _schema_entries(entries, endpoints, edges):
    by_entity = {key: [] for key in entries}
    for source, target, kind, description in edges:
        entity_key = source[:2] if source[0] == "abos" else source[:3]
        if entity_key not in by_entity or source not in endpoints or target not in endpoints:
            continue
        by_entity[entity_key].append({
            "source": endpoints[source]["label"], "target": endpoints[target]["label"],
            "kind": kind, "description": description,
        })
    return [{**entry, "links": by_entity[key]} for key, entry in entries.items()]
