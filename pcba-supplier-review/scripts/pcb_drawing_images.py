"""Render PCB review evidence from the exact CAD objects used for the checks.

Both faces use native (unmirrored) XY. Texts6 anchors are annotations, not
reconstructed silk glyphs. No OLE reread or second coordinate convention.
"""

from collections import defaultdict
from math import ceil, dist, floor, isclose, log10
from pathlib import Path

from PIL import Image, ImageDraw
from shapely import get_parts, prepare
from shapely.geometry import LineString, Point, box
from shapely.strtree import STRtree

import pcb_evidence_image as ev
from pcb_geometry import polygon_parts


OVERVIEW_SIZE = 4096
PANEL = (24, 120, 759, 448)
DUAL_PANEL = ((24, 120, 381, 448), (402, 120, 759, 448))
HIGHLIGHTS = ((ev.A_COLOR, ev.A_EDGE), (ev.B_COLOR, ev.B_EDGE))
SUBSTRATE = "#e9eff0"
POUR, TRACK, PAD, VIA = "#a8d8d1", "#398b87", "#ffc774", "#ca7129"
BODY, SILK, PIN1, INK = "#40678c", "#80317b", "#f48b85", ev.TEXT_COLOR
STYLES = {
    "Regions6": (POUR, "#79afa9"), "Fills6": (POUR, "#79afa9"),
    "Tracks6": (TRACK, TRACK), "Arcs6": (TRACK, TRACK),
    "Pads6": (PAD, "#904811"), "Vias6": (VIA, "#904811"),
}


def face(value):
    layer = str(value or "top").lower().replace(" ", "").removesuffix("layer")
    return {"1": "top", "32": "bottom", "33": "top", "34": "bottom"}.get(layer, layer)


def clean(value):
    return " ".join(str(value or "").split())


def one_line(draw, point, text, size, width, color=INK):
    text = clean(text)[:120]
    while size > 18 and draw.textlength(text, font=ev.font(size)) > width:
        size -= 1
    if draw.textlength(text, font=ev.font(size)) > width:
        while draw.textlength(text + "…", font=ev.font(size)) > width:
            text = text[:-1]
        text += "…"
    draw.text(point, text, fill=color, font=ev.font(size), anchor="lm")


def scale_length(mm):
    unit = 10 ** floor(log10(mm))
    return max(factor * unit for factor in (1, 2, 5) if factor * unit <= mm)


def lines(draw, geometry, pixels, color, width):
    for part in get_parts(geometry):
        if part.geom_type in {"LineString", "LinearRing"} and not part.is_empty:
            draw.line([pixels(p) for p in part.coords], fill=color, width=width, joint="curve")


def overview_labels(image, layer, pixels, panel, placements, texts):
    """Prioritize overlay anchors and avoid collisions with generated labels."""
    draw = ImageDraw.Draw(image)
    used, shown = Image.new("1", image.size), set()
    labels = []
    blocked = ImageDraw.Draw(used)

    def place(value, point, overlay):
        label = clean(value)
        if not label or not ev.xy(point) or (not overlay and label in shown):
            return
        x, y = pixels(point)
        if not (panel[0] <= x <= panel[2] and panel[1] <= y <= panel[3]):
            return
        color = SILK if overlay else INK
        if overlay:
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=color, outline="white")
        name = label if len(label) <= 24 else label[:23] + "…"
        size = 26 if overlay else 24
        for dy in (-24, 24, -54, 54):
            at = (x, y + dy)
            l, t, r, b = draw.textbbox(at, name, font=ev.font(size), anchor="mm")
            rect = (floor(l) - 4, floor(t) - 4, ceil(r) + 4, ceil(b) + 4)
            if (rect[0] < panel[0] or rect[1] < panel[1] or rect[2] > panel[2] or rect[3] > panel[3]
                    or used.crop(rect).getbbox()):
                continue
            if abs(dy) > 24:
                draw.line((x, y, *at), fill=color, width=2)
            labels.append((at, name, size, color))
            blocked.rectangle(rect, fill=1)
            shown.add(label)
            break

    for item in sorted(texts, key=lambda t: (not t.get("is_designator"), bool(t.get("is_comment")))):
        code = item.get("layer_code")
        if code == (33 if layer == "top" else 34):
            place(item.get("text"), item.get("xy_mm"), True)
    for item in placements:
        if item["layer"] == layer:
            place(item["source_ref"], item["xy_mm"], False)
    # A later leader or anchor must never run through an earlier label.
    for at, name, size, color in labels:
        draw.text(at, name, font=ev.font(size), anchor="mm", fill=color, stroke_width=3, stroke_fill="white")


