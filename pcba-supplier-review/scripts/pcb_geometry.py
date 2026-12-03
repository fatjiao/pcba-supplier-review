"""Measure Altium PCB outer copper and supported board-surface distances."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from heapq import heappop, heappush
import json
import math
from pathlib import Path
import re
from statistics import median
import struct

from altium_io import UNIT_MM, integer, legacy_copper_order, records, text_fields, units

try:
    import numpy as np
    import olefile
    import shapely
    from shapely.affinity import affine_transform, rotate, translate
    from shapely.geometry import LineString, Point, Polygon, box
    from shapely.ops import nearest_points
    from shapely.strtree import STRtree
    from pcb_surface_paths import cross_face_paths, same_face_path, wall_portal_candidates
except ImportError as error:
    raise SystemExit("Install the PCB geometry dependency first: python -m pip install olefile shapely") from error


OUTER = {1: "top", 32: "bottom"}
MECHANICAL_ONE = 57
GEOMETRY_TOLERANCE_MM = 0.000001
ALIGNMENT_TOLERANCE_MM = 0.01
SAMPLE_STEP_MM = 0.01
VENT_MAX_DIAMETER_MM = 1.5
MOUNT_HOLE_DIAMETER_MM = (2.7, 6.6)
OPENING_HOLE_RATIO = 1.2


def named_records(ole, name):
    return [text_fields(values[0]) for _, _, values in records(ole, name)]


@dataclass(frozen=True)
class Copper:
    layer: str
    net: str | None
    ref: str | None
    pad: str | None
    stream: str
    index: int
    offset: int
    polygon: object

    def anchor(self, point):
        return {
            "net": self.net,
            "ref": self.ref,
            "pad": self.pad,
            "layer": self.layer,
            "stream": self.stream,
            "index": self.index,
            "offset": self.offset,
            "xy_mm": point_coordinates(point),
        }


@dataclass(frozen=True)
class Route:
    stream: str
    index: int
    offset: int
    width: float
    centerline: object
    gm1_object: int | None = None
    aperture: int | None = None

    @property
    def void(self):
        return self.centerline.buffer(self.width / 2, quad_segs=64)


@dataclass(frozen=True)
class Opening:
    id: str
    polygon: object
    stream: str
    index: int
    offset: int
    ref: str | None = None
    pad: str | None = None
    pad_outer_diameter: float | None = None


@dataclass(frozen=True)
class ComponentProjection:
    ref: str
    polygon: object
    stream: str
    index: int | None = None
    offset: int | None = None


@dataclass(frozen=True)
class FloatingConductor:
    id: str
    polygon: object
    evidence: str


def point_coordinates(point):
    return [round(point.x, 9), round(point.y, 9)]


def pad_polygon(x, y, width, height, shape, rotation, alternate, corner_percent):
    left, bottom = -width / 2, -height / 2
    right, top = width / 2, height / 2
    if alternate == 9:
        radius = min(width, height) * corner_percent / 200
        polygon = box(left + radius, bottom + radius, right - radius, top - radius)
        if radius > 0:
            polygon = polygon.buffer(radius, quad_segs=64)
    elif alternate not in (0, shape):
        raise ValueError(f"Unsupported alternate pad shape code {alternate}")
    elif shape == 1:
        minor = min(width, height)
        endpoints = [(left + minor / 2, bottom + minor / 2), (right - minor / 2, top - minor / 2)]
        axis = Point(endpoints[0]) if endpoints[0] == endpoints[1] else LineString(endpoints)
        polygon = axis.buffer(minor / 2, quad_segs=64)
    elif shape == 2:
        polygon = box(left, bottom, right, top)
    elif shape == 3:
        chamfer = min(width, height) * (1 - math.sqrt(0.5)) / 2
        polygon = Polygon(
            [(left + chamfer, bottom), (right - chamfer, bottom), (right, bottom + chamfer),
             (right, top - chamfer), (right - chamfer, top), (left + chamfer, top),
             (left, top - chamfer), (left, bottom + chamfer)]
        )
    else:
        raise ValueError(f"Unsupported pad shape code {shape}")
    return translate(rotate(polygon, rotation, origin=(0, 0)), x, y)


def region_polygon(data):
    metadata_end = 22 + integer(data, 18)
    fields = text_fields(data[22:metadata_end])
    cursor = metadata_end
    rings = []
    for _ in range(1 + integer(data, 14, "H")):
        count = integer(data, cursor)
        cursor += 4
        ring = [
            tuple(x * UNIT_MM for x in struct.unpack_from("<dd", data, cursor + 16 * i))
            for i in range(count)
        ]
        cursor += 16 * count
        rings.append(ring)
    if not rings or len(rings[0]) < 3:
        return fields, None
    polygon = Polygon(rings[0], rings[1:])
    return fields, shapely.make_valid(polygon)


def arc_axis(x, y, radius, start, end):
    degrees = (end - start) % 360 or 360
    pieces = max(4, math.ceil(degrees / 0.25))
    t = np.linspace(math.radians(start), math.radians(start + degrees), pieces + 1)
    return LineString(np.column_stack((x + radius * np.cos(t), y + radius * np.sin(t))))


def polygon_parts(geometry):
    if geometry.geom_type == "Polygon":
        return [geometry]
    return [part for child in getattr(geometry, "geoms", []) for part in polygon_parts(child)]


def verify_stack(ole, outer_clearance_only=False):
    board = named_records(ole, "Board6")[0]
    if any(board.get(key) for key in ("V9_SUBSTACK1_ID", "LAYERSUBSTACK_V8_1ID")):
        raise ValueError("Multiple board stacks are outside the supported geometry models")
    copper_stack = [
        board.get(key.removesuffix("_COPTHICK") + "_NAME", key)
        for key, value in board.items()
        if key.startswith("V9_STACK_LAYER") and key.endswith("_COPTHICK")
        and value and value not in ("0", "0mil", "0mm")
    ]
    if outer_clearance_only:
        order = legacy_copper_order(board)
        if not order or (copper_stack and len(copper_stack) != len(order)):
            raise ValueError("Could not verify a consistent copper layer order from Board6")
        if any(board.get(key, "").upper() == "TRUE" for key in ("V9_SUBSTACK0_ISFLEX", "LAYERSUBSTACK_V8_0ISFLEX")):
            raise ValueError("Flexible layer stacks are outside the outer copper clearance model")
        if ole.exists("EmbeddedBoards6/Header") and integer(ole.openstream("EmbeddedBoards6/Header").read()):
            raise ValueError("Embedded board panels require the individual source PCB for outer clearance")
        names = copper_stack or [board.get(f"LAYER{code}NAME", f"Layer {code}") for code in order]
        return names, set(order)
    if copper_stack and len(copper_stack) != 2:
        raise ValueError(f"Found {len(copper_stack)} copper layers; use --outer-clearance-only for supported multilayer outer clearance")
    if not copper_stack and (board.get("LAYER1NEXT"), board.get("LAYER32PREV")) != ("32", "1"):
        raise ValueError("Could not verify a supported two-layer stack from the PCB document")
    return copper_stack or ["Top Layer", "Bottom Layer"]


def body_projections(ole, components):
    """Use native component body region outlines when the optional stream is readable."""
    stream = "ComponentBodies6"
    if not ole.exists(f"{stream}/Data") or not ole.exists(f"{stream}/Header"):
        return []
    result = []
    try:
        for index, offset, (data,) in records(ole, stream, 12):
            owner = integer(data, 7, "H")
            ref = components[owner].get("SOURCEDESIGNATOR") if owner < len(components) else None
            if not vent_component(ref):
                continue
            _, polygon = region_polygon(data)
            if polygon is not None and polygon.is_valid and not polygon.is_empty and math.isfinite(polygon.area):
                result.append(ComponentProjection(ref, polygon, stream, index, offset))
    except (ValueError, IndexError, struct.error, shapely.GEOSException):
        return []
    return result


def read_native(path, *, outer_clearance_only=False, component_projections=None):
    copper, cutouts, holes, mechanical = [], [], [], []
    plated_slots = 0
    with olefile.OleFileIO(str(path)) as ole:
        if outer_clearance_only:
            stack, layer_codes = verify_stack(ole, outer_clearance_only=True)
        else:
            stack = verify_stack(ole)
        nets = [item["NAME"] for item in named_records(ole, "Nets6")]
        components = named_records(ole, "Components6")

        def add(layer, stream, index, offset, data, polygon, pad=None):
            net_no, owner = integer(data, 3, "H"), integer(data, 7, "H")
            if net_no != 65535 and net_no >= len(nets):
                raise ValueError(f"Invalid net index in {stream}[{index}]")
            net = nets[net_no] if net_no < len(nets) else None
            ref = components[owner].get("SOURCEDESIGNATOR") if owner < len(components) else None
            copper.append(Copper(OUTER[layer], net, ref, pad, stream, index, offset, polygon))

        for index, offset, values in records(ole, "Pads6", 2, blocks=6):
            pad = values[0][1:].decode("cp936", errors="replace")
            data, extra = values[4:]
            layer = data[0]
            if outer_clearance_only and layer not in (*OUTER, 74):
                continue
            x, y, tx, ty, _, _, bx, by, diameter = units(data, 13, 9)
            angle = integer(data, 52, "d")
            if outer_clearance_only:
                if diameter and not data[60]:
                    continue
                # Both simple and top/middle/bottom pads store their outer sizes in the base record.
                if len(data) < 63 or data[62] not in {0, 1} or (extra and len(extra) < 596) or any(extra[275:531]):
                    raise ValueError(f"Pads6[{index}] has an unsupported outer-layer pad stack or hole offset")
                if layer == 74 and len(data) >= 120 and data[114:118] not in {
                    b"\0\0\0\0", b"\x0f\0\x03\x01", b"\x20\0\0\x01",
                }:
                    raise ValueError(f"Pads6[{index}] has an unverified multilayer pad span")
            hole_shape = extra[262] if len(extra) >= 596 else 0
            plated = bool(diameter and data[60])
            # A verified plated square drill keeps its outer copper land. An
            # unplated square drill would need its own board-opening geometry.
            if diameter and hole_shape not in (0, 2) and not (hole_shape == 1 and plated):
                raise ValueError(f"Unsupported drill shape {hole_shape} in Pads6[{index}]")
            if diameter and plated and hole_shape == 2:
                plated_slots += 1
            if diameter and not plated:
                center = Point(x, y)
                if hole_shape == 2:
                    length = max(units(extra, 263, 1)[0], diameter)
                    axis_length = length - diameter
                    axis = LineString([(-axis_length / 2, 0), (axis_length / 2, 0)])
                    drill_angle = integer(extra, 267, "d") + angle
                    center = translate(rotate(axis, drill_angle, origin=(0, 0)), x, y)
                owner = integer(data, 7, "H")
                ref = components[owner].get("SOURCEDESIGNATOR") if owner < len(components) else None
                holes.append(Opening(f"npth-{index}", center.buffer(diameter / 2, quad_segs=64),
                                     "Pads6", index, offset, ref, pad, max(min(tx, ty), min(bx, by))))
                continue
            for side, width, height, code, alternate_at, corner_at in (
                (1, tx, ty, 49, 532, 564), (32, bx, by, 51, 563, 595),
            ):
                if layer not in (side, 74) or min(width, height) <= 0:
                    continue
                alternate = extra[alternate_at] if len(extra) >= 596 else 0
                corner = extra[corner_at] if len(extra) >= 596 else 0
                polygon = pad_polygon(x, y, width, height, data[code], angle, alternate, corner)
                add(side, "Pads6", index, offset, data, polygon, pad)

        for index, offset, (data,) in records(ole, "Vias6", 3):
            x, y, diameter, _ = units(data, 13, 4)
            via_span = set(data[29:31])
            outer_sides = via_span & OUTER.keys()
            mode = 0
            if outer_clearance_only:
                if len(data) < 31 or not via_span <= layer_codes or len(via_span) != 2:
                    raise ValueError(f"Vias6[{index}] has an unverified layer span")
                mode = data[74] if len(data) > 74 else 0
                if outer_sides and mode and (mode not in {1, 2} or len(data) < 203):
                    raise ValueError(f"Vias6[{index}] has an unsupported outer diameter table")
            for side in outer_sides:
                # Altium's 32-entry complex via table stores the two outer lands at indices 0 and 31.
                outer_diameter = units(data, 75 if side == 1 else 199, 1)[0] if mode else diameter
                if outer_diameter > 0:
                    add(side, "Vias6", index, offset, data, Point(x, y).buffer(outer_diameter / 2, quad_segs=64))

        for stream, record_type in (("Tracks6", 4), ("Arcs6", 1)):
            for index, offset, (data,) in records(ole, stream, record_type):
                layer = data[0]
                if layer not in (*OUTER, MECHANICAL_ONE) or data[2] == 2:
                    continue
                if stream == "Tracks6":
                    x1, y1, x2, y2, width = units(data, 13, 5)
                    axis = LineString([(x1, y1), (x2, y2)])
                else:
                    x, y, radius = units(data, 13, 3)
                    start, end = struct.unpack_from("<dd", data, 25)
                    width = units(data, 41, 1)[0]
                    axis = arc_axis(x, y, radius, start, end)
                if width <= 0:
                    continue
                if layer == MECHANICAL_ONE:
                    if not outer_clearance_only:
                        mechanical.append(Route(stream, index, offset, width, axis))
                else:
                    add(layer, stream, index, offset, data, axis.buffer(width / 2, quad_segs=64))

        for index, offset, (data,) in records(ole, "Fills6", 6):
            if data[0] not in OUTER or data[2] == 2:
                continue
            x1, y1, x2, y2 = units(data, 13, 4)
            polygon = box(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            add(data[0], "Fills6", index, offset, data, rotate(polygon, integer(data, 29, "d")))

        for index, offset, (data,) in records(ole, "Regions6", 11):
            fields, polygon = region_polygon(data)
            if polygon is None:
                continue
            if fields.get("ISBOARDCUTOUT") == "TRUE":
                if not outer_clearance_only:
                    cutouts.append(Opening(f"board-cutout-{index}", polygon, "Regions6", index, offset))
            elif data[0] in OUTER and data[2] != 2 and fields.get("KIND", "0") == "0":
                add(data[0], "Regions6", index, offset, data, polygon)

        outline = None
        if not outer_clearance_only:
            board_regions = [region_polygon(data)[1] for _, _, (data,) in records(ole, "BoardRegions", 11)]
            outlines = [part for geometry in board_regions if geometry is not None for part in polygon_parts(geometry)]
            if not outlines:
                raise ValueError("No supported BoardRegions outline in the PCB document")
            outline = shapely.union_all(outlines)
            if component_projections is not None:
                component_projections.extend(body_projections(ole, components))
    if not copper:
        raise ValueError("No supported outer-layer copper primitives in the PCB document")
    return copper, outline, cutouts + holes, mechanical, plated_slots, stack


def route_ids(values, name, minimum):
    if values is None:
        return set()
    if not isinstance(values, list) or not values or any(type(item) is not int or item < minimum for item in values):
        raise ValueError(f"mechanical_route.{name} must be a nonempty list of integer IDs >= {minimum}")
    return set(values)


def gerber_routes(path, apertures, object_indices):
    if not apertures and not object_indices:
        raise ValueError("Select confirmed machining objects in mechanical_route.object_indices or apertures")
    try:
        from gerbonara import GerberFile, graphic_objects
        from gerbonara.apertures import CircleAperture
        from gerbonara.utils import MM
    except ImportError as error:
        raise ValueError("Routing Gerber parsing requires gerbonara: python -m pip install gerbonara") from error
    objects = GerberFile.open(str(path)).objects
    routes = []
    for index, item in enumerate(objects):
        aperture = getattr(item, "aperture", None)
        code = getattr(aperture, "original_number", None)
        if (object_indices and index not in object_indices) or (apertures and code not in apertures):
            continue
        if not isinstance(aperture, CircleAperture) or aperture.hole_dia or getattr(item, "polarity_dark", True) is False:
            raise ValueError(f"Unsupported selected routing Gerber aperture D{code} on object {index}")
        if isinstance(item, graphic_objects.Line):
            coords = [(item.x1, item.y1), (item.x2, item.y2)]
        elif isinstance(item, graphic_objects.Arc):
            subdivisions = list(item.approximate(max_error=0.001, unit=MM, clip_max_error=False))
            coords = [(subdivisions[0].x1, subdivisions[0].y1), *[(part.x2, part.y2) for part in subdivisions]]
        else:
            raise ValueError(f"Selected routing Gerber aperture D{code} has a non-routing object {index}")
        coordinate_unit = item.unit if isinstance(item, graphic_objects.Line) else subdivisions[0].unit
        axis = LineString([(MM(x, coordinate_unit), MM(y, coordinate_unit)) for x, y in coords])
        routes.append(Route("GM1", index, 0, MM(aperture.diameter, aperture.unit), axis, index, code))
    missing_objects = object_indices - {route.index for route in routes}
    missing_apertures = apertures - {route.aperture for route in routes}
    if missing_objects:
        raise ValueError(f"Confirmed routing object IDs do not match the file and aperture selection: {sorted(missing_objects)}")
    if missing_apertures:
        raise ValueError(f"Confirmed routing apertures are absent from the selected objects: {sorted(missing_apertures)}")
    return routes


def register_routes(plotted, native):
    """Solve a translation using route signatures, then validate all matched centerlines."""
    candidates = []
    for route in plotted:
        anchor = route.centerline.centroid
        matches = []
        for item in native:
            if abs(route.width - item.width) > ALIGNMENT_TOLERANCE_MM:
                continue
            if abs(route.centerline.length - item.centerline.length) > 2 * ALIGNMENT_TOLERANCE_MM:
                continue
            target = item.centerline.centroid
            offset = target.x - anchor.x, target.y - anchor.y
            axis = translate(route.centerline, *offset)
            if axis.hausdorff_distance(item.centerline) <= ALIGNMENT_TOLERANCE_MM:
                matches.append((item, offset))
        if not matches:
            raise ValueError(f"GM1 object {route.gm1_object} lacks a matching native Mechanical1 primitive")
        candidates.append(matches)
    anchor = min(candidates, key=len)
    solutions = []
    for _, proposed in anchor:
        match_set, offsets = [], []
        for options in candidates:
            matching = [
                (math.dist(proposed, offset), item, offset)
                for item, offset in options if math.dist(proposed, offset) <= ALIGNMENT_TOLERANCE_MM
            ]
            if not matching:
                break
            _, item, offset = min(matching, key=lambda choice: choice[0])
            match_set.append(item)
            offsets.append(offset)
        if len(match_set) != len(plotted):
            continue
        if len({(item.stream, item.index) for item in match_set}) != len(match_set):
            continue
        dx, dy = (median(values) for values in zip(*offsets))
        errors = [
            translate(a.centerline, dx, dy).hausdorff_distance(b.centerline)
            for a, b in zip(plotted, match_set)
        ]
        if max(errors) > ALIGNMENT_TOLERANCE_MM:
            continue
        if not any(math.dist((dx, dy), previous[0]) <= ALIGNMENT_TOLERANCE_MM for previous in solutions):
            solutions.append(((dx, dy), match_set, max(errors)))
    if len(solutions) != 1:
        raise ValueError("Cannot uniquely register the selected GM1 routes to native Mechanical1")
    (dx, dy), matched, error = solutions[0]
    routes = [
        Route(b.stream, b.index, b.offset, a.width, translate(a.centerline, dx, dy), a.index, a.aperture)
        for a, b in zip(plotted, matched)
    ]
    return routes, {"method": "matched_native_mechanical1", "translation_mm": [dx, dy],
                    "maximum_centerline_error_mm": error, "matched_primitives": len(routes)}


def explicit_registration(plotted, native, matches):
    if not isinstance(matches, list) or len(matches) < 2:
        raise ValueError("Supply at least two independently identified GM1 and PCB datum correspondences")
    deltas = []
    points = set()
    for match in matches:
        gm1, pcb = tuple(match["gm1_mm"]), tuple(match["pcb_mm"])
        if len(gm1) != 2 or len(pcb) != 2 or not all(math.isfinite(value) for value in gm1 + pcb):
            raise ValueError("Datum correspondences must be two finite millimeter coordinates each")
        points.add(gm1)
        deltas.append(tuple(p - g for p, g in zip(pcb, gm1)))
    if len(points) < 2:
        raise ValueError("Datum correspondences must represent distinct positions")
    dx, dy = (median(values) for values in zip(*deltas))
    error = max(math.dist((dx, dy), value) for value in deltas)
    if error > ALIGNMENT_TOLERANCE_MM:
        raise ValueError("Datum correspondences do not support an unrotated GM1 translation")
    calibrated = []
    for route in plotted:
        axis = translate(route.centerline, dx, dy)
        closest = [
            item for item in native if abs(item.width - route.width) <= ALIGNMENT_TOLERANCE_MM
            and item.centerline.hausdorff_distance(axis) <= ALIGNMENT_TOLERANCE_MM
        ]
        if len(closest) == 1:
            item = closest[0]
            calibrated.append(Route(item.stream, item.index, item.offset, route.width, axis, route.index, route.aperture))
        else:
            calibrated.append(Route("GM1", route.index, 0, route.width, axis, route.index, route.aperture))
    return calibrated, {
        "method": "supplied_datum_correspondences", "translation_mm": [dx, dy], "maximum_datum_error_mm": error,
        "matched_primitives": sum(item.stream != "GM1" for item in calibrated),
    }


def min_shape_distance(rows, target):
    if not rows:
        return None
    row = min(rows, key=lambda item: item.polygon.distance(target))
    a, xy = nearest_points(row.polygon, target)
    return {"mm": a.distance(xy), "a": row.anchor(a), "xy_mm": point_coordinates(xy)}


def route_report(routes, native_openings, by_layer, outline):
    voids = [(route, route.void) for route in routes]
    groups = polygon_parts(shapely.union_all([void for _, void in voids]))
    details = []
    for route, void in voids:
        details.append({
            "gm1_object": route.gm1_object,
            "aperture": route.aperture,
            "width_mm": route.width,
            "centerline_mm": [list(point) for point in route.centerline.coords],
            "native_stream": route.stream if route.stream != "GM1" else None,
            "native_index": route.index if route.stream != "GM1" else None,
            "native_offset": route.offset if route.stream != "GM1" else None,
            "copper": {layer: min_shape_distance(rows, void) for layer, rows in by_layer.items()},
            "native_cutouts": [
                opening.id for opening in native_openings if void.intersection(opening.polygon).area > 0.000001
            ],
            "overlap_mm2": {
                layer: sum(row.polygon.intersection(void).area for row in rows if row.polygon.intersects(void))
                for layer, rows in by_layer.items()
            },
        })
    group_details = [
        {"bounds_mm": list(group.bounds), "outside_outline_mm2": group.difference(outline).area,
         "gm1_objects": [route.gm1_object for route, void in voids
                         if route.gm1_object is not None and void.intersects(group)]}
        for group in groups
    ]
    return details, group_details


def seam_coordinates(geometry, step):
    if geometry.geom_type == "Point":
        return [np.array([geometry.y])]
    if geometry.geom_type == "LineString":
        start, end = geometry.bounds[1], geometry.bounds[3]
        count = max(2, math.ceil((end - start) / step) + 1)
        return [np.linspace(start, end, count)]
    return [points for part in getattr(geometry, "geoms", []) for points in seam_coordinates(part, step)]


def build_seams(surface, routes, openings):
    """Sample transverse crossings; distances to the endpoints have a 2-Lipschitz bound."""
    seam_specs = set()
    for route in routes:
        coords = route.centerline.coords
        first, last = coords[0], coords[-1]
        if first == last:
            continue
        angle = math.atan2(last[1] - first[1], last[0] - first[0]) % math.pi
        ny, nx = math.cos(angle), -math.sin(angle)
        center = route.centerline.centroid
        center_x = nx * center.x + ny * center.y
        for fraction in (-0.467, -0.30, 0, 0.30, 0.467):
            seam_specs.add((round(angle, 7), round(center_x + route.width * fraction, 5)))
    for opening in openings:
        if opening.polygon.area <= 0:
            continue
        center = opening.polygon.centroid
        seam_specs.update(((0.0, round(center.y, 5)), (round(math.pi / 2, 7), -round(center.x, 5))))
    seams, transformed = [], {}
    for angle, cut_at in sorted(seam_specs):
        params = (-math.sin(angle), math.cos(angle), math.cos(angle), math.sin(angle), 0, 0)
        if angle not in transformed:
            transformed[angle] = affine_transform(surface, params)
        surface_in_frame = transformed[angle]
        _, ymin, _, ymax = surface_in_frame.bounds
        section = LineString([(cut_at, ymin - 1), (cut_at, ymax + 1)])
        segments = seam_coordinates(surface_in_frame.intersection(section), SAMPLE_STEP_MM)
        positions = np.sort(np.concatenate(segments)) if segments else np.empty(0)
        points = shapely.points(np.full(len(positions), cut_at), positions)
        seams.append((cut_at, params, positions, points))
    return seams


def box_near(a, b, radius):
    left, bottom, right, top = b.bounds
    return a.intersection(box(left - radius, bottom - radius, right + radius, top + radius))


def seam_lower_bound(a, b, radius, seams, planar):
    left, right = box_near(a, b, radius), box_near(b, a, radius)
    if left.is_empty or right.is_empty:
        return planar
    bound, transformed = planar, {}
    for cut, params, positions, samples in seams:
        if params not in transformed:
            transformed[params] = affine_transform(left, params), affine_transform(right, params)
        first, second = transformed[params]
        al, ab, ar, at = first.bounds
        bl, bb, br, bt = second.bounds
        if not (ar < cut < bl or br < cut < al):
            continue
        low, high = max(ab, bb) - radius, min(at, bt) + radius
        i, j = np.searchsorted(positions, [low - SAMPLE_STEP_MM, high + SAMPLE_STEP_MM])
        if i == j:
            return radius
        points = samples[i:j]
        sample_bound = float(np.min(shapely.distance(first, points) + shapely.distance(second, points)))
        bound = max(bound, min(radius, sample_bound - SAMPLE_STEP_MM))
    return bound


def evidence(a, b, surface, openings):
    start, end = nearest_points(a.polygon, b.polygon)
    distances = {"mm": start.distance(end), "a": a.anchor(start), "b": b.anchor(end)}
    if surface is None:
        return distances
    segment = Point(start.x, start.y) if start.equals(end) else LineString([start, end])
    return {
        **distances,
        "crosses_voids": [opening.id for opening in openings if opening.polygon.intersection(segment).length > GEOMETRY_TOLERANCE_MM],
        "continuous_surface": bool(surface.covers(segment)),
    }


def measure(a, b, surface, openings, seams, radius, thickness=None):
    if not a or not b:
        return None
    ap, bp = [item.polygon for item in a], [item.polygon for item in b]
    tree = STRtree(bp)
    pairs, distances = tree.query_nearest(ap, return_distance=True, all_matches=False)
    minimum_index = int(np.argmin(distances))
    near = evidence(a[pairs[0, minimum_index]], b[pairs[1, minimum_index]], surface, openings)
    if surface is None:
        return {"planar_clearance": near}
    if thickness is None and near["continuous_surface"]:
        return {"planar_clearance": near, "creepage": {"lower_mm": near["mm"], "upper_mm": near["mm"],
                "exact": True, "path": near, "examined_pairs": 1}}
    radius = max(radius, near["mm"] + 0.1)
    matched = tree.query(ap, predicate="dwithin", distance=radius)
    bounds = []
    witness = None
    for i, j in zip(*matched):
        current = evidence(a[i], b[j], surface, openings)
        xy_bound = current["mm"]
        if current["continuous_surface"]:
            if witness is None or current["mm"] < witness["mm"]:
                witness = current
        else:
            xy_bound = seam_lower_bound(ap[i], bp[j], radius, seams, xy_bound)
        bounds.append((xy_bound, current))
    bounds.sort(key=lambda item: item[0])
    lower, limiting = bounds[0] if bounds else (radius, near)
    lower = min(lower, radius)
    if thickness is not None:
        return {"lower_mm": math.hypot(lower, thickness), "thickness_mm": thickness,
                "a": limiting["a"], "b": limiting["b"], "examined_pairs": len(bounds)}
    upper = witness["mm"] if witness else None
    return {"planar_clearance": near, "creepage": {
        "lower_mm": lower, "upper_mm": upper, "exact": upper is not None and abs(upper - lower) <= GEOMETRY_TOLERANCE_MM,
        "path": witness, "examined_pairs": len(bounds),
    }}


def select(copper, selector):
    getters = {
        "nets": lambda item: item.net,
        "refs": lambda item: item.ref,
        "pads": lambda item: (item.ref, item.pad),
        "objects": lambda item: (item.stream, item.index),
    }
    if not isinstance(selector, dict) or not selector or set(selector) - getters.keys():
        raise ValueError("A scope selector needs one or more of nets, refs, pads or objects")
    filters = {}
    for key, values in selector.items():
        if not isinstance(values, list) or not values:
            raise ValueError(f"Selector {key} must be a nonempty list")
        if key == "pads":
            filters[key] = {(item["ref"], str(item["pad"])) for item in values}
        elif key == "objects":
            if any(not isinstance(item, dict) or not isinstance(item.get("stream"), str)
                   or type(item.get("index")) is not int or item["index"] < 0 for item in values):
                raise ValueError("Each objects selector needs a stream and a nonnegative record index")
            filters[key] = {(item["stream"], item["index"]) for item in values}
        else:
            filters[key] = set(values)
    rows = [item for item in copper if all(getters[key](item) in values for key, values in filters.items())]
    for key, values in filters.items():
        missing = values - {getters[key](item) for item in rows}
        if missing:
            raise ValueError(f"Selector {key} does not match outer copper: {sorted(missing, key=str)}")
    return {layer: [item for item in rows if item.layer == layer] for layer in OUTER.values()}


def positive_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a positive finite number")
    return float(value)


def source(path):
    with path.open("rb") as stream:
        return {"filename": path.name, "sha256": sha256(stream.read()).hexdigest()}


def reconcile_openings(native, routes, route_options):
    """Require a choice when nominal fabrication geometry disagrees on one opening."""
    routed = shapely.union_all([item.polygon for item in routes])
    tolerant = routed.buffer(ALIGNMENT_TOLERANCE_MM)
    conflicts = [
        opening.id for opening in native if opening.stream == "Regions6"
        and opening.polygon.intersection(routed).area > 0.000001
        and opening.polygon.difference(tolerant).area > 0.000001
    ]
    if conflicts and route_options.get("confirmed_routes_override_cutouts") is not True:
        raise ValueError("Registered route conflicts with overlapping native Board Cutout "
                         + ", ".join(conflicts)
                         + "; confirm fabrication geometry before choosing the route override")
    return [opening for opening in native if opening.id not in conflicts] + routes, conflicts


def outline_polygon(value, label):
    if (not isinstance(value, list) or len(value) < 3
            or any(not isinstance(xy, list) or len(xy) != 2
                   or any(type(v) not in (int, float) or not math.isfinite(v) for v in xy) for xy in value)):
        raise ValueError(f"{label} needs at least three finite [x, y] pairs in native millimeters")
    polygon = Polygon(value)
    if not polygon.is_valid or polygon.area <= 0:
        raise ValueError(f"{label} must form a valid polygon with positive area")
    return polygon


def evaluate_floating_bridge(first, second, conductors, min_segment_mm=1.0):
    """Compare the direct planar gap with paths through confirmed floating conductors."""
    threshold = positive_number(min_segment_mm, "min_segment_mm")
    conductors = list(conductors)
    names = ["a", "b"]
    shapes = [first, second]
    evidence_by_id = {}
    for item in conductors:
        if (not isinstance(item.id, str) or not item.id.strip() or item.id in names
                or not isinstance(item.evidence, str) or not item.evidence.strip()):
            raise ValueError("Floating conductors need unique nonempty ids and confirmation evidence")
        names.append(item.id)
        shapes.append(item.polygon)
        evidence_by_id[item.id] = item.evidence
    if any(shape is None or shape.is_empty or not shape.is_valid for shape in shapes):
        raise ValueError("Floating bridge requires valid nonempty conductor geometry")

    direct = float(first.distance(second))
    best = {0: (0.0, 0)}
    previous = {}
    queue = [(0.0, 0, 0)]
    while queue:
        length, steps, index = heappop(queue)
        if best[index] != (length, steps):
            continue
        if index == 1:
            break
        for target in range(1, len(shapes)):
            if target == index:
                continue
            gap = direct if index == 0 and target == 1 else float(shapes[index].distance(shapes[target]))
            # The direct endpoint gap remains the reference. Apply the configured
            # deduction only to segments in a chain involving floating metal.
            effective = 0.0 if (index != 0 or target != 1) and gap < threshold else gap
            score = length + effective, steps + 1
            if target not in best or score < best[target]:
                best[target] = score
                previous[target] = index, gap, effective
                heappush(queue, (*score, target))

    chain, segments = [], []
    cursor = 1
    while cursor != 0:
        origin, gap, effective = previous[cursor]
        start, end = nearest_points(shapes[origin], shapes[cursor])
        segments.append({"from": names[origin], "to": names[cursor], "gap_mm": gap, "effective_mm": effective,
                         "a_xy_mm": point_coordinates(start), "b_xy_mm": point_coordinates(end)})
        if origin != 0:
            chain.append(names[origin])
        cursor = origin
    chain.reverse()
    effective = best[1][0]
    return {"direct_mm": direct, "effective_mm": effective, "reduction_mm": direct - effective,
            "bridged_via": chain, "min_segment_mm": threshold, "segments": list(reversed(segments)),
            "conductor_evidence": {key: evidence_by_id[key] for key in chain},
            "distance_model": "same_face_planar_gap"}


def scope_floating_bridge(config, copper, first, second):
    if not isinstance(config, dict) or set(config) - {"conductors", "min_segment_mm"}:
        raise ValueError("floating_bridge needs confirmed conductors and an optional min_segment_mm")
    threshold = positive_number(config.get("min_segment_mm", 1.0), "min_segment_mm")
    conductors = config.get("conductors")
    if not isinstance(conductors, list) or not conductors:
        raise ValueError("floating_bridge.conductors must be a nonempty list")
    by_layer = {layer: [] for layer in OUTER.values()}
    names = {"a", "b"}
    assignments = set()
    for entry in conductors:
        if not isinstance(entry, dict):
            raise ValueError("Each floating conductor must be an object")
        name, evidence_text = entry.get("id"), entry.get("evidence")
        if (not isinstance(name, str) or not name.strip() or name in names
                or not isinstance(evidence_text, str) or not evidence_text.strip()):
            raise ValueError("Floating conductors need unique nonempty ids and confirmation evidence")
        names.add(name)
        if set(entry) == {"id", "evidence", "selector"}:
            selected = select(copper, entry["selector"])
            for layer, items in selected.items():
                if not items:
                    continue
                identities = {id(item) for item in items}
                if any(item.net is not None for item in items) or identities & assignments:
                    raise ValueError(f"Floating conductor {name} must select only unassigned no-net copper")
                assignments.update(identities)
                polygon = shapely.union_all([item.polygon for item in items])
                by_layer[layer].append(FloatingConductor(name, polygon, evidence_text))
        elif set(entry) == {"id", "evidence", "layer", "outline_xy_mm"} and entry["layer"] in by_layer:
            polygon = outline_polygon(entry["outline_xy_mm"], f"Floating conductor {name}")
            by_layer[entry["layer"]].append(FloatingConductor(name, polygon, evidence_text))
        else:
            raise ValueError(f"Floating conductor {name} needs a selector or a layer and outline_xy_mm")

    result = {}
    for layer, items in by_layer.items():
        endpoints = {id(item) for item in first[layer] + second[layer]}
        connected = [item.polygon for item in copper if item.layer == layer
                     and (item.net is not None or id(item) in endpoints)]
        tree = STRtree(connected)
        omitted = [item.polygon for item in copper if item.layer == layer and item.net is None
                   and id(item) not in assignments and id(item) not in endpoints]
        omitted_tree = STRtree(omitted)
        for item in items:
            if len(tree.query(item.polygon, predicate="intersects")):
                raise ValueError(f"Floating conductor {item.id} touches named or endpoint copper on {layer}")
            if len(omitted_tree.query(item.polygon, predicate="intersects")):
                raise ValueError(f"Floating conductor {item.id} touches unselected copper on {layer}; include the connected copper")
        if first[layer] and second[layer]:
            start = shapely.union_all([item.polygon for item in first[layer]])
            end = shapely.union_all([item.polygon for item in second[layer]])
            result[layer] = evaluate_floating_bridge(start, end, items, threshold)
        else:
            result[layer] = None
    return result


def vent_component(ref):
    return bool(ref and re.fullmatch(r"(?:EC|C|RY)\d+[A-Z]*", ref, re.IGNORECASE))


def pad_projections(copper, projections):
    native_refs = {item.ref for item in projections}
    by_ref = defaultdict(dict)
    for item in copper:
        if item.stream == "Pads6" and vent_component(item.ref) and item.ref not in native_refs:
            by_ref[item.ref][item.pad] = item.polygon
    return [ComponentProjection(ref, shapely.union_all(list(pads.values())).envelope, "pad_bounding_box")
            for ref, pads in by_ref.items() if len(pads) >= 2]


def outline_corners(outline):
    corners = []
    for polygon in polygon_parts(outline):
        points = list(polygon.exterior.coords[:-1])
        for index, point in enumerate(points):
            before, after = points[index - 1], points[(index + 1) % len(points)]
            ax, ay = before[0] - point[0], before[1] - point[1]
            bx, by = after[0] - point[0], after[1] - point[1]
            lengths = math.hypot(ax, ay) * math.hypot(bx, by)
            if lengths > 0 and (ax * bx + ay * by) / lengths >= -math.sqrt(3) / 2:
                corners.append(Point(point))
    return corners


def classify_openings(openings, outline, copper=(), *, component_projections=(), isolation_bands=()):
    """Classify likely opening purposes from the native geometry and declared isolation bands."""
    projections = [item for item in component_projections if vent_component(item.ref)]
    projections.extend(pad_projections(copper, projections))
    corners = outline_corners(outline)
    output = []
    for opening in openings:
        polygon = opening.polygon
        if polygon.is_empty or polygon.area <= 0 or polygon.intersection(outline).area <= 0:
            output.append({"id": opening.id, "classification": "unclassified_opening",
                           "classification_basis": "no_area_on_board", "safety_slot_candidate": False})
            continue
        rectangle = list(polygon.minimum_rotated_rectangle.exterior.coords)
        width, length = sorted(math.dist(rectangle[a], rectangle[a + 1]) for a in range(2))
        compactness = 4 * math.pi * polygon.area / polygon.length ** 2
        circular = length / width <= OPENING_HOLE_RATIO and compactness >= 0.85
        center = polygon.centroid
        mount_ref = bool(opening.ref and re.fullmatch(r"(?:MH|MNT|H)\d+[A-Z]*", opening.ref, re.IGNORECASE))
        owner = None
        if circular and not mount_ref and length <= VENT_MAX_DIAMETER_MM:
            owners = [item for item in projections if item.polygon.covers(polygon)]
            if owners:
                owner = min(owners, key=lambda item: (item.ref != opening.ref, item.polygon.area))
        has_annulus = opening.pad_outer_diameter is not None and opening.pad_outer_diameter > length + 0.2
        mount_diameter = MOUNT_HOLE_DIAMETER_MM[0] <= length <= MOUNT_HOLE_DIAMETER_MM[1]
        near_corner = any(center.distance(corner) <= 2.5 * length for corner in corners)
        if owner:
            category, basis = "component_vent_hole", "small_round_opening_under_component_projection"
        elif circular and (mount_ref or mount_diameter or (has_annulus and length >= 1.8)
                           or (near_corner and length >= 1.8)):
            category = "mounting_hole"
            basis = ("mounting_designator" if mount_ref else "mounting_diameter" if mount_diameter else
                     "annular_pad" if has_annulus else "near_outline_corner")
        elif not circular and (length / width >= 2 or compactness < 0.52
                               or any(band.intersection(polygon).area > GEOMETRY_TOLERANCE_MM ** 2
                                      for band in isolation_bands)):
            category, basis = "candidate_safety_slot", "elongated_opening_or_declared_isolation_band"
        else:
            category, basis = "unclassified_opening", "opening_purpose_requires_review"
        row = {"id": opening.id, "classification": category, "classification_basis": basis,
               "width_mm": width, "length_mm": length, "center_xy_mm": point_coordinates(center),
               "safety_slot_candidate": category == "candidate_safety_slot"}
        if owner:
            row["component_projection"] = {"ref": owner.ref, "stream": owner.stream, "index": owner.index,
                                           "offset": owner.offset, "bounds_mm": list(owner.polygon.bounds)}
        output.append(row)
    return output


def scope_path_witnesses(config, first, second, layers, copper, nominal, outline, openings, radius, thickness,
                         automatic_wall_openings=None):
    if nominal is None:
        raise ValueError("Surface paths are only supported for the two-layer surface model")
    if (not isinstance(config, dict) or set(config) - {"same_face", "cross_face"}
            or type(config.get("same_face", False)) is not bool):
        raise ValueError("path_witnesses needs same_face (boolean) or cross_face (object)")
    witnesses = {}
    if config.get("same_face"):
        witnesses["same_face"] = {
            layer: same_face_path(nominal, first[layer], second[layer], (layers[layer] or {}).get("planar_clearance"), radius)
            for layer in OUTER.values()
        }
    if "cross_face" in config:
        wall = wall_portal_candidates(config["cross_face"], nominal, outline, openings, copper, GEOMETRY_TOLERANCE_MM,
                                      automatic_openings=automatic_wall_openings)
        if thickness is not None and wall["wall_thickness_upper_mm"] < thickness:
            raise ValueError("Cross-face wall upper thickness is below minimum_board_thickness_mm")
        witnesses["cross_face"] = {
            "top_to_bottom": cross_face_paths(nominal, first["top"], second["bottom"], wall, radius),
            "bottom_to_top": cross_face_paths(nominal, first["bottom"], second["top"], wall, radius),
        }
    return witnesses


def measure_scopes(copper, scopes, surface, openings, seams, thickness, *, nominal=None, outlines=None,
                   automatic_wall_openings=None):
    measurements = []
    ids = set()
    for scope in scopes:
        if not isinstance(scope["id"], str) or not scope["id"].strip() or scope["id"] in ids:
            raise ValueError("Scope ids must be nonempty and unique")
        ids.add(scope["id"])
        first, second = select(copper, scope["a"]), select(copper, scope["b"])
        for layer in OUTER.values():
            if {id(row) for row in first[layer]} & {id(row) for row in second[layer]}:
                raise ValueError(f"Scope {scope['id']} selects the same copper on both sides")
        threshold = positive_number(scope.get("threshold_mm", 8.3), "threshold_mm")
        radius = positive_number(scope.get("search_mm", threshold + 2), "search_mm")
        if radius < threshold:
            raise ValueError("search_mm must be at least threshold_mm")
        layers = {layer: measure(first[layer], second[layer], surface, openings, seams, radius)
                  for layer in OUTER.values()}
        cross = {"verified": thickness is not None, "top_to_bottom": None, "bottom_to_top": None}
        if thickness is not None:
            cross["top_to_bottom"] = measure(first["top"], second["bottom"], surface, openings, seams, radius, thickness)
            cross["bottom_to_top"] = measure(first["bottom"], second["top"], surface, openings, seams, radius, thickness)
        result = {"id": scope["id"], "a": scope["a"], "b": scope["b"], "threshold_mm": threshold,
                  "layers": layers, "cross_face": cross}
        if "path_witnesses" in scope:
            result["path_witnesses"] = scope_path_witnesses(
                scope["path_witnesses"], first, second, layers, copper, nominal, outlines, openings, radius, thickness,
                automatic_wall_openings
            )
        if "floating_bridge" in scope:
            result["floating_bridge"] = scope_floating_bridge(scope["floating_bridge"], copper, first, second)
        measurements.append(result)
    return measurements


def review_candidates(copper, openings, classifications=()):
    """Inventory CAD objects whose electrical or manufacturing role still needs proof."""
    unnetted = [
        {"stream": item.stream, "index": item.index, "offset": item.offset, "layer": item.layer,
         "ref": item.ref, "pad": item.pad, "bounds_mm": list(item.polygon.bounds)}
        for item in copper if item.net is None
    ]
    by_id = {row["id"]: row for row in classifications}
    sources = [
        {"id": item.id, "stream": item.stream, "index": item.index, "offset": item.offset,
         "ref": item.ref, "pad": item.pad, "bounds_mm": list(item.polygon.bounds),
         "geometry_kind": ("native_cutout" if item.stream == "Regions6" else
                           "unplated_drill" if item.stream == "Pads6" else "selected_manufacturing_route"),
         **by_id.get(item.id, {})}
        for item in openings
    ]
    return {"unnetted_copper": unnetted, "openings": sources,
            "limits": ["A missing CAD net name does not establish electrical isolation.",
                       "Opening geometry does not establish eligibility for a company isolation slot rule."]}


def add_relative_coordinates(value, origin):
    """Keep native coordinates intact and append a report-relative location to paired anchors."""
    if isinstance(value, list):
        for item in value:
            add_relative_coordinates(item, origin)
    elif isinstance(value, dict):
        if "xy_mm" in value:
            value["xy_from_outline_origin_mm"] = [round(coordinate - datum, 9)
                                                   for coordinate, datum in zip(value["xy_mm"], origin)]
        for item in value.values():
            add_relative_coordinates(item, origin)


def outer_clearance(args, options):
    if args.gm1 or options.get("mechanical_route") or "minimum_board_thickness_mm" in options:
        raise ValueError("Outer clearance measures planar copper only; omit routing and minimum board thickness")
    if options.get("include_review_candidates") or options.get("include_relative_coordinates") or "isolation_bands" in options:
        raise ValueError("Board-opening candidates and outline coordinates require the two-layer surface model")
    scopes = options.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        raise ValueError("Outer clearance needs at least one scope with both copper selections")
    copper, _, _, _, _, stack = read_native(args.pcb, outer_clearance_only=True)
    return {
        "schema_version": 1, "pcb": source(args.pcb), "scopes": source(args.scopes),
        "geometry": {"coverage": "outer_clearance_only", "copper_layers": stack,
                     "nets": sorted({item.net for item in copper if item.net})},
        "measurements": measure_scopes(copper, scopes, None, [], [], None),
        "limits": ["Nominal same-face top and bottom copper clearance for the selected objects.",
                   "Inner copper, board edges, routed openings, creepage and cross-face paths are outside this model."],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--pcb", type=Path, required=True)
    parser.add_argument("--routing-gerber", "--gm1", dest="gm1", type=Path,
                        help="Optional manufacturing Gerber. Only explicitly selected objects contribute openings.")
    parser.add_argument("--scopes", type=Path, help="Scope selections, confirmed routing objects, and optional minimum board thickness")
    parser.add_argument("--outer-clearance-only", action="store_true",
                        help="Measure planar top and bottom copper clearance on a supported layer stack")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, ValueError, KeyError, TypeError, IndexError, struct.error, shapely.GEOSException) as error:
        parser.exit(2, f"PCB geometry: {error}\n")


def run(args):
    options = json.loads(args.scopes.read_text(encoding="utf-8-sig")) if args.scopes else {}
    if not isinstance(options, dict):
        raise ValueError("The scope file must contain a JSON object")
    for flag in ("include_review_candidates", "include_relative_coordinates"):
        if flag in options and type(options[flag]) is not bool:
            raise ValueError(f"{flag} must be a boolean")
    if args.out.resolve() in {path.resolve() for path in (args.pcb, args.gm1, args.scopes) if path}:
        raise ValueError("The output path must differ from all source input paths")
    if args.outer_clearance_only:
        result = outer_clearance(args, options)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        return
    route_options = options.get("mechanical_route", {})
    if not isinstance(route_options, dict):
        raise ValueError("mechanical_route must be a JSON object")
    apertures = route_ids(route_options.get("apertures"), "apertures", 1)
    object_indices = route_ids(route_options.get("object_indices"), "object_indices", 0)
    use_routing_gerber = bool(apertures or object_indices)
    if not args.gm1 and (use_routing_gerber or "datum_matches" in route_options):
        raise ValueError("Gerber route selections and datum_matches require --routing-gerber")
    if "datum_matches" in route_options and not use_routing_gerber:
        raise ValueError("datum_matches requires explicitly selected routing Gerber objects")
    if args.gm1 and "widths_mm" in route_options:
        raise ValueError("Use Gerber object selection with --routing-gerber; widths_mm is for native-only routes")
    if "minimum_board_thickness_mm" in options:
        thickness = positive_number(options["minimum_board_thickness_mm"], "minimum_board_thickness_mm")
    else:
        thickness = None
    scopes = options.get("scopes", [])
    if not isinstance(scopes, list) or any(not isinstance(scope, dict) for scope in scopes):
        raise ValueError("scopes must contain a list of scope objects")
    has_wall_search = any(isinstance(scope.get("path_witnesses"), dict)
                          and "cross_face" in scope["path_witnesses"] for scope in scopes)
    classify = options.get("include_review_candidates", False) or has_wall_search
    isolation_polygons = options.get("isolation_bands", [])
    if not isinstance(isolation_polygons, list):
        raise ValueError("isolation_bands must contain a list of polygons in native millimeters")
    isolation_bands = [outline_polygon(points, "An isolation band") for points in isolation_polygons]
    projections = [] if classify else None
    copper, outline, native_openings, mechanical, plated_slots, stack = read_native(
        args.pcb, component_projections=projections
    )
    registration = None
    if use_routing_gerber:
        plotted = gerber_routes(args.gm1, apertures, object_indices)
        if "datum_matches" in route_options:
            routes, registration = explicit_registration(plotted, mechanical, route_options["datum_matches"])
        else:
            routes, registration = register_routes(plotted, mechanical)
    else:
        widths = [positive_number(value, "mechanical route width") for value in route_options.get("widths_mm", [])]
        routes = [route for route in mechanical if any(abs(route.width - width) <= ALIGNMENT_TOLERANCE_MM for width in widths)]
        if widths and not all(any(abs(route.width - width) <= ALIGNMENT_TOLERANCE_MM for route in routes) for width in widths):
            raise ValueError("A confirmed native mechanical route width matched no Mechanical1 primitive")
    routes_openings = [
        Opening(f"gm1-{item.gm1_object}" if item.gm1_object is not None else f"mechanical1-{item.stream}-{item.index}",
                item.void, item.stream, item.index, item.offset)
        for item in routes
    ]
    openings, overridden_cutouts = reconcile_openings(native_openings, routes_openings, route_options)
    opening_classes = classify_openings(openings, outline, copper, component_projections=projections,
                                        isolation_bands=isolation_bands) if classify else []
    excluded_walls = {row["id"] for row in opening_classes
                      if row["classification"] in {"component_vent_hole", "mounting_hole"}}
    automatic_wall_openings = [opening for opening in openings if opening.id not in excluded_walls]
    nominal_board = outline.difference(shapely.union_all([item.polygon for item in openings]))
    board = nominal_board.buffer(GEOMETRY_TOLERANCE_MM)
    by_layer = {layer: [item for item in copper if item.layer == layer] for layer in OUTER.values()}
    outlines = shapely.union_all([polygon.exterior for polygon in polygon_parts(outline)])
    board_edge = {layer: min_shape_distance(rows, outlines) for layer, rows in by_layer.items()}
    board_edge_tracks = {
        layer: min_shape_distance([row for row in rows if row.stream in ("Tracks6", "Arcs6")], outlines)
        for layer, rows in by_layer.items()
    }
    details, groups = route_report(routes, native_openings, by_layer, outline)
    seams = build_seams(board, routes, [item for item in native_openings if item.id not in overridden_cutouts])
    measurements = measure_scopes(copper, scopes, board, openings, seams, thickness,
                                  nominal=nominal_board, outlines=outlines,
                                  automatic_wall_openings=automatic_wall_openings)
    origin = outline.bounds[:2]
    result = {
        "schema_version": 1,
        "pcb": source(args.pcb),
        "gm1": {**source(args.gm1), "registration": registration, "used_for_openings": use_routing_gerber} if args.gm1 else None,
        "scopes": source(args.scopes) if args.scopes else None,
        "geometry": {
            "outline_bounds_mm": list(outline.bounds),
            "coordinate_reference": {"native_units": "mm", "outline_origin_mm": list(origin),
                                     "origin_basis": "BoardRegions outline bounding-box minimum X and Y"},
            "copper_layers": stack,
            "cutout_count": sum(item.stream == "Regions6" for item in native_openings),
            "unplated_drill_count": sum(item.stream == "Pads6" for item in native_openings),
            "plated_slot_count": plated_slots,
            "route_group_count": len(groups),
            "route_segment_count": len(routes),
            "route_model": "registered_gm1" if use_routing_gerber else "selected_native" if routes else "native_cutouts_only",
            "mechanical_route_selection_requires_review": bool((mechanical or args.gm1) and not routes),
            "overridden_native_cutout_ids": overridden_cutouts,
            "route_groups": groups,
            "mechanical_routes": details,
            "native_mechanical1_width_candidates_mm": dict(Counter(round(item.width, 4) for item in mechanical)),
            "nets": sorted({item.net for item in copper if item.net}),
            "copper_primitive_counts": {layer: dict(Counter(item.stream for item in rows)) for layer, rows in by_layer.items()},
        },
        "board_edge": board_edge,
        "board_edge_tracks": board_edge_tracks,
        "measurements": measurements,
        "limits": ["Nominal outer-layer PCB geometry and polygonal curve approximations.",
                   "Component bodies, solder geometry, coating, and enclosure are outside this model.",
                   "Opposite-face results are projected board-surface lower bounds, not measured 3D paths."],
    }
    if options.get("include_review_candidates"):
        result["review_candidates"] = review_candidates(copper, openings, opening_classes)
    if options.get("include_relative_coordinates"):
        for field in ("board_edge", "board_edge_tracks", "measurements"):
            add_relative_coordinates(result[field], origin)
    if any("path_witnesses" in row for row in measurements):
        result["limits"].append("Surface path witnesses use the nominal polygon model. Exact point routes and "
                                "copper-pair bounds apply to the reported scope only.")
    if any("floating_bridge" in row for row in measurements):
        result["limits"].append("Floating bridge results use planar gaps on each modeled face and the configured "
                                "minimum segment. Verify assembly disposition, surface routing and the applicable rule.")
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
