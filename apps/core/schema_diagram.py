"""Deterministic SVG coordinates for the wiki's existing ABOS schema graph."""
from collections import Counter

# Match the shell's 12/16 data type, 16/24 heading type and spacing steps.
ROW = 16
HEADER = 32
PAD = 16
PORT = 24
LANE = 16


def layout_schema_diagram(sections, edges):
    """Stack app containers and route edges through lanes to the right of the boxes."""
    port_counts = Counter(key[1] for edge in edges for key in edge[:2])
    nodes = {}
    groups = []
    y = PAD
    for section in sections:
        group_top = y
        y += HEADER
        group_nodes = []
        for entry in section["entries"]:
            field_rows = [
                {
                    **field,
                    "y": y + HEADER + index * ROW + 12,
                    "marker": " ".join(mark for mark, enabled in (
                        ("PK", field["primary_key"]),
                        ("FK", field["kind"] in ("ForeignKey", "OneToOneField")),
                    ) if enabled),
                }
                for index, field in enumerate(entry["fields"])
            ]
            height = HEADER + max(len(field_rows) * ROW + PAD, port_counts[entry["label"]] * PORT)
            node = {
                "label": entry["label"],
                "y": y,
                "header_y": y + 22,
                "height": height,
                "fields": field_rows,
            }
            nodes[node["label"]] = node
            group_nodes.append(node)
            y += height + PAD
        groups.append({
            "label": section["label"],
            "y": group_top,
            "label_y": group_top + 22,
            "height": y - group_top,
            "nodes": group_nodes,
        })
        y += PAD

    fields = [field for node in nodes.values() for field in node["fields"]]
    # The 12px monospace identifiers advance less than 8px per character.
    name_width = max([len(field["name"]) for field in fields], default=0) * 8
    type_width = max([len(field["kind"]) for field in fields], default=0) * 8
    box_x = 2 * PAD
    field_x = box_x + PAD
    type_x = field_x + name_width + PAD
    marker_x = type_x + type_width + PAD
    box_width = max(marker_x + 56 - box_x, max(map(len, nodes)) * 10 + 2 * PAD)
    right = box_x + box_width
    label_x = right + PORT
    lanes_x = label_x + max((len(edge[2]) for edge in edges), default=0) * 8 + PAD
    field_by_key = {field["key"]: field for field in fields}
    used_ports = Counter()
    lanes = []
    connections = []

    for source, target, kind, _ in edges:
        ys = []
        for key in (source, target):
            label = key[1]
            ys.append(nodes[label]["y"] + HEADER + PORT // 2 + PORT * used_ports[label])
            used_ports[label] += 1
        start, end = ys
        low, high = sorted(ys)
        for index, intervals in enumerate(lanes):
            if all(high < first or low > last for first, last in intervals):
                break
        else:
            index = len(lanes)
            lanes.append([])
        lanes[index].append((low, high))
        lane_x = lanes_x + index * LANE
        field = field_by_key[source]
        many_to_many = kind == "ManyToManyField"
        connections.append({
            "source": ".".join(source[1:]),
            "target": ".".join(target[1:]),
            "kind": kind,
            "path": f"M {right} {start} H {lane_x} V {end} H {right}",
            "label_y": start - 4,
            "start": "zero-one" if field["unique"] else "zero-many",
            "end": "zero-many" if many_to_many else "zero-one" if field["null"] else "one",
        })

    return {
        "groups": groups,
        "edges": connections,
        "width": lanes_x + len(lanes) * LANE,
        "height": y,
        "group_x": PAD,
        "group_width": box_width + 2 * PAD,
        "box_x": box_x,
        "box_width": box_width,
        "header_height": HEADER,
        "field_x": field_x,
        "type_x": type_x,
        "marker_x": marker_x,
        "label_x": label_x,
    }
