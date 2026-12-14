"""Draw local PCB evidence using the nominal geometry and native placements."""

from collections import defaultdict
from functools import lru_cache
from importlib import import_module
from math import dist, isfinite
import os
from pathlib import Path
import struct

import olefile
from PIL import Image, ImageDraw, ImageFont
from shapely.errors import GEOSException
from shapely.geometry import LineString, MultiPoint, Point, box
from shapely.strtree import STRtree

from pcb_geometry import polygon_parts, read_native, source
from pcb_process_geometry import board_outline


FACES = ("top", "bottom")
PATH_COLOR = "#c41e36"
A_COLOR, A_EDGE = "#62bfba", "#137976"
B_COLOR, B_EDGE = "#f3bd6e", "#9e5a17"
TEXT_COLOR = "#182e3c"
BOARD_COLOR = "#f5f6f7"
FIGURE_SIZE = (960, 500)


@lru_cache(maxsize=None)
def font(size):
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in (windows / "msyhbd.ttc", windows / "msyh.ttc", windows / "simhei.ttf",
                 "NotoSansCJK-Regular.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(str(name), size)
        except OSError:
            continue
    return ImageFont.load_default()


def read_placements(pcb, need_outline):
    reader = import_module("read-altium-pcb")
    outline = None
    with olefile.OleFileIO(str(pcb)) as ole:
        placements = reader.pcb_components(ole)
        if need_outline and ole.exists("BoardRegions/Data"):
            try:
                outline = board_outline(ole)
            except (ValueError, IndexError, struct.error, GEOSException):
                # A missing visual outline does not invalidate a scoped outer-copper measurement.
                pass
    return placements, outline


def xy(point):
    if isinstance(point, (list, tuple)) and len(point) == 2:
        if all(type(value) in (float, int) and isfinite(value) for value in point):
            return tuple(point)
    return None


def path_coordinates(points):
    path = [xy(point) for point in points or []]
    return path if len(path) >= 2 and all(point is not None for point in path) else []


def endpoints(kind, witness):
    a, b = (witness.get(name) or {} for name in ("a", "b"))
    a, b = a.get("anchor", a), b.get("anchor", b)
    if kind == "outline":
        b = {**b, "ref": "Edge", "layer": a.get("layer"), "xy_mm": witness.get("xy_mm") or b.get("xy_mm")}
    if kind == "route-width":
        a = {"ref": "Slot A", "layer": "top", **a}
        b = {"ref": "Slot B", "layer": a["layer"], **b}
    return a, b


def visible_paths(kind, witness, a, b):
    first, last = a["layer"], b["layer"]
    if first != last:
        return {layer: path_coordinates(witness.get(f"{layer}_xy_path_mm"))
                or path_coordinates((witness.get(name) or {}).get("xy_path_mm"))
                for layer, name in ((first, "a"), (last, "b"))}
    path = path_coordinates(witness.get("path_xy_mm")) or path_coordinates(witness.get("xy_path_mm"))
    if path:
        return {first: path}
    if witness.get("location_only") or (kind == "creepage" and witness.get("continuous_surface") is False):
        return {first: []}
    return {first: [xy(a["xy_mm"]), xy(b["xy_mm"])]}


def compact_endpoint(point, name):
    if point.get("ref"):
        label = "-".join(str(part) for part in (point["ref"], point.get("pad")) if part)
    else:
        label = str(point.get("net") or name)
    label = " ".join(label.split())
    return label if len(label) <= 12 else label[:11] + "…"


def inline_label(a, b, origin):
    point = xy(a.get("xy_from_outline_origin_mm"))
    if point is None:
        point = tuple(value - datum for value, datum in zip(a["xy_mm"], origin))
    x, y = (round(value, 1) or 0.0 for value in point)
    layer = a["layer"] if a["layer"] == b["layer"] else f"{a['layer']}→{b['layer']}"
    return f"{compact_endpoint(a, 'A')} → {compact_endpoint(b, 'B')} ({x:.1f}, {y:.1f}) [{layer}]"


def distance_label(row, witness, paths):
    measured, operator = row.get("measured"), ""
    if row.get("lowerBound"):
        operator = "≥"
    elif row.get("upperBound"):
        operator = "≤"
    if type(measured) not in (int, float):
        for field, symbol in (("measurement_mm", ""), ("lower_bound_mm", "≥"), ("upper_bound_mm", "≤")):
            if type(row.get(field)) in (int, float):
                measured, operator = row[field], symbol
                break
    drawn = any(paths.values())
    labels = [f"{operator}{measured:.3f} mm"] if type(measured) in (int, float) else []
    upper = witness.get("upper_bound_mm")
    path_value = witness.get("total_mm", witness.get("mm"))
    if drawn and type(upper) in (int, float):
        if witness.get("supplemental") or not labels or abs(upper - measured) > 0.0005:
            labels.append(f"Path ≤{upper:.3f} mm")
    elif drawn and type(path_value) in (int, float) and (not labels or abs(path_value - measured) > 0.0005):
        labels.append(f"Path {path_value:.3f} mm")
    if not drawn:
        labels.append("Endpoint locations")
    return "  |  ".join(labels)


def viewport_for(points, panel):
    xs, ys = zip(*points)
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    xspan, yspan = xmax - xmin, ymax - ymin
    margin = max(0.9, max(xspan, yspan) * 0.18)
    aspect = (panel[2] - panel[0]) / (panel[3] - panel[1])
    span_x, span_y = xspan + 2 * margin, yspan + 2 * margin
    pad_x = margin + max(0.0, span_y * aspect - span_x) / 2
    pad_y = margin + max(0.0, span_x / aspect - span_y) / 2
    return box(xmin - pad_x, ymin - pad_y, xmax + pad_x, ymax + pad_y)


def pixel_transform(bounds, panel):
    left, bottom, right, top = bounds
    x0, y0, x1, y1 = panel
    scale = min((x1 - x0) / (right - left), (y1 - y0) / (top - bottom))
    x0 += ((x1 - x0) - (right - left) * scale) / 2
    y0 += ((y1 - y0) - (top - bottom) * scale) / 2

    def pixels(point):
        x, y = point
        return x0 + (x - left) * scale, y0 + (top - y) * scale

    return pixels, scale


def draw_polygons(draw, geometry, pixels, fill, edge, hole_fill):
    for part in polygon_parts(geometry):
        draw.polygon([pixels(point) for point in part.exterior.coords], fill=fill, outline=edge, width=2)
        for ring in part.interiors:
            draw.polygon([pixels(point) for point in ring.coords], fill=hole_fill, outline=edge)


def candidate_labels(placements, pad_layers, layer, anchors, viewport):
    nearby = {}
    for item in placements:
        ref = item["source_ref"] or item["component_designator"]
        point = xy(item["xy_mm"])
        face = (item["layer"] or "").lower().replace(" ", "").removesuffix("layer")
        if ref and point is not None and (face == layer or layer in pad_layers.get(ref, ())):
            if viewport.covers(Point(point)):
                distance = min(dist(point, anchor["xy_mm"]) for anchor in anchors)
                if ref not in nearby or distance < nearby[ref][0]:
                    nearby[ref] = (distance, point)
    involved = {anchor["ref"]: tuple(anchor["xy_mm"]) for anchor in anchors
                if anchor.get("ref") and anchor.get("stream") in {"Pads6", "Tracks6", "Arcs6", "Fills6", "Regions6"}}
    labels = [(ref, nearby.get(ref, (0, point))[1]) for ref, point in involved.items()]
    labels.extend((ref, point) for ref, (_, point) in sorted(nearby.items(), key=lambda entry: entry[1][0])
                  if ref not in involved)
    return labels


def rendered_openings(board, native):
    replaced = set(board.get("overridden_native_cutout_ids", []))
    openings = [item.polygon for item in native if item.id not in replaced]
    for item in board.get("mechanical_routes", []):
        points = item["centerline_mm"]
        if points:
            axis = LineString(points) if len(points) > 1 else Point(points[0])
            openings.append(axis.buffer(item["width_mm"] / 2, quad_segs=64))
    return openings


def draw_component_labels(draw, labels, pixels, panel, points, end_pixels, maximum, *, marker_radius=7):
    occupied = []
    protected = (LineString(points) if points else MultiPoint(end_pixels)).buffer(7)
    offsets = [(18, -22), (-18, -22), (18, 22), (-18, 22), (35, 0), (-35, 0)]
    if marker_radius > 7:
        protected = protected.union(MultiPoint(end_pixels).buffer(marker_radius))
        offsets.extend([(0, -43), (0, 43), (60, 0), (-60, 0), (52, 40), (-52, -40)])
    label_font = font(25)
    for label, point in labels:
        x, y = pixels(point)
        for dx, dy in offsets:
            center = x + dx, y + dy
            left, top, right, bottom = draw.textbbox(center, label, font=label_font, anchor="mm")
            bounds = (left - 5, top - 3, right + 5, bottom + 3)
            if (bounds[0] < panel[0] or bounds[1] < panel[1]
                    or bounds[2] > panel[2] or bounds[3] > panel[3]):
                continue
            region = box(*bounds)
            if protected.intersects(region) or any(region.intersects(other) for other in occupied):
                continue
            draw.rounded_rectangle(bounds, 3, fill="#ffffff", outline="#9caeb8", width=1)
            draw.text(center, label, font=label_font, anchor="mm", fill=TEXT_COLOR)
            occupied.append(region)
            break
        if len(occupied) >= maximum:
            return


def draw_minimap(draw, outline, viewport):
    card = (785, 167, 936, 302)
    draw.rounded_rectangle(card, radius=8, fill="#f3f5f6", outline="#a6afb5", width=2)
    draw.text((860, 182), "Board", font=font(22), anchor="mt", fill=TEXT_COLOR)
    pixels, _ = pixel_transform(outline.bounds, (795, 213, 926, 290))
    draw_polygons(draw, outline, pixels, "#d6dfe4", "#5c7280", "#f3f5f6")
    lx, ly, hx, hy = outline.envelope.intersection(viewport).bounds
    left, top = pixels((lx, hy))
    right, bottom = pixels((hx, ly))
    draw.rectangle((left - 1, top - 1, max(left + 2, right + 1), max(top + 2, bottom + 1)),
                   outline=PATH_COLOR, width=3)


def draw_panel(draw, panel, layer, viewport, outline, openings, copper, highlighted, path, anchors, labels, maximum):
    pixels, scale = pixel_transform(viewport.bounds, panel)
    draw.rectangle(panel, fill="white", outline="#d5dce0", width=2)
    draw.text((panel[0] + 5, panel[1] - 32), layer.upper(), font=font(25), fill=TEXT_COLOR)
    if outline is not None:
        draw_polygons(draw, outline.intersection(viewport), pixels, BOARD_COLOR, "#a6afb5", "white")
    for primitive in copper:
        draw_polygons(draw, primitive.polygon.intersection(viewport), pixels, "#dbe1e4", "#b7c4cb", BOARD_COLOR)
    for primitive, color, edge in highlighted:
        draw_polygons(draw, primitive.polygon.intersection(viewport), pixels, color, edge, BOARD_COLOR)
    # Openings mask copper, including the two highlighted primitives.
    for opening in openings:
        draw_polygons(draw, opening.intersection(viewport), pixels, "white", "#627582", "white")
    points = [pixels(point) for point in path]
    if points:
        draw.line(points, fill=PATH_COLOR, width=5, joint="curve")
    end_pixels = [pixels(anchor["xy_mm"]) for anchor in anchors]
    for x, y in end_pixels + ([points[0], points[-1]] if points else []):
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=PATH_COLOR, outline="white", width=1)
    draw_component_labels(draw, labels, pixels, panel, points, end_pixels, maximum)
    bar = next((length for length in (10, 5, 2, 1, 0.5) if length * scale <= 105), 0.25)
    x, y = panel[0] + 2, panel[3] + 20
    draw.line((x, y, x + bar * scale, y), fill="#344651", width=3)
    draw.text((x + bar * scale + 9, y), f"{bar:g} mm", font=font(21), anchor="lm", fill="#344651")