def overview_image(layer, outline, objects, openings, placements, texts, cuts):
    left, low, right, high = outline.bounds
    dx, dy = right - left, high - low
    scale = min((OVERVIEW_SIZE - 320) / dx, (OVERVIEW_SIZE - 430) / dy)
    width, height = max(2400, round(dx * scale) + 320), max(1800, round(dy * scale) + 430)
    panel = (160, 205, width - 160, height - 225)
    pixels, scale = ev.pixel_transform(outline.bounds, panel)
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, 118), fill=INK)
    draw.text((70, 56), f"PCB    /    {layer.upper()}     ·     CAD", font=ev.font(50), fill="white", anchor="lm")
    draw.text((width - 70, 56), f"{dx:.3f} × {dy:.3f} mm     |     +X right     +Y up     |     unmirrored",
              fill="white", font=ev.font(35), anchor="rm")
    step = scale_length(310 / scale)
    for i in range(ceil(left / step), floor(right / step) + 1):
        x, y = pixels((i * step, high))
        draw.line((x, y - 15, x, y), fill=INK, width=2)
        draw.text((x, y - 22), f"{i * step:g}", font=ev.font(24), fill=INK, anchor="mb")
    for i in range(ceil(low / step), floor(high / step) + 1):
        x, y = pixels((left, i * step))
        draw.line((x - 15, y, x, y), fill=INK, width=2)
        draw.text((x - 22, y), f"{i * step:g}", font=ev.font(24), fill=INK, anchor="rm")
    ev.draw_polygons(draw, outline, pixels, SUBSTRATE, INK, "white")
    by_type = defaultdict(list)
    for item in objects:
        by_type[item.stream].append(item)
    for stream, (fill, edge) in STYLES.items():
        for item in by_type[stream]:
            polygon = item.polygon
            if polygon.intersects(outline):
                shape = polygon if outline.covers(polygon) else polygon.intersection(outline)
                color = PIN1 if stream == "Pads6" and item.pad == "1" else fill
                ev.draw_polygons(draw, shape, pixels, color, edge, SUBSTRATE)
    for body in by_type["ComponentBodies6"]:
        lines(draw, body.polygon.boundary.intersection(outline), pixels, BODY, 3)
    for opening in openings:
        if opening.intersects(outline):
            ev.draw_polygons(draw, opening.intersection(outline), pixels, "white", INK, "white")
    for _, axis, _ in cuts:
        lines(draw, axis.intersection(outline), pixels, ev.PATH_COLOR, 5)
    for part in polygon_parts(outline):
        lines(draw, part.boundary, pixels, INK, 5)
    overview_labels(image, layer, pixels, panel, placements, texts)
    y = height - 136
    legend = [(POUR, "Pour"), (TRACK, "Track"), (PAD, "Pad"), (PIN1, "Pad 1"), (VIA, "Via"), (BODY, "Body"),
              (SILK, "Text anchor"), (ev.PATH_COLOR, "V-cut"), (INK, "Ref / edge")]
    bar = scale_length(420 / scale)
    start, end = width - 90 - bar * scale, width - 90
    x = 72
    size = 30
    while size > 18 and sum(draw.textlength(name, font=ev.font(size)) + 84 for _, name in legend) > start - x:
        size -= 1
    for color, name in legend:
        draw.rounded_rectangle((x, y - 15, x + 34, y + 15), 4, fill=color)
        draw.text((x + 46, y), name, anchor="lm", font=ev.font(size), fill=INK)
        x += round(draw.textlength(name, font=ev.font(size))) + 84
    draw.line((start, y, end, y), fill=INK, width=6)
    for x in (start, end):
        draw.line((x, y - 14, x, y + 14), fill=INK, width=5)
    draw.text(((start + end) / 2, y + 28), f"{bar:g} mm", font=ev.font(32), anchor="mt", fill=INK)
    one_line(draw, (72, height - 57), "Native coordinates in mm. Labels indicate anchors only. "
             "Check silk artwork and polarity in source files.", 27, start - 96, "#465e6b")
    return image


