"""Native PCB geometry for manufacturing screens and nominal evidence."""

from collections import Counter, defaultdict
from dataclasses import replace
from importlib import import_module
import math
import re
import struct

import olefile
import shapely
from shapely.affinity import rotate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from altium_io import integer, legacy_copper_order, records, units
from pcb_geometry import (OUTER, Copper, arc_axis, named_records, pad_polygon,
                          point_coordinates, polygon_parts, region_polygon, verify_stack)


INNER_SIGNALS = {code: f"mid{code - 1}" for code in range(2, 32)}
INNER_PLANES = {code: f"plane{code - 38}" for code in range(39, 55)}
CHIP_PACKAGE = re.compile(
    r"(?<!\d)(?:01005|0201|0402|0603|0805|1206|1210|1808|1812|1825|2220|2225)(?!\d)"
    r"|^CAPC(?:0603|1005|1608|2012|3216|3225)X\d", re.IGNORECASE
)
NATIVE = import_module("read-altium-pcb")


def optional_records(ole, stream, *args, **kwargs):
    if ole.exists(f"{stream}/Header") or ole.exists(f"{stream}/Data"):
        yield from records(ole, stream, *args, **kwargs)


def board_outline(ole, *, provenance=None):
    parts = []
    for index, offset, (data,) in records(ole, "BoardRegions", 11):
        region = region_polygon(data)[1]
        if region is not None:
            parts.extend(polygon_parts(region))
            if provenance is not None:
                provenance.extend((index, offset, part) for part in polygon_parts(region))
    if not parts:
        raise ValueError("No supported BoardRegions outline in the PCB document")
    return shapely.union_all(parts)


def pad_land(data, extra, layer):
    if len(data) < 63 or (extra and len(extra) < 596):
        raise ValueError("Unsupported pad stack record")
    mode = data[62]
    if mode not in (0, 1, 2):
        raise ValueError(f"Unsupported pad stack mode {mode}")
    slot = layer - 1
    dimension, shape = (37, data[51]) if layer == 32 else (21, data[49])
    width, height = units(data, dimension, 2)
    if layer in INNER_SIGNALS and mode == 1:
        width, height = units(data, 29, 2)
        shape = data[50]
    elif layer in INNER_SIGNALS and mode == 2:
        if not extra or slot > 29:
            raise ValueError("Missing full-stack dimensions for this pad layer")
        width = units(extra, 4 * (slot - 1), 1)[0]
        height = units(extra, 116 + 4 * (slot - 1), 1)[0]
        shape = extra[232 + slot - 1]
    if width <= 0 or height <= 0:
        return None
    if extra and (any(extra[275 + 4 * slot:279 + 4 * slot]) or any(extra[403 + 4 * slot:407 + 4 * slot])):
        raise ValueError("Unsupported pad/drill offset")
    alternate = extra[532 + slot] if extra else 0
    corner = extra[564 + slot] if extra else 0
    x, y = units(data, 13, 2)
    return pad_polygon(x, y, width, height, shape, integer(data, 52, "d"), alternate, corner)


def vcut_axes(lines):
    if not isinstance(lines, list):
        raise ValueError("v_cuts must be an array of sourced polylines")
    axes = []
    seen = {"BoardRegions"}
    for line in lines:
        if not isinstance(line, dict):
            raise ValueError("v_cuts entries must be objects")
        label, xy, evidence = (line.get(key) for key in ("id", "xy_mm", "evidence"))
        if not isinstance(label, str) or not label.strip() or label in seen:
            raise ValueError("v_cuts requires distinct, non-empty ids")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("v_cuts requires manufacturing evidence")
        if (not isinstance(xy, list) or len(xy) < 2 or any(
                not isinstance(point, list) or len(point) != 2 or
                any(type(value) not in (int, float) or not math.isfinite(value) for value in point)
                for point in xy)):
            raise ValueError("v_cuts.xy_mm requires at least two finite XY points")
        axis = LineString(xy)
        if axis.length <= 0:
            raise ValueError("v_cuts.xy_mm requires a nonzero line")
        axes.append((label, axis, evidence))
        seen.add(label)
    return axes


