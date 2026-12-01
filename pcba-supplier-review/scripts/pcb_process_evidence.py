"""Extract trace cross-section inputs and a selected planar loop's CAD area."""

import argparse
import json
import math
from pathlib import Path

import olefile
from shapely.geometry import Polygon

from altium_io import records, units

LAYERS = {1: "top", 32: "bottom"}


def read_tracks(path):
    tracks = {}
    with olefile.OleFileIO(str(path)) as ole:
        for number, offset, (data,) in records(ole, "Tracks6", 4):
            if data[0] not in LAYERS or data[2] == 2:
                continue
            x1, y1, x2, y2, width = units(data, 13, 5)
            if width > 0:
                tracks[number] = {"record": number, "offset": offset, "layer": LAYERS[data[0]],
                                  "start": (x1, y1), "end": (x2, y2), "width_mm": width}
    return tracks


def measure(item, tracks):
    numbers = item["track_records"]
    source = item.get("evidence")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("每项需有明确选线依据及同版制造资料位置。")
    if not isinstance(numbers, list) or not numbers or any(type(index) is not int or index not in tracks for index in numbers):
        raise ValueError("track_records 需要可读的外层 Tracks6 零基记录号。")
    if len(numbers) != len(set(numbers)):
        raise ValueError("同一量测中的轨迹记录不得重复。")
    selected = [tracks[number] for number in numbers]
    layers = {track["layer"] for track in selected}
    if len(layers) != 1:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pcb", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve() in {args.plan.resolve(), args.pcb.resolve()}:
        parser.error("输出需要独立路径。")
    inputs = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    tracks = read_tracks(args.pcb)
    result = {"pcb": args.pcb.name, "rows": [measure(item, tracks) for item in inputs],
              "scope": "只覆盖指定外层直线图元的名义线宽截面输入和已闭合单层环路投影面积。"}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