def draw_window(output, label, distances, viewport, outline, panels):
    image = Image.new("RGB", FIGURE_SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.text((24, 12), label, font=font(33), fill=TEXT_COLOR)
    draw.text((24, 55), distances, font=font(27), fill=PATH_COLOR)
    for panel in panels:
        draw_panel(draw, viewport=viewport, outline=outline, **panel)
    for code, color, edge, y in (("A", A_COLOR, A_EDGE, 334), ("B", B_COLOR, B_EDGE, 372)):
        draw.rounded_rectangle((807, y, 844, y + 24), radius=4, fill=color, outline=edge, width=2)
        draw.text((855, y + 12), code, font=font(22), anchor="lm", fill=TEXT_COLOR)
    if outline is not None and outline.envelope.intersects(viewport):
        draw_minimap(draw, outline, viewport)
    with output.open("xb") as target:
        image.save(target, format="PNG")


def provenance(pcb, row, witness, a, b):
    def trace(point):
        stream = point.get("stream")
        record = f"{stream} #{point['index']}" if stream and point.get("index") is not None else stream
        if record and point.get("offset") is not None:
            record += f" @{point['offset']}"
        ref = "-".join(str(part) for part in (point.get("ref"), point.get("pad")) if part)
        x, y = point["xy_mm"]
        location = f"({x:.9g}, {y:.9g}) mm"
        return " ".join(str(value) for value in (point["layer"], ref, point.get("net"), record, location) if value)

    details = [pcb.name, f"{trace(a)} → {trace(b)}"]
    if witness.get("boundary_id"):
        portal = xy(witness.get("portal_xy_mm"))
        position = f" ({portal[0]:.9g}, {portal[1]:.9g}) mm" if portal else ""
        details.append(f"跨面桥接 {witness['boundary_id']}{position}")
    if row.get("slotEvidence"):
        details.append(f"开槽依据 {row['slotEvidence']}")
    return " / ".join(details)


def build_figures(pcb: Path, geometry, rows, witnesses, directory: Path):
    if geometry.get("pcb", {}).get("sha256") != source(pcb)["sha256"]:
        raise ValueError("局部证据图需要与量测结果 SHA-256 相同的 PcbDoc。")
    board = geometry["geometry"]
    outer_only = board.get("coverage") == "outer_clearance_only"
    copper, outline, native, _, _, _ = read_native(pcb, outer_clearance_only=outer_only)
    placements, visual_outline = read_placements(pcb, need_outline=outline is None)
    if outline is None:
        outline = visual_outline
    origin = outline.bounds[:2] if outline is not None else (0, 0)
    openings = rendered_openings(board, native)
    by_layer, pad_layers = defaultdict(list), defaultdict(set)
    for item in copper:
        by_layer[item.layer].append(item)
        if item.stream == "Pads6" and item.ref:
            pad_layers[item.ref].add(item.layer)
    index = {layer: STRtree([item.polygon for item in by_layer[layer]]) for layer in FACES}
    objects = {(item.layer, item.stream, item.index): item for item in copper}
    directory.mkdir(parents=True, exist_ok=True)
    figures = []
    for row in rows:
        if row.get("status") != "NG" and row.get("amber") is not True:
            continue
        kind, witness = witnesses.get(row["id"], (None, {}))
        a, b = endpoints(kind, witness)
        if any(point.get("layer") not in FACES or xy(point.get("xy_mm")) is None for point in (a, b)):
            continue
        paths = visible_paths(kind, witness, a, b)
        is_cross_face = len(paths) == 2
        frames = ((24, 120, 381, 448), (402, 120, 759, 448)) if is_cross_face else ((24, 120, 759, 448),)
        points = [a["xy_mm"], b["xy_mm"], *(point for path in paths.values() for point in path)]
        anchors_by_layer = {layer: [point for point in (a, b) if point["layer"] == layer] for layer in paths}
        xs, ys = zip(*points)
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        radius = min(12, max(1.5, span * 2.25))
        context_window = box(min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius)
        labels_by_layer = {layer: candidate_labels(placements, pad_layers, layer, anchors, context_window)
                           for layer, anchors in anchors_by_layer.items()}
        context_count = 3 if is_cross_face else 6
        context_points = [point for labels in labels_by_layer.values() for _, point in labels[:context_count]]
        viewport = viewport_for([*points, *context_points], frames[0])
        holes = [hole for hole in openings if hole.intersects(viewport)]
        panels = []
        for (layer, path), frame in zip(paths.items(), frames):
            local = [by_layer[layer][int(i)] for i in index[layer].query(viewport, predicate="intersects")]
            highlights = []
            for point, color, edge in ((a, A_COLOR, A_EDGE), (b, B_COLOR, B_EDGE)):
                item = objects.get((layer, point.get("stream"), point.get("index")))
                if point["layer"] == layer and item is not None:
                    highlights.append((item, color, edge))
            labels = [(ref, point) for ref, point in labels_by_layer[layer] if viewport.covers(Point(point))]
            panels.append(dict(panel=frame, layer=layer, openings=holes, copper=local, highlighted=highlights,
                               path=path, anchors=anchors_by_layer[layer], labels=labels,
                               maximum=5 if is_cross_face else 9))
        output = directory / f"pcb-finding-{len(figures) + 1:03}.png"
        label = inline_label(a, b, origin)
        draw_window(output, label, distance_label(row, witness, paths), viewport, outline, panels)
        figures.append({"rowId": row["id"], "title": row["id"] + " PCB 局部证据", "path": str(output.resolve()),
                        "source": provenance(pcb, row, witness, a, b), "inlineLabel": label})
    return figures