def mlcc_distances(outline, objects, cuts, warn, attention):
    """Return the limiting pad or body and both nearest boundary witnesses."""
    outside = any(not outline.covers(item.polygon) for item in objects)
    edge = shapely.union_all([part.exterior for part in polygon_parts(outline)])

    def nearest(target, label, source):
        measured = min(objects, key=lambda item: item.polygon.distance(target))
        start, end = nearest_points(measured.polygon, target)
        return {"distance_mm": start.distance(end), "boundary": label, "boundary_source": source,
                "component_anchor": measured.anchor(start), "boundary_xy_mm": point_coordinates(end)}

    edge_hit = nearest(edge, "BoardRegions", "BoardRegions/Data exterior")
    cut_hit = min((nearest(axis, label, source) for label, axis, source in cuts),
                  key=lambda hit: hit["distance_mm"], default=None)
    closest = min((edge_hit, cut_hit), key=lambda hit: hit["distance_mm"]) if cut_hit else edge_hit
    lowest = closest["distance_mm"]
    status = "warn" if outside or lowest < warn else "attention" if lowest < attention else "pass"
    return {"min_edge_distance_mm": edge_hit["distance_mm"], "min_v_cut_distance_mm": (
                cut_hit["distance_mm"] if cut_hit else None), "min_stress_distance_mm": lowest,
            "status": status, "outside_outline": outside, "edge_witness": edge_hit,
            "v_cut_witness": cut_hit}


def read_mlcc_edge_clearance(path, item):
    warn, attention = (item.get("warn_mm", 2.0), item.get("attention_mm", 3.0))
    if (any(type(value) not in (int, float) or not math.isfinite(value) for value in (warn, attention))
            or not 0 < warn <= attention):
        raise ValueError("MLCC distances require 0 < warn_mm <= attention_mm")
    requested = item.get("refs")
    if requested is not None and (not isinstance(requested, list) or not requested or any(
            not isinstance(ref, str) or not ref.strip() for ref in requested)):
        raise ValueError("refs must be a nonempty array of reference designators")
    refs = {ref.strip().casefold() for ref in requested or []}
    cuts = vcut_axes(item.get("v_cuts", []))
    targets, objects, issues = {}, defaultdict(list), defaultdict(list)
    pad_ids, pad_counts, matched = defaultdict(set), Counter(), set()
    with olefile.OleFileIO(str(path)) as ole:
        outline = board_outline(ole)
        components = NATIVE.pcb_components(ole)
        diagnostics = []
        NATIVE.text_evidence(ole, components, diagnostics)
        NATIVE.finalize_components(components)
        for component in components:
            ref = component["ref"] or component["source_ref"] or ""
            names = {ref.casefold(), (component["source_ref"] or "").casefold()}
            if requested is None:
                choose = re.fullmatch(r"C\d+[A-Z]*", ref, re.IGNORECASE) and CHIP_PACKAGE.search(
                    component["pattern"] or ""
                )
            else:
                choose = refs & names
                matched.update(choose)
            if choose:
                targets[component["index"]] = component
        for index, offset, (name, _, _, _, data, extra) in records(ole, "Pads6", 2, blocks=6):
            owner = integer(data, 7, "H")
            if owner not in targets or data[0] not in OUTER or units(data, 45, 1)[0] != 0:
                continue
            try:
                polygon = pad_land(data, extra, data[0])
            except ValueError as error:
                issues[owner].append(f"Pads6[{index}]: {error}")
                continue
            if polygon is None:
                issues[owner].append(f"Pads6[{index}]: missing copper land")
                continue
            pad = NATIVE.decode_pascal(name, f"Pads6[{index}]", diagnostics)
            if pad:
                pad_ids[owner].add(pad)
            objects[owner].append(Copper(OUTER[data[0]], None, targets[owner]["ref"], pad,
                                         "Pads6", index, offset, polygon))
            pad_counts[owner] += 1
        for index, offset, (data,) in optional_records(ole, "ComponentBodies6", 12):
            owner = integer(data, 7, "H")
            if owner not in targets:
                continue
            try:
                _, body = region_polygon(data)
            except (ValueError, struct.error, shapely.GEOSException) as error:
                issues[owner].append(f"ComponentBodies6[{index}]: {error}")
                continue
            if body is not None and not body.is_empty and body.area > 0:
                objects[owner].append(Copper(targets[owner]["layer"], None, targets[owner]["ref"], None,
                                             "ComponentBodies6", index, offset, body))

    rows = []
    for owner, component in targets.items():
        if requested is None and len(pad_ids[owner]) < 2:
            issues[owner].append("Automatic MLCC identification requires two readable terminal IDs")
        result = {"ref": component["ref"] or component["source_ref"], "source_ref": component["source_ref"],
                  "component_index": owner, "pattern": component["pattern"], "xy_mm": component["xy_mm"],
                  "pad_count": pad_counts[owner], "body_count": len(objects[owner]) - pad_counts[owner],
                  "issues": issues[owner]}
        if pad_counts[owner] == 0:
            rows.append({**result, "min_edge_distance_mm": None, "status": "insufficient_geometry"})
            continue
        distances = mlcc_distances(outline, objects[owner], cuts, warn, attention)
        if issues[owner] and distances["status"] == "pass":
            distances["status"] = "insufficient_geometry"
        rows.append({**result, **distances})
    rows.sort(key=lambda row: (row["min_edge_distance_mm"] is None, row["min_edge_distance_mm"] or 0,
                               row["ref"], row["component_index"]))
    summary = Counter(row["status"] for row in rows)
    missing = sorted(refs - matched)
    status = next((state for state in ("warn", "insufficient_geometry", "attention", "pass") if summary[state]),
                  "no_candidates")
    if missing and status != "warn":
        status = "insufficient_geometry"
    return {**item, "warn_mm": warn, "attention_mm": attention, "candidate_count": len(rows),
            "status": status, "counts_by_status": dict(summary), "components": rows, "missing_refs": missing,
            "diagnostics": diagnostics, "v_cut_status": "specified" if cuts else "not_provided",
            "scope": "按板外轮廓及有来源的 V-Cut 折线量测焊盘与可读本体投影。自动识别依赖位号与封装名。"}