def minimap(draw, outline, viewport):
    # An outside-outline finding can be entirely beyond the board envelope.
    draw.rounded_rectangle((785, 167, 936, 302), radius=8, fill="#f3f5f6", outline="#a6afb5", width=2)
    draw.text((860, 182), "Board", font=ev.font(22), anchor="mt", fill=INK)
    pixels, _ = ev.pixel_transform(outline.envelope.union(viewport).bounds, (795, 213, 926, 290))
    ev.draw_polygons(draw, outline, pixels, "#d6dfe4", "#5c7280", "white")
    x0, y0, x1, y1 = viewport.bounds
    l, t = pixels((x0, y1))
    r, b = pixels((x1, y0))
    dx, dy = max(0, 14 - r + l) / 2, max(0, 14 - b + t) / 2
    draw.rectangle((l - dx - 1, t - dy - 1, r + dx + 1, b + dy + 1), outline="white", width=2)
    draw.rectangle((l - dx, t - dy, r + dx, b + dy), outline=ev.PATH_COLOR, width=3)


def target_labels(anchors):
    names = []
    for anchor, code in zip(anchors, "AB"):
        stream = anchor.get("stream", "")
        label = {"BoardRegions": "板边", "plan.v_cuts": "V-Cut"}.get(stream)
        if stream == "Texts6":
            value = clean(anchor.get("ref"))
            prefix = f"“{value}”" if 0 < len(value) <= 3 else "文字"
            label = f"{prefix} #{anchor['index']}"
        if not label and stream != "Vias6" and (anchor.get("ref") or anchor.get("net")):
            label = ev.compact_endpoint(anchor, code)
        if not label and stream and anchor.get("index") is not None:
            label = f"{stream} #{anchor['index']}"
        names.append(label or stream or code)
    if len(names) == 2 and names[0] == names[1]:
        if anchors[0]["layer"] != anchors[1]["layer"]:
            legend = [a["layer"].upper() for a in anchors]
        else:
            legend = [f"{a['stream']} #{a['index']}" if a.get("stream") and "index" in a else name
                      for a, name in zip(anchors, names)]
        return names[0], legend
    return " → ".join(names), names


def gap_markers(draw, endpoints, connect):
    """Opposed arrows leave a narrow measured gap visible, even for coincident XY."""
    a, b = endpoints
    span = dist(a, b)
    dx, dy = ((b[0] - a[0]) / span, (b[1] - a[1]) / span) if span else (1, 0)
    if connect:
        draw.line(endpoints, fill=ev.PATH_COLOR, width=2)
    for (x, y), sign, (_, edge) in zip(endpoints, (-1, 1), HIGHLIGHTS):
        tip = (x + sign * dx, y + sign * dy)
        cx, cy = x + sign * 15 * dx, y + sign * 15 * dy
        draw.polygon([tip, (cx + 7 * dy, cy - 7 * dx), (cx - 7 * dy, cy + 7 * dx)], fill=edge, outline="white")


