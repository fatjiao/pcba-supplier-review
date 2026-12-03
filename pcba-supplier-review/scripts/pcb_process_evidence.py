"""Screen PCB trace ampacity, planar loops, MLCC edge distance and inner copper."""

import argparse
import json
import math
from pathlib import Path

import olefile
from shapely.geometry import Polygon

from altium_io import records, units
from pcb_process_geometry import (INNER_SIGNALS, read_inner_layer_clearance,
                                  read_mlcc_edge_clearance)

LAYERS = {1: "top", 32: "bottom"}


def read_tracks(path, *, include_internal=False):
    layers = {**LAYERS, **INNER_SIGNALS} if include_internal else LAYERS
    tracks = {}
    with olefile.OleFileIO(str(path)) as ole:
        for number, offset, (data,) in records(ole, "Tracks6", 4):
            if data[0] not in layers or data[2] == 2:
                continue
            x1, y1, x2, y2, width = units(data, 13, 5)
            if width > 0:
                tracks[number] = {"record": number, "offset": offset, "layer": layers[data[0]],
                                  "start": (x1, y1), "end": (x2, y2), "width_mm": width}
    return tracks


def selected_tracks(item, tracks):
    numbers = item["track_records"]
    if not isinstance(numbers, list) or not numbers or any(type(index) is not int or index not in tracks for index in numbers):
        raise ValueError("track_records 需要可读的 Tracks6 零基记录号。")
    if len(numbers) != len(set(numbers)):
        raise ValueError("同一量测中的轨迹记录不得重复。")
    selected = [tracks[number] for number in numbers]
    if len({track["layer"] for track in selected}) != 1:
        raise ValueError("该计算只接受同层轨迹。")
    return selected


def measure(item, tracks):
    source = item.get("evidence")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("每项需有明确选线依据及同版制造资料位置。")
    selected = selected_tracks(item, tracks)
    if selected[0]["layer"] not in LAYERS.values():
        raise ValueError("该计算只接受同一外层。")
    row = {**item, "layer": selected[0]["layer"], "locations": selected}
    if item["kind"] == "trace-section":
        thickness = item["minimum_copper_um"]
        if type(thickness) not in (int, float) or not math.isfinite(thickness) or thickness <= 0:
            raise ValueError("minimum_copper_um 需要制造资料明确给出的正数。")
        width = min(track["width_mm"] for track in selected)
        return {**row, "min_nominal_track_width_mm": width, "section_input_mm2": width * thickness / 1000}
    if item["kind"] == "loop-area":
        if len(selected) < 3 or any(track["start"] == track["end"] for track in selected):
            raise ValueError("环路需三段以上非零直线轨迹。")
        first, second = selected[:2]
        first_pair, second_pair = (first["start"], first["end"]), (second["start"], second["end"])
        touching = set(first_pair) & set(second_pair)
        if len(touching) != 1:
            raise ValueError("前两条轨迹须且只能在一个端点相接。")
        start = next(point for point in first_pair if point not in touching)
        points = [start, next(iter(touching))]
        for track in selected[1:]:
            a, b = track["start"], track["end"]
            if a != points[-1] and b != points[-1]:
                raise ValueError("所选记录未按连续端点排序。")
            points.append(b if a == points[-1] else a)
        if points[-1] != start:
            raise ValueError("选定环路未闭合。")
        polygon = Polygon(points)
        if not polygon.is_valid or polygon.area <= 0:
            raise ValueError("选定轨迹存在自交或零面积。")
        return {**row, "projected_area_mm2": polygon.area, "loop_points_mm": points}
    raise ValueError(f"未知制造证据类型 {item['kind']}")


def finite_number(value, key, *, minimum=None, positive=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or (minimum is not None and value < minimum) or (positive and value <= 0)):
        raise ValueError(f"{key} 数值无效。")
    return value


