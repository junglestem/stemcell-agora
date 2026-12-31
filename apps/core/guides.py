"""Helpers the shared shell uses when a page renders. Nothing here is written back.

The schema dictionary walks the installed models. `steps_from_bpmn` turns one process
definition into an ordered step list. The workflow app calls it from its services seam
when the runbooks page renders.
"""
import xml.etree.ElementTree as ET

from django.apps import apps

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
        annotations = model.__dict__.get("field_documentation", {}) if documentation else {}
        fields = []
        for field in (*model._meta.concrete_fields, *model._meta.many_to_many):
            related = getattr(field, "related_model", None)
            note = annotations.get(field.name, {})
            fields.append({
                "name": field.name,
                "kind": field.get_internal_type(),
                "related": related._meta.label if related is not None else "",
                "null": bool(getattr(field, "null", False)),
                **({"key": ("abos", model._meta.label, field.name),
                    "plain_label": note.get("plain_label", "").strip() or str(field.verbose_name).strip(),
                    "gloss": note.get("plain_description", "").strip(),
                    "description": field.help_text,
                    "target_field": getattr(getattr(field, "target_field", None), "name", "")
                    if related is not None and not field.many_to_many else ""} if documentation else {}),
            })
        entries.append({
            "label": model._meta.label,
            "name": str(model._meta.verbose_name),
            "table": model._meta.db_table,
            "fields": fields,
            **({"plain_label": model.__dict__.get("plain_label", "").strip() or str(model._meta.verbose_name).strip(),
                "gloss": model.__dict__.get("plain_description", "").strip()} if documentation else {}),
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


def dictionary_sections(integrations, *, full):
    """Project the two data families into the same grouped index."""
    product = []
    for entry in schema_dictionary(documentation=True):
        label = entry["plain_label"]
        fields = []
        for field in entry["fields"]:
            if full or field["plain_label"]:
                fields.append({
                    "label": field["name"] if full else field["plain_label"],
                    "gloss": field["gloss"],
                    **({"technical": field} if full else {}),
                })
        if full or label:
            product.append({
                "label": label or entry["label"], "gloss": entry["gloss"], "fields": fields,
                **({"key": ("abos", entry["label"]), "identifier": entry["label"],
                    "table": entry["table"]} if full else {}),
            })
    sections = [{"label": "ABOS data", "entries": product}]
    for integration in integrations:
        entries = []
        for entity in integration.schema.entities:
            if not full and not entity.plain_label.strip():
                continue
            fields = []
            for field in entity.fields:
                if full or field.plain_label.strip():
                    fields.append({
                        "label": field.name if full else field.plain_label.strip(),
                        "gloss": field.plain_description.strip(),
                        **({"technical": {"kind": field.type, "related": field.ref,
                                          "description": field.description, "values": field.values,
                                          "key": ("integration", integration.key, entity.name, field.name)}}
                           if full else {}),
                    })
            entries.append({
                "label": entity.name if full else entity.plain_label.strip(),
                "gloss": entity.plain_description.strip(), "fields": fields,
                **({"key": ("integration", integration.key, entity.name),
                    "description": entity.description, "qualifier": entity.currency_field}
                   if full else {}),
            })
        relationships = []
        for relation in integration.schema.relationships:
            if full:
                relationships.append({"source": relation.source, "target": relation.target,
                                      "description": relation.description, "gloss": relation.plain_description})
            elif relation.plain_description.strip() and all(
                _plain_endpoint(integration.schema, end) for end in (relation.source, relation.target)
            ):
                relationships.append({"gloss": relation.plain_description.strip()})
        sections.append({
            "label": integration.plain_label.strip() or integration.display_name,
            "gloss": integration.plain_description.strip(), "entries": entries,
            "relationships": relationships,
            **({"description": integration.description, "notes": integration.schema.notes,
                "key": ("integration", integration.key)} if full else {}),
        })
    return sections


def projection_sections(integrations, *, full):
    """The published read-model shape, including paths and explicit origins."""
    sections = []
    for integration in sorted(integrations, key=lambda item: item.display_name.casefold()):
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
        if entries:
            sections.append({
                "key": integration.key,
                "label": integration.display_name,
                "entries": entries,
                "notes": integration.schema.notes,
            })
    return sections


def _plain_endpoint(schema, endpoint):
    entity_name, dot, field_name = endpoint.partition(".")
    entity = schema.entity(entity_name)
    return entity.plain_label.strip() and (not dot or entity.field(field_name).plain_label.strip())


def schema_sections(integrations, *, full):
    """Build groups and directed edges from visible declarations in each namespace."""
    product = schema_dictionary(documentation=True)
    models = {
        ("abos", row["label"]): {
            "label": row["label"] if full else row["plain_label"],
            "description": row["name"] if full else "",
            "gloss": row["gloss"],
        }
        for row in product if full or row["plain_label"]
    }
    endpoints = dict(models)
    edges = []
    for row in product:
        for field in row["fields"]:
            key = field["key"]
            if key[:2] in models and (full or field["plain_label"]):
                endpoints[key] = {
                    "label": ".".join(key[1:]) if full else field["plain_label"],
                }
                if field["related"]:
                    target = ("abos", field["related"])
                    if field["target_field"]:
                        target += (field["target_field"],)
                    edges.append((key, target, field["kind"], field["description"], field["gloss"]))
    sections = []
    for app_label in dict.fromkeys(key[1].split(".", 1)[0] for key in models):
        entries = {key: entry for key, entry in models.items() if key[1].startswith(app_label + ".")}
        sections.append({
            "label": apps.get_app_config(app_label).verbose_name,
            "entries": _schema_entries(entries, endpoints, edges, full=full),
        })
    for integration in integrations:
        label = integration.plain_label.strip() or integration.display_name
        if not full and not label.strip():
            continue
        prefix = ("integration", integration.key)
        entries = {}
        endpoints = {}
        edges = []
        for entity in integration.schema.entities:
            if not full and not entity.plain_label.strip():
                continue
            key = (*prefix, entity.name)
            entries[key] = endpoints[key] = {
                "label": entity.name if full else entity.plain_label.strip(),
                "description": entity.description if full else "",
                "gloss": entity.plain_description.strip(),
            }
            for field in entity.fields:
                if full or field.plain_label.strip():
                    field_key = (*key, field.name)
                    endpoints[field_key] = {
                        "label": ".".join(field_key[2:]) if full else field.plain_label.strip(),
                    }
                    if field.ref:
                        edges.append((field_key, (*prefix, *field.ref.split(".")), "Reference", "",
                                      field.plain_description.strip()))
        for relation in integration.schema.relationships:
            edges.append((
                (*prefix, *relation.source.split(".")), (*prefix, *relation.target.split(".")),
                "Declared relationship" if "." in relation.target else "Derivation",
                relation.description, relation.plain_description.strip(),
            ))
        if entries:
            sections.append({
                "label": label,
                "description": integration.description if full else "",
                "gloss": integration.plain_description.strip(),
                "entries": _schema_entries(entries, endpoints, edges, full=full),
            })
    return sections


def _schema_entries(entries, endpoints, edges, *, full):
    by_entity = {key: [] for key in entries}
    for source, target, kind, description, gloss in dict.fromkeys(edges):
        entity_key = source[:2] if source[0] == "abos" else source[:3]
        if entity_key not in by_entity or source not in endpoints or target not in endpoints:
            continue
        if full:
            by_entity[entity_key].append({
                "source": endpoints[source]["label"], "target": endpoints[target]["label"],
                "kind": kind, "description": description, "gloss": gloss,
            })
        elif gloss:
            by_entity[entity_key].append({"gloss": gloss})
    return [{**entry, "links": by_entity[key]} for key, entry in entries.items()]
