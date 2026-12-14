"""Native board data, provenance and selection shared by drawing scans."""

from collections import Counter, defaultdict
from dataclasses import replace
import re
import struct

import olefile
import shapely
from shapely.geometry import Point, Polygon
from shapely.ops import nearest_points

from altium_io import integer, legacy_copper_order, units
from pcb_geometry import Copper, Opening, OUTER, point_coordinates, region_polygon, verify_stack
from pcb_process_evidence import read_tracks
import pcb_process_geometry as geometry
from pcb_process_geometry import NATIVE, optional_records


LAYERS = {**OUTER, **geometry.INNER_SIGNALS}


def names(value, key):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError(f"{key} 需要非空字符串组成的数组")
    return set(value)


def ref_of(part):
    return part["ref"] or part["source_ref"] or f"#{part['index']}"


def face(part):
    layer = (part["layer"] or "").lower().replace(" ", "")
    return {"toplayer": "top", "bottomlayer": "bottom"}.get(layer, layer)


def part_anchor(part):
    return {"stream": "Components6", "index": part["index"], "offset": part["offset"],
            "ref": ref_of(part), "layer": face(part), "xy_mm": part["xy_mm"]}


def visible_overlays(ole, overlays):
    """Exclude explicitly hidden component labels, retaining unflagged and free text."""
    switches = {i: fields for i, _, fields in NATIVE.properties(ole, "Components6")}
    visible = []
    for text in overlays:
        fields = switches.get(text["owner_index"], {})
        keys = [key for role, key in (("is_designator", "NAMEON"), ("is_comment", "COMMENTON"))
                if text[role]]
        if keys and all(fields.get(key, "").strip().upper() == "FALSE" for key in keys):
            continue
        visible.append(text)
    return visible