def measure_ampacity(item, tracks):
    layer = item.get("layer")
    selected = selected_tracks(item, tracks) if "track_records" in item else []
    if selected:
        track_layer = "external" if selected[0]["layer"] in LAYERS.values() else "internal"
        if layer is not None and layer != track_layer:
            raise ValueError("layer 与 Tracks6 所选层不符。")
        layer = track_layer
    coefficients = {"external": 0.048, "internal": 0.024}
    if layer not in coefficients:
        raise ValueError("layer 需要 external 或 internal。")
    if not selected and "width_mm" not in item:
        raise ValueError("需要 width_mm 或 track_records。")
    width = finite_number(item["width_mm"], "width_mm", positive=True) if "width_mm" in item else None
    if selected:
        cad_width = min(track["width_mm"] for track in selected)
        width = cad_width if width is None else min(cad_width, width)
    thickness = finite_number(item.get("minimum_copper_um"), "minimum_copper_um", positive=True)
    ambient = finite_number(item.get("ambient_c", 25), "ambient_c", minimum=-273.15)
    target = finite_number(item.get("max_delta_t_c", 10), "max_delta_t_c", positive=True)
    current = finite_number(item["current_a"], "current_a", minimum=0) if "current_a" in item else None
    if current is None and "max_delta_t_c" not in item:
        raise ValueError("需要 current_a 或 max_delta_t_c。")
    # The historical IPC-2221 screening fit uses copper cross-section in square mils.
    area_mm2 = width * thickness / 1000
    factor = coefficients[layer] * (area_mm2 / 0.0254 ** 2) ** 0.725
    max_current = factor * target ** 0.44
    delta_t = (current / factor) ** (1 / 0.44) if current is not None else None
    utilization = current / max_current if current is not None else None
    status = "reference_only"
    if utilization is not None:
        status = "fail" if utilization > 1 and not math.isclose(utilization, 1) else (
            "warn" if utilization >= 0.9 else "pass"
        )
    return {**item, "layer": layer, "locations": selected, "width_mm": width, "section_input_mm2": area_mm2,
            "ambient_c": ambient, "max_delta_t_c": target, "max_current_a": max_current,
            "estimated_delta_t_c": delta_t, "estimated_temp_c": ambient + delta_t if delta_t is not None else None,
            "current_utilization": utilization, "status": status, "model": "ipc2221_legacy_screening_fit",
            "scope": "持续电流单线经验估算。IPC-2152 实板图表还需叠构、铜面和安装散热条件。"}


def review_plan(inputs, pcb):
    if not isinstance(inputs, list) or not all(isinstance(item, dict) for item in inputs):
        raise ValueError("量测计划需要 JSON 对象数组。")
    kinds = {item.get("kind") for item in inputs}
    if kinds - {"trace-section", "loop-area", "ipc2152-ampacity", "mlcc-edge-clearance", "inner-layer-clearance"}:
        raise ValueError("量测计划包含未知制造证据类型。")
    needs_tracks = bool(kinds & {"trace-section", "loop-area"}) or any("track_records" in item for item in inputs)
    if pcb is None and (needs_tracks or kinds & {"mlcc-edge-clearance", "inner-layer-clearance"}):
        raise ValueError("所选检查需要 --pcb。")
    tracks = read_tracks(pcb, include_internal="ipc2152-ampacity" in kinds) if needs_tracks else {}
    rows = []
    for item in inputs:
        kind = item["kind"]
        if kind == "ipc2152-ampacity":
            row = measure_ampacity(item, tracks)
        elif kind == "mlcc-edge-clearance":
            row = read_mlcc_edge_clearance(pcb, item)
        elif kind == "inner-layer-clearance":
            row = read_inner_layer_clearance(pcb, item)
        else:
            row = measure(item, tracks)
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pcb", type=Path)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve() in {path.resolve() for path in (args.plan, args.pcb) if path is not None}:
        parser.error("输出需要独立路径。")
    inputs = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    rows = review_plan(inputs, args.pcb)
    scope = "只覆盖指定外层直线图元的名义线宽截面输入和已闭合单层环路投影面积。"
    if any(row["kind"] not in {"trace-section", "loop-area"} for row in rows):
        scope = "制造过程和名义 CAD 几何初筛。各项适用范围见对应结果。"
    result = {"pcb": args.pcb.name if args.pcb else None, "rows": rows, "scope": scope}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