def pad_drill(data, extra):
    x, y = units(data, 13, 2)
    diameter = units(data, 45, 1)[0]
    if extra and (len(extra) < 596 or any(extra[275:531])):
        raise ValueError("Unsupported plated pad drill offset or geometry block")
    shape = extra[262] if extra else 0
    if shape == 0:
        return Point(x, y).buffer(diameter / 2, quad_segs=64)
    angle = integer(data, 52, "d")
    if shape == 1:
        return pad_polygon(x, y, diameter, diameter, 2, angle, 0, 0)
    if shape == 2:
        length = max(diameter, units(extra, 263, 1)[0])
        return pad_polygon(x, y, length, diameter, 1, angle + integer(extra, 267, "d"), 0, 0)
    raise ValueError(f"Unsupported drill shape {shape}")


def via_dimensions(data, order):
    """Return the drill and layer-specific land diameters across the verified span."""
    x, y, diameter, hole = units(data, 13, 4)
    start, end = data[29:31]
    mode = data[74] if len(data) > 74 else 0
    if (start not in order or end not in order or start == end or hole <= 0
            or mode not in (0, 1, 2) or (mode and len(data) < 203)):
        raise ValueError("unsupported span, drill or via diameter table")
    first, last = sorted((order.index(start), order.index(end)))
    sizes = {}
    for layer in order[first:last + 1]:
        size = diameter
        if mode and layer in (*INNER_SIGNALS, *OUTER):
            slot = 1 if mode == 1 and layer in INNER_SIGNALS else layer - 1
            size = units(data, 75 + 4 * slot, 1)[0]
        sizes[layer] = size
    return Point(x, y), hole, sizes


