"""Build reproducible sheet-local connections, locations and component calculations."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import sys

# The portable Windows Python used by this workflow may omit the script's
# directory from sys.path when launched using its python._pth file.
if __name__ == "__main__" and str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from schematic_subcircuits import subcircuit_checks


def position(fields):
    try:
        if any(int(fields.get(key, 0)) for key in ("LOCATION.X_FRAC", "LOCATION.Y_FRAC")):
            return None
        return (int(fields["LOCATION.X"]), int(fields["LOCATION.Y"]))
    except (KeyError, TypeError, ValueError):
        return None


def on_segment(point, start, end):
    x, y = point
    a, b = start
    c, d = end
    return (min(a, c) <= x <= max(a, c) and min(b, d) <= y <= max(b, d)
            and (x - a) * (d - b) == (y - b) * (c - a))


def wire_branches(document):
    segments, skipped = [], []
    for wire in document.get("wires", []):
        fields = wire["fields"]
        try:
            count = int(fields["LOCATIONCOUNT"])
            if any(int(fields.get(f"{axis}{idx}_FRAC", 0)) for axis in "XY" for idx in range(1, count + 1)):
                raise ValueError("fractional wire coordinates")
            points = [(int(fields[f"X{idx}"]), int(fields[f"Y{idx}"])) for idx in range(1, count + 1)]
        except (KeyError, ValueError):
            skipped.append(wire["record_index"])
            continue
        segments.extend((a, b, wire["record_index"]) for a, b in zip(points, points[1:]) if a != b)
    parents = list(range(len(segments)))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def join(indices):
        if indices:
            first = root(indices[0])
            for index in indices[1:]:
                parents[root(index)] = first

    vertices = defaultdict(list)
    for index, (start, end, _) in enumerate(segments):
        vertices[start].append(index)
        vertices[end].append(index)
    for indices in vertices.values():
        join(indices)
    for junction in document.get("junctions", []):
        point = position(junction["fields"])
        if point:
            join([index for index, (a, b, _) in enumerate(segments) if on_segment(point, a, b)])

    groups = defaultdict(lambda: {"wire_records": set(), "terminals": [], "labels": []})
    for index, (_, _, record) in enumerate(segments):
        groups[root(index)]["wire_records"].add(record)

    contacts = {}

    def groups_at(point):
        if point not in contacts:
            contacts[point] = sorted({root(index) for index, (a, b, _) in enumerate(segments)
                                      if on_segment(point, a, b)})
        return contacts[point]

    return groups, groups_at, skipped


def attach_labels(document, groups, groups_at):
    point_labels = defaultdict(list)
    ambiguous = []
    for kind in ("net_labels", "power_ports", "ports"):
        for record in document.get(kind, []):
            fields = record["fields"]
            point = position(fields)
            name = fields.get("TEXT") or fields.get("NAME")
            if not point or not name:
                continue
            label = {"name": name, "kind": kind, "record": record["record_index"], "xy": point}
            matching = groups_at(point)
            if len(matching) == 1:
                groups[matching[0]]["labels"].append(label)
            elif matching:
                ambiguous.append(label)
            else:
                point_labels[point].append(label)
    return point_labels, ambiguous


def active_components(document):
    records = [row for row in document.get("components", []) if row.get("designator")]
    ics = [(row["designator"], position(row["fields"])) for row in records if re.match(r"^U\d", row["designator"], re.I)]
    components = []
    for row in records:
        ref = row["designator"]
        fields = row["fields"]
        xy = position(fields)
        nearby = [item for item in ics if item[0] != ref and item[1] is not None]
        anchor = min(nearby, key=lambda item: math.dist(xy, item[1])) if xy and nearby else None
        active_mode = str(fields.get("DISPLAYMODE", "0")).strip() or "0"
        active_part = str(fields.get("CURRENTPARTID", "1")).strip() or "1"
        source_pins = row.get("pins", [])
        pins = []
        for pin in source_pins:
            pfields = pin["fields"]
            pin_mode = str(pfields.get("OWNERPARTDISPLAYMODE", "0")).strip() or "0"
            pin_part = str(pfields.get("OWNERPARTID", "1")).strip() or "1"
            if pin_mode != active_mode or pin_part not in (active_part, "0"):
                continue
            contact = pin.get("connection_point")
            point = (contact.get("x"), contact.get("y")) if contact else ()
            pins.append({"ref": ref, "pin": pfields.get("DESIGNATOR"), "record": pin["record_index"],
                         "xy": point if point and all(type(axis) is int for axis in point) else None})
        components.append({"ref": ref, "xy": xy, "nearby_ic": anchor[0] if anchor else None,
                           "record": row["record_index"], "byte_offset": row["byte_offset"], "pins": pins,
                           "comment": row.get("comment", fields.get("COMMENT")),
                           "component_kind": str(fields.get("COMPONENTKIND", "0")).strip() or "0",
                           "inactive_pin_records": len(source_pins) - len(pins)})
    return components


def attach_terminals(document, components, groups, groups_at, point_labels):
    no_ercs = {}
    for marker in document.get("no_ercs", []):
        fields = marker["fields"]
        point = position(fields)
        if point is not None and str(fields.get("ISACTIVE", "T")).strip().casefold() in {"t", "true", "1"}:
            no_ercs.setdefault(point, marker["record_index"])

    point_terminals = defaultdict(list)
    unresolved = []
    for component in components:
        kind = component["component_kind"]
        for term in component["pins"]:
            point = term["xy"]
            candidates = groups_at(point) if point is not None else []
            if len(candidates) == 1:
                groups[candidates[0]]["terminals"].append(term)
                continue
            state = "unlocated" if point is None else "crossing" if candidates else "no_wire"
            unresolved.append(({**term, "component_kind": kind, "is_mechanical": kind == "2"}, state))
            if state == "no_wire":
                point_terminals[point].append(term)

    connected_points = set()
    next_branch_id = max(groups, default=-1) + 1
    for point, terminals in point_terminals.items():
        labels = point_labels.get(point, [])
        if len(terminals) >= 2 or labels:
            groups[next_branch_id] = {
                "wire_records": [], "labels": labels, "terminals": terminals, "xy": point,
                "connection_kind": "point_label" if labels else "point_abutment",
            }
            next_branch_id += 1
            connected_points.add(point)

    unsettled, no_erc_pins = [], []
    for issue, state in unresolved:
        point = issue["xy"]
        if state == "no_wire" and point in connected_points:
            continue
        if state == "no_wire" and point in no_ercs:
            no_erc_pins.append({**issue, "no_erc_record": no_ercs[point]})
        else:
            unsettled.append({**issue, "state": state})
    return unsettled, no_erc_pins


def label_names(labels, kind):
    return sorted({label["name"] for label in labels if label["kind"] == kind})


def build_nets(groups):
    branches = []
    nets = {}
    named_nets = {}
    for group_id, group in groups.items():
        terminals = group["terminals"]
        labels = group["labels"]
        local_labels = label_names(labels, "net_labels")
        power_names = label_names(labels, "power_ports")
        port_names = label_names(labels, "ports")
        local_names = sorted(set(local_labels) | set(power_names))
        names = sorted(set(local_names) | set(port_names))
        conflict = len(local_names) > 1
        peer_names = sorted({f"{term['ref']}.{term['pin']}" for term in terminals if term["pin"]})
        wires = sorted(group["wire_records"])
        title = " / ".join(names) or " ↔ ".join(peer_names[:4])
        if not title:
            title = f"导线记录 {wires[0]}" if wires else f"branch_{group_id}"
        branches.append({**group, "id": group_id, "branch_id": group_id, "wire_records": wires,
                         "label": title, "label_conflict": conflict,
                         "single_terminal_candidate": len(peer_names) == 1 and not labels})
        net_id = named_nets.setdefault(local_names[0], group_id) if len(local_names) == 1 else group_id
        if net_id not in nets:
            nets[net_id] = {"net_id": net_id, "name": " / ".join(local_names) or f"branch_{group_id}",
                            "label_names": set(), "power_names": set(), "port_names": set(),
                            "branch_ids": [], "terminals": [], "label_conflict": conflict}
        net = nets[net_id]
        net["label_names"].update(local_labels)
        net["power_names"].update(power_names)
        net["port_names"].update(port_names)
        net["branch_ids"].append(group_id)
        net["terminals"].extend(terminals)

    for net in nets.values():
        for key in ("label_names", "power_names", "port_names"):
            net[key] = sorted(net[key])
    return branches, nets, len(named_nets)


def net_reference(net):
    return {"net_id": net["net_id"], "name": net["name"]}


def series_chains(nets, resistor_ends, pure_nodes):
    chains = []
    visited = set()
    for start, resistors in resistor_ends.items():
        if start in pure_nodes:
            continue
        for first in resistors:
            if first["record"] in visited:
                continue
            ordered, internal = [], []
            current, resistor = start, first
            while resistor["record"] not in visited:
                visited.add(resistor["record"])
                ordered.append(resistor)
                current = next(net_id for net_id in resistor["net_ids"] if net_id != current)
                if current not in pure_nodes:
                    break
                internal.append(net_reference(nets[current]))
                left, right = resistor_ends[current]
                resistor = right if left is resistor else left
            if len(ordered) >= 2 and current != start and current not in pure_nodes:
                chains.append({"refs": [member["ref"] for member in ordered], "resistors": ordered,
                               "internal_nets": internal,
                               "endpoints": [net_reference(nets[net_id]) for net_id in (start, current)]})
    return chains


def circuit_candidates(components, nets, branches):
    pin_branches = {term["record"]: branch["id"] for branch in branches for term in branch["terminals"]}
    pin_nets = {term["record"]: net_id for net_id, net in nets.items() for term in net["terminals"]}
    confirmed_nets = {
        net_id for net_id, net in nets.items()
        if not net["label_conflict"] and
        (len(net["terminals"]) > 1 or net["label_names"] or net["power_names"] or net["port_names"])
    }
    resistors, capacitors = defaultdict(list), defaultdict(list)
    resistor_ends = defaultdict(list)
    for component in components:
        ref = component["ref"]
        is_resistor = re.fullmatch(r"R\d+[A-Z]*", ref, re.I)
        is_capacitor = re.fullmatch(r"C[XY]?\d+[A-Z]*", ref, re.I)
        pins = component["pins"]
        if not (is_resistor or is_capacitor) or len(pins) != 2 or component["component_kind"] == "2":
            continue
        ends = [pin_nets.get(pin["record"]) for pin in pins]
        if ends[0] == ends[1] or any(end not in confirmed_nets for end in ends):
            continue
        pair = tuple(sorted(ends))
        member = {key: component[key] for key in ("ref", "record", "comment")}
        member["net_ids"] = pair
        member["branch_ids"] = sorted(pin_branches[pin["record"]] for pin in pins)
        if is_resistor:
            resistors[pair].append(member)
            for net_id in pair:
                resistor_ends[net_id].append(member)
        else:
            capacitors[pair].append(member)

    parallel, rc = [], []
    for pair, members in resistors.items():
        if len(members) >= 2:
            parallel.append({"refs": [member["ref"] for member in members], "resistors": members,
                             "branch_ids": members[0]["branch_ids"], "net_ids": pair,
                             "net_names": [nets[net_id]["name"] for net_id in pair]})
        if pair in capacitors:
            rc.append({"kind": "parallel_rc", "resistors": members, "capacitors": capacitors[pair],
                       "nets": [net_reference(nets[net_id]) for net_id in pair]})

    pins_by_component = {row["record"]: row["pins"] for row in components}
    pure_nodes, dividers = set(), []
    for net_id, members in resistor_ends.items():
        if len(members) != 2:
            continue
        net = nets[net_id]
        resistor_pins = {pin["record"] for member in members for pin in pins_by_component[member["record"]]}
        other = [term for term in net["terminals"] if term["record"] not in resistor_pins]
        if not other and len(net["branch_ids"]) == 1 and not (net["label_names"] or net["power_names"] or net["port_names"]):
            pure_nodes.add(net_id)
        outer = [next(end for end in member["net_ids"] if end != net_id) for member in members]
        if outer[0] != outer[1] and all(re.fullmatch(r"(?:C[XY]?|TP|U|IC)\d+[A-Z]*", term["ref"], re.I) for term in other):
            dividers.append({"tap_net": net_reference(net), "r1": members[0], "r2": members[1],
                             "endpoints": [net_reference(nets[end]) for end in outer],
                             "other_tap_terminals": other})

    return {"parallel_resistor_candidates": parallel, "series_resistor_chains": series_chains(nets, resistor_ends, pure_nodes),
            "divider_candidates": dividers, "rc_candidates": rc}


def sheet_evidence(document):
    groups, groups_at, skipped = wire_branches(document)
    point_labels, ambiguous_labels = attach_labels(document, groups, groups_at)
    components = active_components(document)
    unsettled, no_erc_pins = attach_terminals(document, components, groups, groups_at, point_labels)
    branches, nets, named_count = build_nets(groups)
    circuits = circuit_candidates(components, nets, branches)
    mechanical_count = sum(pin["is_mechanical"] for pin in unsettled)
    wire_count = sum(bool(branch["wire_records"]) for branch in branches)
    summary = {
        "total_components": len(components), "active_pins": sum(len(row["pins"]) for row in components),
        "inactive_mode_pins_filtered": sum(row["inactive_pin_records"] for row in components),
        "wire_branches": wire_count, "point_branches": len(branches) - wire_count,
        "nets": len(nets), "named_nets": named_count, "unsettled_pins": len(unsettled),
        "electrical_unsettled": len(unsettled) - mechanical_count, "mechanical_unsettled": mechanical_count,
        "no_erc_pins": len(no_erc_pins), **{key: len(items) for key, items in circuits.items()},
    }
    return {"source": document["source"], "components": components, "branches": branches,
            "nets": list(nets.values()), "summary": summary, **circuits, "unsettled_pins": unsettled,
            "no_erc_pins": no_erc_pins, "unmodeled_wires": skipped, "ambiguous_labels": ambiguous_labels,
            "subcircuit_checks": subcircuit_checks(document, components, nets)}


def calculate(entry):
    kind = entry["kind"]
    values = entry["inputs"]
    if not isinstance(entry.get("evidence"), str) or not entry["evidence"].strip():
        raise ValueError("每个算式都需要可回查的工况输入依据。")

    def value(key, *, positive=False):
        number = values[key]
        if type(number) not in (int, float) or not math.isfinite(number) or number < 0 or (positive and number == 0):
            raise ValueError(f"{key} 需要{'正' if positive else '非负'}有限数值。")
        return number

    if kind == "resistor":
        voltage, resistance = value("vrms_V"), value("resistance_ohm", positive=True)
        result = {"A_rms": voltage / resistance, "W": voltage ** 2 / resistance}
        formula = "I=Vrms/R; P=Vrms²/R（等效电阻两端电压）"
    elif kind == "divider":
        vin, top, bottom = value("input_V"), value("top_ohm", positive=True), value("bottom_ohm", positive=True)
        current = vin / (top + bottom)
        result = {"output_V": current * bottom, "A": current, "top_W": current ** 2 * top, "bottom_W": current ** 2 * bottom}
        formula = "I=Vin/(Rtop+Rbot); Vout=I·Rbot; P=I²R（无负载）"
    elif kind == "rc":
        tau = value("resistance_ohm", positive=True) * value("capacitance_F", positive=True)
        result = {"tau_s": tau, "cutoff_Hz": 1 / (2 * math.pi * tau)}
        formula = "τ=R·C; fc=1/(2πRC)（一阶单极点）"
    elif kind == "discharge":
        tau = value("resistance_ohm", positive=True) * value("capacitance_F", positive=True)
        wait, start = value("elapsed_s"), value("start_V")
        result = {"tau_s": tau, "remaining_V": start * math.exp(-wait / tau)}
        formula = "V(t)=V0·exp(-t/RC)（仅用于已确认与该电容并联的放电通路）"
    elif kind == "pulse-average":
        result = {"average_W": value("energy_J") * value("events_per_s")}
        formula = "Pavg=E每次·事件频率（能量需独立证实）"
    elif kind == "capacitor-rating":
        used, rated = value("applied_V"), value("rated_V", positive=True)
        result = {"voltage_fraction": used / rated}
        formula = "工作电压占比=V工况/V额定（两者使用同一种电压口径）"
    elif kind == "parallel-resistors":
        resistors = values["resistances_ohm"]
        if not isinstance(resistors, list) or not resistors or any(type(r) not in (int, float) or not math.isfinite(r) or r <= 0 for r in resistors):
            raise ValueError("resistances_ohm 需要非空的正有限电阻值数组。")
        voltage = value("vrms_V")
        result = {"equivalent_ohm": 1 / sum(1 / r for r in resistors), "total_W": sum(voltage ** 2 / r for r in resistors),
                  "each_W": [voltage ** 2 / r for r in resistors]}
        formula = "1/Req=Σ(1/Ri); Pi=Vrms²/Ri（各支路端点已确认相同）"
    else:
        raise ValueError(f"未知算式 {kind}")
    return {**entry, "formula": formula, "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path, help="read-altium.py 的原生证据 JSON")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--calculations", type=Path, help="含带工况依据的算式数组 JSON")
    args = parser.parse_args()
    if args.out.resolve() in {file.resolve() for file in (args.design, args.calculations) if file}:
        parser.error("输出应使用新的路径。")
    data = json.loads(args.design.read_text(encoding="utf-8-sig"))
    documents = data.get("schematic", {}).get("documents", [])
    if not documents:
        parser.error("先提供 read-altium.py 的原理图原生证据。")
    entries = json.loads(args.calculations.read_text(encoding="utf-8-sig")) if args.calculations else []
    result = {"scope": "图页几何与同页命名连通证据，跨页、总线、装配变体和正式编译网络需同版网表复核。",
              "sheets": [sheet_evidence(document) for document in documents],
              "calculations": [calculate(item) for item in entries]}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