class BoardData:
    """Index geometry by native owner, never by a potentially duplicate designator."""

    def __init__(self, path, design, digest):
        self.warnings, self.texts, self.regions, self.openings, self.drills = [], [], [], [], []
        self.copper, self.vias, self.bodies = [], [], []
        self.pad_sizes = {}
        self.owner, self.pads, self.parts_by_id = {}, defaultdict(list), defaultdict(list)
        self.path = path
        comments = defaultdict(list)
        if design is not None:
            pcb = design.get("pcb", design) if isinstance(design, dict) else None
            if (not isinstance(pcb, dict) or not isinstance(pcb.get("source"), dict)
                    or pcb["source"].get("sha256") != digest):
                raise ValueError("design 的 PCB SHA-256 与原档不一致或缺失")
            schematic = design.get("schematic", {})
            if not isinstance(schematic, dict) or not isinstance(schematic.get("documents", []), list):
                raise ValueError("design.schematic.documents 需要数组")
            for document in schematic.get("documents", []):
                if not isinstance(document, dict) or not isinstance(document.get("components", []), list):
                    raise ValueError("design.schematic.documents 条目需要包含器件列表的对象")
                for row in document.get("components", []):
                    if (isinstance(row, dict) and isinstance(row.get("designator"), str)
                            and isinstance(row.get("comment"), str)):
                        comments[row["designator"].casefold()].append(row["comment"])
        with olefile.OleFileIO(str(path)) as ole:
            verify_stack(ole, outer_clearance_only=True)
            (board_record,) = list(NATIVE.properties(ole, "Board6"))
            board = board_record[2]
            self.stack = NATIVE.layer_stack(board)
            order = legacy_copper_order(board)
            self.outline = geometry.board_outline(ole, provenance=self.regions)
            self.parts = NATIVE.pcb_components(ole)
            NATIVE.text_evidence(ole, self.parts, self.warnings, overlays=self.texts)
            # Visibility affects silk checks and annotation anchors, not part identity or values.
            self.texts = visible_overlays(ole, self.texts)
            NATIVE.finalize_components(self.parts)
            refs = {p["index"]: ref_of(p) for p in self.parts}
            source_counts = Counter((p["source_ref"] or ref_of(p)).casefold() for p in self.parts)
            for p in self.parts:
                if p["ref_state"] in {"duplicate_physical", "ambiguous_physical", "unidentified"}:
                    self.warnings.append(f"Components6[{p['index']}] {p['ref_state']}")
                key = (p["source_ref"] or ref_of(p)).casefold()
                linked = comments[key] if source_counts[key] == len(comments[key]) == 1 else []
                p["schematic_value"] = linked[0].strip() if linked else ""
                p["hints"] = " ".join(filter(None, [p["pattern"], p["comment"], p["source_library_reference"],
                                                   p["footprint_description"], *linked]))
                # NC in the value field is an assembly hint. Never infer this from a pin or net name.
                p["unfitted_hint"] = next((src for src, value in (
                    ("SCH", linked[0] if linked else ""), ("PCB", p["comment"] or ""))
                    if re.match(r"^\s*(?:NC|DNP|DNI|DNL|不贴|不装)(?:$|[\s/，,;（(])", value, re.I)), None)
            nets = {i: row.get("NAME") for i, _, row in NATIVE.properties(ole, "Nets6")}
            if not all(nets.values()) or len(set(nets.values())) != len(nets):
                raise ValueError("Nets6 缺名或重名，无法唯一绑定网络")
            self.nets = set(nets.values())
            self._pads(ole, nets, refs, order)
            self._bodies(ole)
            self._vias(ole, nets, order)
            cutouts = []
            signals = geometry.saved_inner_copper(ole, set(order) & LAYERS.keys(), nets, refs, self.warnings,
                                                    board_cutouts=cutouts)
            for code, items in signals.items():
                self.copper.extend(replace(item, layer=LAYERS[code]) for item in items if not item.polygon.is_empty)
            for i, offset, poly in cutouts:
                self.openings.append(Opening(f"cutout-{i}", poly, "Regions6", i, offset))
            for i, offset, region in self.regions:
                for j, ring in enumerate(region.interiors):
                    poly = Polygon(ring)
                    if (not self.outline.covers(poly.representative_point())
                            and not any(o.polygon.equals(poly) for o in self.openings)):
                        self.openings.append(Opening(f"ring-{i}-{j}", poly, "BoardRegions", i, offset))
            self.tracks = read_tracks(path, include_internal=True) if ole.exists("Tracks6/Data") else {}
        self.lines = {item.index: item for item in self.copper if item.stream == "Tracks6"}
        self.tracks = {i: t for i, t in self.tracks.items() if i in self.lines}
        self.inner = geometry.read_inner_layer_clearance(path, {"kind": "inner-layer-clearance"})

    def _pads(self, ole, nets, refs, order):
        blocks = {}
        rows = NATIVE.pcb_pads(ole, self.parts, [{"name": v} for v in nets.values()], NATIVE.V6_LAYER_NAMES,
                               self.warnings, geometry_blocks=blocks)
        for row in rows:
            i, owner, code = row["index"], row["owner_index"], row["layer_code"]
            self.owner[i] = owner
            data, extra = blocks[i]
            ref = refs.get(owner)
            try:
                if row["hole_diameter_mm"]:
                    hole = geometry.pad_drill(data, extra)
                    drill = Opening(f"drill-{i}", hole, "Pads6", i, row["offset"], ref, row["pad"])
                    if not row["plated"] or row.get("hole_shape_code") == 2 or re.fullmatch(r"(?:MH|MNT|H)\d+[A-Z]*", ref or "", re.I):
                        self.openings.append(drill)
                    self.drills.append((drill, row["plated"], row.get("hole_shape_code") == 2))
                    if not row["plated"]:
                        continue
                if code == 74 and len(data) >= 120 and data[114:118] not in {
                    b"\0\0\0\0", b"\x0f\0\x03\x01", b"\x20\0\0\x01"
                }:
                    raise ValueError("unsupported multilayer span")
                for layer in order if code == 74 else [code]:
                    if layer not in LAYERS:
                        continue
                    try:
                        land = geometry.pad_land(data, extra, layer)
                    except (ValueError, struct.error, shapely.GEOSException) as error:
                        self.warnings.append(f"Pads6[{i}] {LAYERS[layer]} {error}")
                        continue
                    if land is None:
                        if layer in OUTER:
                            self.warnings.append(f"Pads6[{i}] {LAYERS[layer]} missing copper land")
                        continue
                    pad = Copper(LAYERS[layer], row["net"], ref, row["pad"], "Pads6", i, row["offset"], land)
                    self.copper.append(pad)
                    if layer in OUTER:
                        self.pad_sizes[i, LAYERS[layer]] = min(units(data, 21 if layer == 1 else 37, 2))
                    if layer in OUTER and ref:
                        self.pads[owner].append(pad)
                        self.parts_by_id[owner].append(pad)
            except (ValueError, struct.error, shapely.GEOSException) as error:
                self.warnings.append(f"Pads6[{i}] {error}")

    def _bodies(self, ole):
        for i, offset, (data,) in optional_records(ole, "ComponentBodies6", 12):
            try:
                owner = integer(data, 7, "H")
                if owner >= len(self.parts):
                    continue
                part = self.parts[owner]
                _, body = region_polygon(data)
                if body is not None and body.area > 0 and face(part) in OUTER.values():
                    obj = Copper(face(part), None, ref_of(part), None, "ComponentBodies6", i, offset, body)
                    self.parts_by_id[owner].append(obj)
                    self.bodies.append(obj)
            except (ValueError, struct.error, shapely.GEOSException) as error:
                self.warnings.append(f"ComponentBodies6[{i}] {error}")

    def _vias(self, ole, nets, order):
        for i, offset, (data,) in optional_records(ole, "Vias6", 3):
            try:
                center, hole, sizes = geometry.via_dimensions(data, order)
            except (ValueError, struct.error) as error:
                self.warnings.append(f"Vias6[{i}] {error}")
                continue
            net, lands = nets.get(integer(data, 3, "H")), {}
            for code, size in sizes.items():
                if code in LAYERS and size > 0:
                    land = Copper(LAYERS[code], net, None, None, "Vias6", i, offset,
                                  center.buffer(size / 2, quad_segs=64))
                    self.copper.append(land)
                    lands[land.layer] = land
            if lands.keys() >= {"top", "bottom"}:
                self.vias.append((center, hole, sizes, lands))

    def drawing_openings(self):
        """Show drill walls without treating plated holes as board cutouts."""
        yield from (o for o in self.openings if o.stream != "Pads6")
        yield from (o for o, _, _ in self.drills)
        yield from (p.buffer(hole / 2, quad_segs=64) for p, hole, _, _ in self.vias)

    def boundary(self, xy, layer):
        point = Point(xy)
        i, offset, _ = min(self.regions, key=lambda r: point.distance(r[2].boundary))
        return {"stream": "BoardRegions", "index": i, "offset": offset, "xy_mm": xy, "layer": layer}


def witness(a, b=None, distance=None, label=None):
    result = {"a": a}
    if b:
        result["b"] = b
    if distance is not None:
        result["measurement_mm"] = distance
    if label:
        result["label"] = label
    return result


def gap(first, second):
    a, b = nearest_points(first.polygon, second.polygon)
    return witness(first.anchor(a), second.anchor(b), a.distance(b))


def selected_parts(board, section, key, auto):
    if key not in section:
        return [p for p in board.parts if auto(ref_of(p), p["hints"])]
    requested = {x.casefold() for x in names(section[key], key)}
    found = set()
    parts = []
    for part in board.parts:
        matches = requested & {ref_of(part).casefold(), (part["source_ref"] or "").casefold()}
        if matches:
            found.update(matches)
            parts.append(part)
    if requested - found:
        raise ValueError(f"{key} 未匹配位号 {sorted(requested - found)}")
    return parts


def selected_nets(board, plan, key, regex):
    if key not in plan:
        return {net for net in board.nets if regex.search(net)}
    requested = names(list(plan[key]) if isinstance(plan[key], dict) and key == "power_nets" else plan[key], key)
    if requested - board.nets:
        raise ValueError(f"{key} 未匹配网络 {sorted(requested - board.nets)}")
    return requested