def inner_contacts(ole, order, nets, components, diagnostics):
    """Return plated drill/contact envelopes and additional inner pad lands by layer."""
    internal = order[1:-1]
    contacts, lands = defaultdict(list), defaultdict(list)

    def feature(data, layer, stream, index, offset, polygon, pad=None):
        return Copper(layer, nets.get(integer(data, 3, "H")), components.get(integer(data, 7, "H")),
                      pad, stream, index, offset, polygon)

    for index, offset, (data,) in optional_records(ole, "Vias6", 3):
        try:
            center, hole, sizes = via_dimensions(data, order)
        except ValueError as error:
            diagnostics.append(f"Vias6[{index}]: {error}")
            continue
        drill = center.buffer(hole / 2, quad_segs=64)
        for layer, land_size in sizes.items():
            if layer not in internal:
                continue
            envelope = center.buffer(max(hole, land_size) / 2, quad_segs=64)
            contacts[layer].append((feature(data, layer, "Vias6", index, offset, envelope), drill))

    for index, offset, (name, _, _, _, data, extra) in records(ole, "Pads6", 2, blocks=6):
        layer = data[0]
        if layer not in (*internal, 74):
            continue
        hole = units(data, 45, 1)[0]
        if hole and not data[60]:
            continue
        pad = NATIVE.decode_pascal(name, f"Pads6[{index}]", diagnostics)
        try:
            if layer == 74 and hole:
                # Recognized ordinary through-span encodings from the native reader.
                if len(data) >= 120 and data[114:118] not in {
                    b"\0\0\0\0", b"\x0f\0\x03\x01", b"\x20\0\0\x01",
                }:
                    raise ValueError("Unsupported multi-layer pad span")
                drill = pad_drill(data, extra)
                for code in internal:
                    land = pad_land(data, extra, code) if code in INNER_SIGNALS else None
                    envelope = drill.union(land) if land is not None else drill
                    contacts[code].append((feature(data, code, "Pads6", index, offset, envelope, pad), drill))
            elif layer in INNER_SIGNALS and not hole:
                land = pad_land(data, extra, layer)
                if land is not None:
                    lands[layer].append(feature(data, layer, "Pads6", index, offset, land, pad))
            elif hole or layer == 74:
                raise ValueError("Unsupported pad type on an inner layer")
        except (ValueError, struct.error, shapely.GEOSException) as error:
            diagnostics.append(f"Pads6[{index}]: {error}")
    return contacts, lands


def saved_inner_copper(ole, signal_layers, nets, components, diagnostics, *, board_cutouts=None):
    """Decode saved positive copper on selected signals, also usable for outer faces."""
    copper, cutouts = defaultdict(list), defaultdict(list)
    void_eligible = set()
    pours = {index: fields for index, _, fields in NATIVE.properties(ole, "Polygons6")} if ole.exists(
        "Polygons6/Header"
    ) else {}
    for stream, record_type in (("Tracks6", 4), ("Arcs6", 1), ("Fills6", 6), ("Regions6", 11)):
        for index, offset, (data,) in optional_records(ole, stream, record_type):
            layer = data[0]
            if stream == "Regions6" and board_cutouts is not None:
                fields, polygon = region_polygon(data)
                if fields.get("ISBOARDCUTOUT") == "TRUE":
                    if polygon is not None and not polygon.is_empty:
                        board_cutouts.append((index, offset, polygon))
                    continue
            if layer not in signal_layers or data[2] == 2:
                continue
            if stream in {"Tracks6", "Arcs6"} and data[1] & 2:
                continue  # Polygon outline controls are not saved poured copper.
            if stream == "Tracks6":
                x1, y1, x2, y2, width = units(data, 13, 5)
                polygon = LineString([(x1, y1), (x2, y2)]).buffer(width / 2, quad_segs=64)
            elif stream == "Arcs6":
                x, y, radius = units(data, 13, 3)
                start, end = struct.unpack_from("<dd", data, 25)
                width = units(data, 41, 1)[0]
                polygon = arc_axis(x, y, radius, start, end).buffer(width / 2, quad_segs=64)
            elif stream == "Fills6":
                x1, y1, x2, y2 = units(data, 13, 4)
                polygon = rotate(box(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)), integer(data, 29, "d"))
            else:
                if board_cutouts is None:
                    fields, polygon = region_polygon(data)
                if fields.get("ISBOARDCUTOUT") == "TRUE" or fields.get("KIND") not in (None, "0"):
                    if fields.get("KIND") == "1" and polygon is not None:
                        cutouts[layer].append(polygon)
                    continue
            if polygon is None or polygon.is_empty or polygon.area <= 0:
                diagnostics.append(f"{stream}[{index}]: no supported copper polygon")
                continue
            net_id = integer(data, 3, "H")
            parent = pours.get(integer(data, 5, "H")) if stream != "Fills6" else None
            if parent is not None:
                if parent.get("SHELVED", "FALSE") == "TRUE":
                    continue
                parent_net = NATIVE.optional_int(parent.get("NET"))
                if net_id == 65535:
                    net_id = parent_net
                elif parent_net in nets and net_id != parent_net:
                    diagnostics.append(f"{stream}[{index}]: polygon parent net differs from the saved primitive")
                if stream == "Regions6" and parent.get("OBEYPOLYGONCUTOUT") == "TRUE":
                    void_eligible.add(index)
            copper[layer].append(Copper(layer, nets.get(net_id), components.get(integer(data, 7, "H")),
                                        None, stream, index, offset, polygon))

    for layer, polygons in cutouts.items():
        void = shapely.union_all(polygons)
        # Cutouts constrain poured regions. Independent tracks and fills can cross them.
        copper[layer] = [replace(item, polygon=item.polygon.difference(void))
                         if item.stream == "Regions6" and item.index in void_eligible
                         else item for item in copper[layer]]
    return copper


