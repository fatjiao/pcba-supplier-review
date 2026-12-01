"""Draw local PCB evidence from the same nominal geometry used for a finding."""

from pathlib import Path

from PIL import Image, ImageDraw
from shapely.geometry import LineString, box
from shapely.strtree import STRtree

from pcb_geometry import polygon_parts, read_native, source


def draw_window(path, viewport, outline, openings, copper, first, second, title, output):
    width, height, padding = 960, 500, 32
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    xmin, ymin, xmax, ymax = viewport.bounds
    scale = min((width - 2 * padding) / (xmax - xmin), (height - 3 * padding) / (ymax - ymin))

    def pixels(point):
        x, y = point
        return padding + (x - xmin) * scale, height - padding - (y - ymin) * scale

    def polygon(geometry, color, edge):
        for part in polygon_parts(geometry.intersection(viewport)):
            draw.polygon([pixels(point) for point in part.exterior.coords], fill=color, outline=edge)
            for ring in part.interiors:
                draw.polygon([pixels(point) for point in ring.coords], fill="#f5f6f7", outline=edge)

    polygon(outline, "#f5f6f7", "#a6afb5")
    for primitive in copper:
        polygon(primitive.polygon, "#dbe1e4", "#b2bfc6")
    for primitive, color, edge in ((first, "#59adb6", "#147982"), (second, "#e2ac65", "#a56018")):
        polygon(primitive.polygon, color, edge)
    for opening in openings:
        polygon(opening, "white", "#627582")
    points = [pixels(point) for point in path]
    draw.line(points, fill="#be2537", width=3)
    for x, y in (points[0], points[-1]):
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill="#be2537")
    bar = 1 if scale >= 25 else 5
    draw.line((padding, height - 16, padding + bar * scale, height - 16), fill="#344651", width=2)
    draw.text((padding + bar * scale + 8, height - 23), f"{bar} mm", fill="#344651")
    draw.text((padding, 11), title.encode("ascii", errors="replace").decode(), fill="#182e3c")
    draw.text((width - 295, 11), "A: teal   B: amber   Witness: red", fill="#344651")
    with output.open("xb") as target:
        image.save(target, format="PNG")


def build_figures(pcb: Path, geometry, rows, witnesses, directory: Path):
    if geometry.get("pcb", {}).get("sha256") != source(pcb)["sha256"]:
        raise ValueError("局部证据图需要与量测结果 SHA-256 相同的 PcbDoc。")
    if geometry.get("geometry", {}).get("coverage") == "outer_clearance_only":
        raise ValueError("局部证据图需要当前双层外形与开孔模型。")
    copper, outline, native, _, _, _ = read_native(pcb)
    board = geometry["geometry"]
    replaced = set(board.get("overridden_native_cutout_ids", []))
    openings = [item.polygon for item in native if item.id not in replaced]
    openings.extend(LineString(item["centerline_mm"]).buffer(item["width_mm"] / 2, quad_segs=64)
                    for item in board.get("mechanical_routes", []))
    by_layer = {layer: [item for item in copper if item.layer == layer] for layer in ("top", "bottom")}
    index = {layer: STRtree([item.polygon for item in items]) for layer, items in by_layer.items()}
    objects = {(item.layer, item.stream, item.index): item for item in copper}
    directory.mkdir(parents=True, exist_ok=True)
    figures = []
    for row in rows:
        if row["status"] != "NG" and not row.get("amber"):
            continue
        kind, witness = witnesses.get(row["id"], (None, {}))
        a, b = witness.get("a", {}), witness.get("b", {})
        layer = a.get("layer")
        if not layer or layer != b.get("layer") or not a.get("xy_mm") or not b.get("xy_mm"):
            continue
        if kind == "creepage" and not witness.get("continuous_surface"):
            continue
        first, second = (objects.get((layer, point.get("stream"), point.get("index"))) for point in (a, b))
        if first is None or second is None:
            continue
        path = witness.get("path_xy_mm") or [a["xy_mm"], b["xy_mm"]]
        line = LineString(path)
        margin = max(1.0, line.length * 0.25)
        xmin, ymin, xmax, ymax = line.bounds
        span_x, span_y = xmax - xmin + 2 * margin, ymax - ymin + 2 * margin
        aspect = (960 - 64) / (500 - 96)
        pad_x = margin + max(0.0, span_y * aspect - span_x) / 2
        pad_y = margin + max(0.0, span_x / aspect - span_y) / 2
        window = box(xmin - pad_x, ymin - pad_y, xmax + pad_x, ymax + pad_y)
        local = [by_layer[layer][int(i)] for i in index[layer].query(window, predicate="intersects")]
        output = directory / f"pcb-finding-{len(figures) + 1:03}.png"
        caption = f"{row['id']} | {layer} | {kind} witness {line.length:.4f} mm"
        draw_window(path, window, outline, [hole for hole in openings if hole.intersects(window)],
                    local, first, second, caption, output)
        origins = f"{pcb.name} / {layer} / {a['stream']} #{a['index']} → {b['stream']} #{b['index']}"
        if row.get("slotEvidence"):
            origins += f" / 开槽依据 {row['slotEvidence']}"
        figures.append({"rowId": row["id"], "title": row["id"] + " PCB 局部证据",
                        "path": str(output.resolve()), "source": origins})
    return figures
