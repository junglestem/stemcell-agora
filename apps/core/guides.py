"""Get Help pages that are read from the running deployment, not from a stored copy.

The schema dictionary walks the installed models when the page renders. Runbooks walk the
published process definitions the same way. Nothing here is written back.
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


def runbooks():
    """The latest published version of each process, read when the page renders."""
    if not apps.is_installed("apps.workflow"):
        return []
    from apps.workflow.models import ProcessDefinition

    latest = {}
    published = ProcessDefinition.objects.filter(status=ProcessDefinition.PUBLISHED).order_by("key", "-version")
    for row in published:
        latest.setdefault(row.key, row)
    books = []
    for key in sorted(latest):
        row = latest[key]
        books.append({
            "key": row.key,
            "version": row.version,
            "process_id": row.process_id,
            "steps": steps_from_bpmn(row.bpmn_xml),
            "readable": bool(row.bpmn_xml.strip()),
        })
    return books