def different_copper(first, second):
    return (first.stream, first.index) != (second.stream, second.index) and (
        first.net is None or first.net != second.net
    )


def path_witness(contact, target, drill=None):
    a, b = nearest_points(contact.polygon, target.polygon)
    return {"distance_mm": a.distance(b), "contact": contact.anchor(a), "copper": target.anchor(b),
            "drill_to_copper_mm": drill.distance(target.polygon) if drill is not None else None}


def minimum_copper_gaps(contacts, targets):
    tree = STRtree([item.polygon for item in targets])
    holes = [(Polygon(ring), item) for item in targets if item.stream == "Regions6"
             for polygon in polygon_parts(item.polygon) for ring in polygon.interiors]
    hole_tree = STRtree([hole for hole, _ in holes])
    best, antipad = None, None
    for contact, drill in contacts:
        if best is None:
            candidates = targets
        else:
            candidates = (targets[int(i)] for i in tree.query(contact.polygon, predicate="dwithin",
                                                            distance=best["distance_mm"] + 1e-9))
        for target in candidates:
            if different_copper(contact, target) and (
                best is None or contact.polygon.distance(target.polygon) < best["distance_mm"]
            ):
                best = path_witness(contact, target, drill)
        # A drill located inside a saved copper void is a geometric antipad candidate.
        for index in hole_tree.query(drill.centroid, predicate="within"):
            _, target = holes[int(index)]
            if different_copper(contact, target) and (
                antipad is None or contact.polygon.distance(target.polygon) < antipad["distance_mm"]
            ):
                antipad = path_witness(contact, target, drill)
    return best, antipad


def positive_layer_clearance(contacts, copper):
    """Measure contact-to-other-copper gaps, including explicit polygon voids."""
    targets = [item for item in copper if not item.polygon.is_empty]
    named_contacts = [(item, hole) for item, hole in contacts if item.net is not None]
    unnamed_contacts = [(item, hole) for item, hole in contacts if item.net is None]
    named_targets = [item for item in targets if item.net is not None]
    unnamed_targets = [item for item in targets if item.net is None]
    best, antipad = minimum_copper_gaps(named_contacts, named_targets)
    unknown_one = minimum_copper_gaps(named_contacts, unnamed_targets) if unnamed_targets else (None, None)
    unknown_both = minimum_copper_gaps(unnamed_contacts, targets) if unnamed_contacts else (None, None)
    unknown, unknown_antipad = (min((hit for hit in hits if hit), key=lambda hit: hit["distance_mm"], default=None)
                                for hits in zip(unknown_one, unknown_both))
    return {"status": "measured" if best else "no_comparable_copper", "plated_contact_count": len(contacts),
            "copper_primitive_count": len(targets), "min_clearance_mm": best["distance_mm"] if best else None,
            "min_antipad_clearance_mm": antipad["distance_mm"] if antipad else None,
            "clearance_witness": best, "antipad_witness": antipad, "unassigned_net_candidate": unknown,
            "unassigned_net_antipad_candidate": unknown_antipad}