def detail_image(row, witness, anchors, outline, objects, indices, openings, placements, cuts):
    points = [a["xy_mm"] for a in anchors]
    route = ev.path_coordinates(witness.get("path_xy_mm"))
    axis = ev.path_coordinates(witness.get("terminal_axis_mm"))
    vias = witness.get("via_group", [])
    adjacent = witness.get("via_neighbours", [])
    via_ids = {v["index"] for v in vias}
    body_refs = {a["ref"] for a in anchors if a.get("stream") == "ComponentBodies6" and a.get("ref")}
    layers = list(dict.fromkeys(a["layer"] for a in anchors))
    frames = DUAL_PANEL if len(layers) == 2 else (PANEL,)
    # Keep nearby designators visible even for a sub-millimetre gap or a single via.
    xs, ys = zip(*points)
    context = box(min(xs) - 2.5, min(ys) - 2.5, max(xs) + 2.5, max(ys) + 2.5)
    selected = {layer: [a for a in anchors if a["layer"] == layer] for layer in layers}
    refs, ref_index = placements
    local_refs = [refs[i] for i in sorted(ref_index.query(context))]
    nearby = {layer: ev.candidate_labels(local_refs, {}, layer, selected[layer], context) for layer in layers}
    neighbours = [p for labels in nearby.values() for _, p in labels[:4]]
    focus = [*points, *neighbours, *route, *axis, *(v["xy_mm"] for v in vias + adjacent)]
    if body_refs or "from_mm" in witness or witness.get("projection_edges_mm"):
        # Partial bodies need enough context on both sides of the gap. Bound
        # the zoom so a large transformer cannot shrink a tiny gap to a dot.
        focus.extend(context.bounds[i:i+2] for i in (0, 2))
    viewport = ev.viewport_for(focus, frames[0])
    holes = openings.geometries.take(openings.query(viewport, predicate="intersects"))
    image = Image.new("RGB", ev.FIGURE_SIZE, "white")
    draw = ImageDraw.Draw(image)
    target, names = target_labels(anchors)
    if witness.get("projection_edges_mm"):
        names[1] += " 投影边"
        target += " · A 在投影内"
    if witness.get("candidate_only"):
        target += "（候选）"
    if vias:
        target += f" · {anchors[0].get('net') or ''} · {len(vias)} 孔"
    if adjacent:
        target += f" · 蓝圈邻孔 {len(adjacent)} 颗待核"
    one_line(draw, (24, 30), f"{row['id']}   {row['item']}   ·   {target}", 33, 910)
    x, y = points[0]
    measured = witness.get("measurement_mm")
    metric = f"{measured:.3f} mm" if measured is not None else ""
    if measured is not None and round(measured, 4) != round(measured, 3):
        metric = f"{measured:.4f} mm"
    if "from_mm" in witness:
        metric = f"{witness['from_mm']:.4f} → {metric}"
    annotation = witness.get("label")
    if witness.get("projection_edges_mm"):
        annotation = f"投影交叠 {annotation}"
    if axis:
        annotation = f"端子轴 {annotation}"
    caption = "  |  ".join(filter(None, (metric, f"X {x:.3f}   Y {y:.3f} mm", annotation)))
    one_line(draw, (24, 72), caption, 27, 910, ev.PATH_COLOR)
    for layer, frame in zip(layers, frames):
        local = [objects[layer][int(i)] for i in sorted(indices[layer].query(viewport, predicate="intersects"))]
        by_key = {(item.stream, item.index): item for item in local}
        highlights = []
        for a, (fill, edge) in zip(anchors, HIGHLIGHTS):
            item = by_key.get((a.get("stream"), a.get("index")))
            if a["layer"] == layer and item is not None:
                highlights.append((item, fill, edge))
                if via_ids:
                    highlights.extend((other, fill, edge) for other in local
                                      if other.stream == "Vias6" and other.index in via_ids and other != item)
        if "from_mm" in witness:
            highlights.reverse()  # Keep the narrower track visible at the junction.
        labels = [(name, p) for name, p in nearby[layer] if viewport.covers(Point(p))]
        if body_refs:
            inside = [(item.ref, item.polygon.intersection(viewport).representative_point().coords[0])
                      for item, _, _ in highlights if item.stream == "ComponentBodies6"]
            labels = inside + [(name, p) for name, p in labels if name not in body_refs]
        path = route if len(layers) == 1 else []
        if (not path and len(selected[layer]) == 2 and measured is not None and measured > 0
                and isclose(measured, dist(*points), abs_tol=0.0005)):
            path = points
        pixels, _ = ev.pixel_transform(viewport.bounds, frame)
        ends = [pixels(a["xy_mm"]) for a in selected[layer]]
        tight = len(ends) == 2 and not route and dist(*ends) < 32
        maximum = 5 if len(layers) == 2 else 9
        ev.draw_panel(draw, frame, layer, viewport, outline if outline.intersects(viewport) else None,
                      holes, [item for item in local if item.stream != "ComponentBodies6"], highlights,
                      [] if tight else path, [] if tight else selected[layer], [], maximum)
        if body_refs and len(highlights) == 2 and measured == 0:
            overlap = highlights[0][0].polygon.intersection(highlights[1][0].polygon)
            for part in polygon_parts(overlap.intersection(viewport)):
                lines(draw, part.boundary, pixels, ev.PATH_COLOR, 3)
        if axis:
            start, end = map(pixels, axis)
            draw.line((start, end), fill="white", width=7)
            draw.line((start, end), fill=INK, width=3)
            for cx, cy in (start, end):
                draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=INK, outline="white")
        protected = [pixels(p) for p in (axis or path)]
        neighbours_px = [pixels(v["xy_mm"]) for v in adjacent]
        for cx, cy in neighbours_px:
            draw.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), outline="#2056ab", width=3)
        ev.draw_component_labels(draw, labels, pixels, frame, protected, ends + neighbours_px, maximum, marker_radius=18)
        edge_color = ev.B_EDGE if any(a.get("stream") == "BoardRegions" for a in anchors) else INK
        lines(draw, outline.boundary.intersection(viewport), pixels, edge_color, 4)
        for segment in witness.get("projection_edges_mm", []):
            lines(draw, LineString(segment).intersection(viewport), pixels, ev.B_EDGE, 4)
        for _, cut_axis, _ in cuts:
            lines(draw, cut_axis.intersection(viewport), pixels, ev.B_EDGE, 4)
        if tight:
            gap_markers(draw, ends, bool(path))
            continue
        for n, a in enumerate(anchors):
            if a["layer"] == layer:
                px, py = pixels(a["xy_mm"])
                radius = 10 + n * 5
                draw.ellipse((px - radius, py - radius, px + radius, py + radius), outline=HIGHLIGHTS[n][1], width=4)
    minimap(draw, outline, viewport)
    for n, name in enumerate(names):
        cy = 340 + n * 50
        fill, edge = HIGHLIGHTS[n]
        draw.rounded_rectangle((782, cy - 15, 813, cy + 15), 4, fill=fill, outline=edge, width=2)
        draw.text((797, cy), "AB"[n], font=ev.font(22), fill=INK, anchor="mm")
        if name.startswith("Tracks6 #"):
            name = name.replace("Tracks6 #", "线 #")
        one_line(draw, (822, cy), name, 22, 128)
    return image, f"{target} ({x:.2f}, {y:.2f}) [{'→'.join(layers)}]"


