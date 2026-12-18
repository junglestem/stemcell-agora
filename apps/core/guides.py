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


def schema_dictionary():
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
