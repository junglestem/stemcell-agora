"""Deterministic SVG coordinates for the wiki's existing ABOS schema graph."""
from collections import Counter

# Match the shell's 12/16 data type, 16/24 heading type and spacing steps.
ROW = 16
HEADER = 32
PAD = 16
PORT = 24
LANE = 8
COLUMNS = 2


def layout_schema_diagram(sections, edges):
    """Place models in registry order and route through row and column gutters."""
    entries = [entry for section in sections for entry in section["entries"]]
    fields = {field["key"]: field for entry in entries for field in entry["fields"]}
    port_counts = Counter(key[1] for edge in edges for key in edge[:2])

    # The 12px monospace identifiers advance less than 8px per character.
    name_width = max((len(field["name"]) for field in fields.values()), default=0) * 8
    type_width = max((len(field["kind"]) for field in fields.values()), default=0) * 8
    marker_offset = 3 * PAD + name_width + type_width
    box_width = max(marker_offset + 56, max((len(entry["label"]) for entry in entries), default=0) * 10 + 2 * PAD)
    label_width = max((len(edge[2]) for edge in edges), default=0) * 8
    gutter = PORT + label_width + PAD + max(port_counts.values(), default=0) * LANE
    columns = min(COLUMNS, max((len(section["entries"]) for section in sections), default=1)) or 1
    box_x = 2 * PAD
    group_width = columns * (box_width + gutter) + 2 * PAD
    lanes_x = PAD + group_width

    nodes = {}
    groups = []
    y = PAD
    for section in sections:
        group_top = y
        y += HEADER
        group_nodes = []
        entries = section["entries"]
        for offset in range(0, len(entries), columns):
            row = []
            for column, entry in enumerate(entries[offset:offset + columns]):
                x = box_x + column * (box_width + gutter)
                label = entry["label"]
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
                node = {
                    "label": label,
                    "x": x,
                    "y": y,
                    "header_y": y + 22,
                    "height": HEADER + max(len(field_rows) * ROW + PAD, port_counts[label] * PORT),
                    "field_x": x + PAD,
                    "type_x": x + 2 * PAD + name_width,
                    "marker_x": x + marker_offset,
                    "fields": field_rows,
                }
                nodes[label] = node
                row.append(node)

            # Each terminal gets its own turn below the tallest box in its row.
            y += max(node["height"] for node in row) + PAD
            for node in row:
                node["channel_y"] = y
                y += port_counts[node["label"]] * LANE
            y += PAD
            group_nodes.extend(row)

        groups.append({
            "label": section["label"],
            "y": group_top,
            "label_y": group_top + 22,
            "height": y - group_top,
            "nodes": group_nodes,
        })
        y += PAD

    used_ports = Counter()
    lanes = []
    connections = []
    for source, target, kind, _ in edges:
        terminals = []
        for key in (source, target):
            label = key[1]
            node = nodes[label]
            port = used_ports[label]
            used_ports[label] += 1
            right = node["x"] + box_width
            port_y = node["y"] + HEADER + PORT // 2 + PORT * port
            turn_x = right + PORT + label_width + PAD + port * LANE
            channel_y = node["channel_y"] + port * LANE
            terminals.append((right, port_y, turn_x, channel_y))

        (sx, sy, source_turn, source_channel), (tx, ty, target_turn, target_channel) = terminals
        low, high = sorted((source_channel, target_channel))
        for index, intervals in enumerate(lanes):
            if all(high < first or low > last for first, last in intervals):
                break
        else:
            index = len(lanes)
            lanes.append([])
        lanes[index].append((low, high))
        lane_x = lanes_x + PAD + index * LANE
        field = fields[source]
        connections.append({
            "source": ".".join(source[1:]),
            "target": ".".join(target[1:]),
            "kind": kind,
            "path": (
                f"M {sx} {sy} H {source_turn} V {source_channel} H {lane_x}"
                f" V {target_channel} H {target_turn} V {ty} H {tx}"
            ),
            "label_x": sx + PORT,
            "label_y": sy - 4,
            "start": "zero-one" if field["unique"] else "zero-many",
            "end": "zero-many" if kind == "ManyToManyField" else "zero-one" if field["null"] else "one",
        })

    return {
        "groups": groups,
        "edges": connections,
        "width": lanes_x + 2 * PAD + len(lanes) * LANE,
        "height": y,
        "group_x": PAD,
        "group_width": group_width,
        "box_x": box_x,
        "box_width": box_width,
        "header_height": HEADER,
    }