def build_figures(directory, rows, witnesses, *, outline, copper, openings, placements,
                  overview=False, texts=(), cuts=(), include_ids=()):
    """Return workbook figures. A witness contains a, optional b, label and measurement_mm."""
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    prepare(outline)
    objects = defaultdict(list)
    for item in copper:
        if not item.polygon.is_empty:
            objects[face(item.layer)].append(item)
    indices = {layer: STRtree([item.polygon for item in items]) for layer, items in objects.items()}
    holes = [getattr(hole, "polygon", hole) for hole in openings]
    hole_index = STRtree(holes)
    refs = [dict(source_ref=item.get("ref") or item.get("source_ref") or item.get("component_designator"),
                 component_designator=item.get("component_designator"),
                 xy_mm=item.get("xy_mm"), layer=face(item.get("layer"))) for item in placements]
    ref_index = STRtree([Point(item["xy_mm"]) if ev.xy(item["xy_mm"]) else None for item in refs])
    figures = []
    for number, row in enumerate(rows, 1):
        witness = witnesses.get(row["id"]) or {}
        if not witness.get("a") or (row["decision"] not in {"NG", "关注", "待确认"} and row["id"] not in include_ids):
            continue
        anchors = []
        for key in ("a", "b"):
            point = witness.get(key)
            if point:
                if not ev.xy(point.get("xy_mm")):
                    raise ValueError(f"{row['id']} 局部图需要有限的原生 XY 坐标。")
                layer = face(point.get("layer") or witness["a"].get("layer"))
                if layer not in indices:
                    indices[layer] = STRtree([])
                anchors.append(dict(point, layer=layer))
        path = directory / f"pcb-review-{number:03d}.png"
        image, label = detail_image(row, witness, anchors, outline, objects, indices, hole_index, (refs, ref_index), cuts)
        with path.open("xb") as stream:
            image.save(stream, format="PNG")
        traces = [f"{a.get('stream') or a['layer']} #{a['index']}" if a.get("index") is not None
                  else a.get("stream") or a["layer"] for a in anchors]
        figures.append(dict(rowId=row["id"], path=str(path), inlineLabel=label,
                            title=f"{row['id']} · {row['item']}", source=" → ".join(traces)))
    if overview:
        for layer, title in (("top", "顶面"), ("bottom", "底面")):
            path = directory / f"overview_{layer}.png"
            with path.open("xb") as stream:
                overview_image(layer, outline, objects[layer], holes, refs, texts, cuts).save(stream, format="PNG")
            figures.append(dict(title=f"PCB 整板 · {title}", path=str(path), appendix=True,
                                source="原生 CAD 坐标，底面未镜像。丝印为文字锚点示意，极性和字形须对照原图。"))
    return figures