def power_plane_reference(board, layer, contacts, rules):
    # Negative planes generate the antipad from the hole at output time.
    # Accept one enabled unscoped rule as an auditable nominal value.
    net = board.get(f"PLANE{layer - 38}NETNAME", "").strip()
    result = {"status": "requires_manufacturing_artwork", "plane_net": net or None,
              "plated_contact_count": len(contacts), "min_clearance_mm": None, "min_antipad_clearance_mm": None}
    if not net or net.casefold() == "(no net)" or len(rules) != 1:
        return result
    rule = rules[0]
    fields = rule["properties"]
    clearance = NATIVE.length_mm(fields.get("CLEARANCE"))
    if clearance is None or clearance < 0 or any(
            (fields.get(key) or "").strip().casefold() != "all" for key in ("SCOPE1EXPRESSION", "SCOPE2EXPRESSION")):
        return result
    candidates = [contact for contact, _ in contacts if contact.net is not None and contact.net != net]
    if not candidates:
        return result
    return {**result, "status": "nominal_antipad_rule_only", "rule_nominal_antipad_mm": clearance,
            "nominal_different_net_contact_count": len(candidates), "rule": rule}


def read_inner_layer_clearance(path, item):
    diagnostics = []
    with olefile.OleFileIO(str(path)) as ole:
        board = named_records(ole, "Board6")[0]
        stack = NATIVE.layer_stack(board)
        order = legacy_copper_order(board)
        layer_count = stack["copper_layer_count"]
        names = [{"id": code, "name": board.get(f"LAYER{code}NAME") or NATIVE.V6_LAYER_NAMES[code]}
                 for code in order]
        result = {**item, "layer_count_detected": layer_count, "copper_stack": names,
                  "stack_source": stack["method"], "layers": [], "min_clearance_mm": None,
                  "min_antipad_clearance_mm": None, "diagnostics": diagnostics,
                  "scope": "同层名义 CAD 铜与镀孔接触投影。已命名异网间隙与未分配网络候选分列。负片平面提供可确定的规则参考，实物反焊盘需制造图档。"}
        try:
            verify_stack(ole, outer_clearance_only=True)
        except ValueError as error:
            diagnostics.append(str(error))
            return {**result, "status": "unverified_stack"}
        if layer_count == 2:
            return {**result, "status": "not_applicable_2_layer"}
        nets = {index: row["NAME"] for index, _, row in NATIVE.properties(ole, "Nets6")}
        components = {index: row.get("SOURCEDESIGNATOR") or row.get("DESIGNATOR")
                      for index, _, row in NATIVE.properties(ole, "Components6")}
        contacts, pad_lands = inner_contacts(ole, order, nets, components, diagnostics)
        copper = saved_inner_copper(ole, set(order) & INNER_SIGNALS.keys(), nets, components, diagnostics)
        rules = []
        if set(order) & INNER_PLANES.keys():
            rules = [rule for rule in NATIVE.pcb_rules(ole, diagnostics)
                     if rule["properties"].get("RULEKIND") == "PlaneClearance"
                     and rule["properties"].get("ENABLED", "TRUE").upper() == "TRUE"]

    for layer in names[1:-1]:
        code = layer["id"]
        if code in INNER_PLANES:
            row = power_plane_reference(board, code, contacts[code], rules)
        else:
            targets = copper[code] + pad_lands[code] + [contact for contact, _ in contacts[code]]
            row = positive_layer_clearance(contacts[code], targets)
        result["layers"].append({**layer, "kind": "plane" if code in INNER_PLANES else "signal", **row})
    for key in ("min_clearance_mm", "min_antipad_clearance_mm"):
        result[key] = min((row[key] for row in result["layers"] if row[key] is not None), default=None)
    result["status"] = "measured" if not diagnostics and all(row["status"] == "measured" for row in result["layers"]) else "partial"
    return result
