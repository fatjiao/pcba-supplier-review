#!/usr/bin/env python3
"""Scan native PCB drawing evidence and prepare the optional PCB图纸评审 sheet."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import struct
import sys

import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from altium_io import UNIT_MM, write_json
from pcb_geometry import OUTER, classify_openings, outline_polygon, point_coordinates, polygon_parts, positive_number, source
import pcb_process_geometry as geometry
from pcb_process_evidence import finite_number, measure_ampacity
from pcb_drawing_native import BoardData, gap, names, part_anchor, ref_of, selected_nets, selected_parts, witness
from pcb_drawing_emi import scan_emi


BOARD, LAYOUT, POWER, DFM, VISUAL = (
    "板框与叠构", "布局与热应力", "功率载流与过孔", "焊盘丝印与DFM", "高清视觉复核")
# Voltage suffixes also occur on logic signals. A trailing phase-driver
# polarity such as "-L" alone does not identify a mains conductor.
POWER_RE = re.compile(r"^(?!.*(?:^|[_+-])(?:ADC|PWM|FG)\d*(?:$|[_+-]))"
                      r"(?:[LN]\d*(?:$|[_+-])|.*(?:GND|GROUND|VCC|VDD|VSS|VBUS|VIN|VOUT|BAT|PWR|POWER|HV|BUS|"
                      r"MAINS|AC[_+-]?[LN]|(?:^|[_+-])(?:SW|LX|\d+V\d*)(?:$|[_+-])))", re.I)
HOT_RE = re.compile(r"MOSFET|IGBT|RECTIF|BRIDGE|HEAT.?SINK|POWER.?IC|BUCK|BOOST|LDO|TRANSFORMER|"
                    r"整流|变压器|散热片|功率|(?:^|\s)(?:[1-9]\d*(?:\.\d+)?)\s*W\b", re.I)
INDUCTOR_CURRENT = re.compile(r"(?<![\w.])[1-9]\d*(?:\.\d+)?\s*A\b", re.I)
NON_MLCC_VALUE = re.compile(
    r"^\s*(?:R(?:ES(?:ISTOR)?)?(?=$|[/\s_-])|(?:\d+(?:\.\d+)?)\s*(?:R\d*|Ω|OHMS?)(?=$|[/\s_-])"
    r"|(?:JUMPER|LINK|FILM|TANTALUM|ELECTROLYTIC)\b|跳线|电阻|电解|薄膜电容|钽电容)", re.I)
PRIORITY = {"OK": "Info", "NC": "Info", "关注": "P2", "待确认": "P2", "NG": "P1"}
EPS = 1e-9


def thresholds(section, default_warn, default_attention):
    warn = positive_number(section.get("warn_mm", default_warn), "warn_mm")
    attention = positive_number(section.get("attention_mm", default_attention), "attention_mm")
    if warn > attention:
        raise ValueError("warn_mm 不得大于 attention_mm")
    return warn, attention


def check_fields(obj, allowed, label):
    if not isinstance(obj, dict):
        raise ValueError(f"{label} 需要 JSON 对象")
    extra = obj.keys() - set(allowed.split())
    if extra:
        raise ValueError(f"{label} 未知字段 {sorted(extra)}")


def validate_plan(plan):
    check_fields(plan, "mlcc v_cuts thermal mask power_nets minimum_copper_um max_delta_t_c via "
                 "neck_ratio loops isolation_refs isolation_bands sensitive_nets switch_nets "
                 "sensitive_clearance_mm manufacturing", "plan")
    for key, allowed in {
        "mlcc": "refs warn_mm attention_mm", "thermal": "hot_refs electrolytic_refs warn_mm attention_mm",
        "mask": "warn_mm attention_mm covered_pad_records",
        "via": "wide_mm small_mm wall_um group_mm",
        "manufacturing": "drawing board_thickness_mm cti finish v_cut",
    }.items():
        check_fields(plan.get(key, {}), allowed, key)
    for key in ("loops", "isolation_bands"):
        if not isinstance(plan.get(key, []), list) or any(not isinstance(x, dict) for x in plan.get(key, [])):
            raise ValueError(f"{key} 需要对象数组")
    for loop in plan.get("loops", []):
        check_fields(loop, "id track_records evidence max_area_mm2", "loops")
        if "track_records" not in loop:
            raise ValueError("loops 需要 track_records")
        if "max_area_mm2" in loop:
            positive_number(loop["max_area_mm2"], "max_area_mm2")
    for band in plan.get("isolation_bands", []):
        check_fields(band, "id xy_mm evidence allowed_nets", "isolation_bands")
        for key in ("id", "evidence"):
            if not isinstance(band.get(key), str) or not band[key].strip():
                raise ValueError(f"isolation_bands 需要 {key}")
        outline_polygon(band.get("xy_mm"), "isolation_bands.xy_mm")
        names(band.get("allowed_nets", []), "allowed_nets")
    for key in ("minimum_copper_um", "max_delta_t_c", "neck_ratio", "sensitive_clearance_mm"):
        if key in plan:
            positive_number(plan[key], key)
    if plan.get("neck_ratio", 0.6) >= 1:
        raise ValueError("neck_ratio 需小于 1")
    for key, value in plan.get("via", {}).items():
        positive_number(value, key)
    for key, value in plan.get("manufacturing", {}).items():
        if key == "board_thickness_mm":
            positive_number(value, key)
        elif not (isinstance(value, str) and value.strip() or
                  key == "cti" and type(value) in (int, float) and 0 < value < math.inf):
            raise ValueError(f"manufacturing.{key} 需要有效证据")
    for key, warn, attention in (("mlcc", 2, 3), ("thermal", 1.5, 3), ("mask", 0.18, 0.25)):
        thresholds(plan.get(key, {}), warn, attention)
    covered = plan.get("mask", {}).get("covered_pad_records", [])
    if not isinstance(covered, list) or any(type(i) is not int or i < 0 for i in covered):
        raise ValueError("covered_pad_records 需要 Pads6 零基记录号数组")
    power = plan.get("power_nets", [])
    if isinstance(power, dict):
        names(list(power), "power_nets")
        for net, current in power.items():
            if current is not None:
                finite_number(current, net, minimum=0)
    else:
        names(power, "power_nets")
    return geometry.vcut_axes(plan.get("v_cuts", []))


def coordinate(anchor):
    x, y = anchor["xy_mm"]
    return f"{anchor['layer']} ({x:.4f}, {y:.4f}) mm"


def trace(anchor):
    return f"{anchor['stream']} #{anchor['index']}"


def verdict(distance, warn, attention):
    return "NG" if distance < warn else "关注" if distance < attention else "OK"


def standard(warn, attention):
    return f"<{warn:g} mm 告警，<{attention:g} mm 关注"


def assembly_check(part, decision, finding, action, data):
    """Keep geometry and its verdict when a footprint may be unpopulated."""
    hint = part.get("unfitted_hint")
    if hint:
        data.update(assembly_hint=hint, geometry_decision=decision)
        finding += f"{hint} 提示不装，按实装筛查为 {decision}。"
        action = "核对 BOM 与装配变体，实装时" + action
        if decision in {"NG", "关注"}:
            decision = "待确认"
    return finding, decision, action


def via_pour_neighbours(board, via, radius):
    """Locate possible bypasses without crediting unverified barrel capacity."""
    selected = via["anchor"]
    net = selected["net"]
    point = Point(selected["xy_mm"])
    local = [(center, lands) for center, _, _, lands in board.vias
             if lands["top"].net == net and point.distance(center) <= radius]
    if len(local) < 2:
        return []
    origin = next(lands for _, lands in local if lands["top"].index == selected["index"])
    conductors = [obj for obj in board.copper if obj.net == net and obj.layer in origin
                  and obj.stream in {"Tracks6", "Regions6", "Fills6", "Arcs6"}]
    shared = [(obj, part) for obj in conductors for part in polygon_parts(obj.polygon)
              if part.intersects(origin[obj.layer].polygon)]
    neighbours = []
    for center, lands in local:
        if lands["top"].index == selected["index"]:
            continue
        contacts = defaultdict(list)
        for obj, part in shared:
            if part.intersects(lands[obj.layer].polygon):
                contacts[obj.layer].append([obj.stream, obj.index])
        if (contacts.get("top") and contacts.get("bottom")
                and any(stream in {"Regions6", "Fills6"} for pairs in contacts.values() for stream, _ in pairs)):
            neighbours.append({"anchor": lands["top"].anchor(center), "shared": dict(contacts)})
    return neighbours


class Report:
    def __init__(self, board, plan, cuts):
        self.board, self.plan, self.cuts = board, plan, cuts
        self.rows, self.details, self.witnesses = [], {}, {}

    def add(self, category, kind, item, target, rule, finding, decision, action, *,
            hit=None, data=None, priority=None, location="全板"):
        key = f"PCBR-{len(self.rows) + 1:02d}"
        self.details[key] = {"kind": kind, **(data or {})}
        if hit:
            self.witnesses[key] = hit
            anchors = [hit[k] for k in ("a", "b") if k in hit]
            location = " → ".join(coordinate(a) for a in anchors)
            action += " · " + " → ".join(trace(a) for a in anchors)
        self.rows.append(dict(id=key, category=category, priority=priority or PRIORITY[decision],
                              item=item, target=target, location=location, standard=rule, finding=finding,
                              decision=decision, action=action))

    def board_checks(self):
        b = self.board
        x, y, right, top = b.outline.bounds
        layers = [layer["name"] for layer in b.stack["copper_layers"]]
        envelope = shapely.union_all([Polygon(p.exterior) for p in polygon_parts(b.outline)])
        classes = classify_openings(b.openings, envelope, b.copper)
        drill_info = {d.id: (plated, slot) for d, plated, slot in b.drills}
        for entry, opening in zip(classes, b.openings):
            entry.update(stream=opening.stream, index=opening.index, offset=opening.offset,
                         xy_mm=point_coordinates(opening.polygon.centroid))
            if opening.id in drill_info:
                entry["plated"], entry["slotted"] = drill_info[opening.id]
        summary = self.board_summary = {
            "width_mm": right - x, "height_mm": top - y, "bounds_mm": list(b.outline.bounds),
            "copper_layer_count": len(layers), "layer_names": layers,
            "cutouts": sum(o.stream != "Pads6" for o in b.openings),
            "slotted_drills": sum(slot for _, _, slot in b.drills),
            "npth": sum(not plated for _, plated, _ in b.drills),
            "mounting_holes": sum(e["classification"] == "mounting_hole" for e in classes),
            "outside_outline": []}
        outlines = [{"stream": "BoardRegions", "index": i, "offset": off, "bounds_mm": list(poly.bounds)}
                    for i, off, poly in b.regions]
        self.add(BOARD, "outline", "板框、叠构与开孔", "全板", "按原生 XY 外包尺寸、铜层链和切口计数",
                 f"{right-x:.4f} × {top-y:.4f} mm，{len(layers)} 层 {' / '.join(layers)}。"
                 f"板切口 {summary['cutouts']}，槽孔 {summary['slotted_drills']}，NPTH {summary['npth']}，"
                 f"安装孔候选 {summary['mounting_holes']}。", "OK",
                 "按制板图复核用途 · Board6[0]、BoardRegions、Regions6、Pads6",
                 location=f"({x:.4f}, {y:.4f}) 至 ({right:.4f}, {top:.4f}) mm",
                 data={"regions": outlines, "openings": classes, "stack": b.stack})
        for part in b.parts:
            items = b.parts_by_id[part["index"]]
            candidates = [c for c in items if not b.outline.covers(c.polygon)]
            if candidates:
                obj = max(candidates, key=lambda c: c.polygon.difference(b.outline).area)
                outside = obj.polygon.difference(b.outline)
                point = outside.representative_point()
                start = obj.anchor(point)
                area = outside.area
            elif not items and part["xy_mm"] and not b.outline.covers(Point(part["xy_mm"])):
                point, start, area = Point(part["xy_mm"]), part_anchor(part), None
            else:
                continue
            end = nearest_points(point, b.outline.boundary)[1]
            summary["outside_outline"].append(ref_of(part))
            area_label = f"所示图元越界面积 {area:.5f} mm²" if area is not None else "仅器件锚点可读"
            self.add(BOARD, "outside_outline", "器件越出板框", ref_of(part), "焊盘与本体投影在板内或有悬伸依据",
                     f"{area_label}，图示点距边 {point.distance(end):.4f} mm。", "关注",
                     "核对连接器悬伸、结构许可及铜边",
                     hit=witness(start, b.boundary(point_coordinates(end), start["layer"]), point.distance(end)),
                     data={"outside_outline": True, "area_mm2": area, "component": part_anchor(part)})
        mfg = self.plan.get("manufacturing", {})
        missing = [label for key, label in (("drawing", "制板图"), ("board_thickness_mm", "板厚"),
                   ("cti", "CTI"), ("finish", "表面处理")) if key not in mfg]
        if "minimum_copper_um" not in self.plan:
            missing.append("成品最小铜厚")
        if not self.cuts and "v_cut" not in mfg:
            missing.append("V-Cut")
        self.add(BOARD, "manufacturing", "制造资料核对", "全板", "同版制造条件可追溯",
                 "缺 " + "、".join(missing) if missing else "计划已列制造条件。",
                 "待确认" if missing else "OK", "核对制板图和制造商公差 · Board6[0] / plan",
                 data={"missing": missing, "manufacturing": mfg})
        if b.warnings:
            self.add(BOARD, "coverage", "原生记录覆盖", "全板", "核对未覆盖图元与位号绑定",
                     f"{len(b.warnings)} 条读取提示。{b.warnings[0]}", "待确认",
                     "逐条核对证据文件 warnings，受影响范围需补证。")

    def layout(self):
        b = self.board
        mlcc = self.plan.get("mlcc", {})
        warn, attention = thresholds(mlcc, 2, 3)
        parts = selected_parts(b, mlcc, "refs", lambda ref, hint: re.fullmatch(r"C\d+[A-Z]*", ref, re.I)
                               and (geometry.CHIP_PACKAGE.search(hint) or "MLCC" in hint.upper()))
        if "refs" not in mlcc:
            # A capacitor footprint can be repurposed as a jumper. A unique
            # schematic value is stronger evidence than an old package label.
            excluded = []
            for part in parts:
                value = part.get("schematic_value") or part.get("comment") or ""
                if NON_MLCC_VALUE.search(value):
                    excluded.append({**part_anchor(part), "value": value,
                                     "source": "SCH" if part.get("schematic_value") else "PCB"})
            if excluded:
                self.board_summary["excluded_mlcc"] = excluded
                omitted = {item["index"] for item in excluded}
                parts = [part for part in parts if part["index"] not in omitted]
        if not parts:
            self.add(LAYOUT, "mlcc-edge-clearance", "MLCC 板边与分板", "全板", standard(warn, attention),
                     "未选中 MLCC 候选。", "待确认", "核对封装和位号 · Components6")
        axes = {"BoardRegions": segment_index(shapely.union_all([p.exterior for p in polygon_parts(b.outline)]))}
        axes.update((label, segment_index(axis)) for label, axis, _ in self.cuts)
        cut_ids = {cut[0]: i for i, cut in enumerate(self.cuts)}
        for part in parts:
            owner = part["index"]
            items = b.parts_by_id[owner]
            pads = {pad.index: pad for pad in b.pads[owner] if pad.pad}
            if len({p.pad for p in pads.values()}) < 2:
                anchor = part_anchor(part)
                self.add(LAYOUT, "mlcc-edge-clearance", "MLCC 板边与分板", ref_of(part), standard(warn, attention),
                         f"读到 {len(pads)} 个焊盘，端子不足。", "待确认", "核对封装和焊盘",
                         hit=witness(anchor) if anchor["xy_mm"] else None,
                         data={"status": "insufficient_geometry", "component": anchor})
                continue
            distances = geometry.mlcc_distances(b.outline, items, self.cuts, warn, attention)
            edge, cut = distances["edge_witness"], distances["v_cut_witness"]
            orientations = {}
            for name, record in (("edge", edge), ("v_cut", cut)):
                if not record:
                    continue
                axis = axes[record["boundary"]]
                orientations[name] = orientation(list(pads.values()), axis, record["boundary_xy_mm"])
            nearest_cut = cut is not None and cut["distance_mm"] < edge["distance_mm"]
            closest = cut if nearest_cut else edge
            orient = orientations["v_cut" if nearest_cut else "edge"]
            a, end = closest["component_anchor"], closest["boundary_xy_mm"]
            if nearest_cut:
                boundary = {"stream": "plan.v_cuts", "index": cut_ids[cut["boundary"]],
                            "xy_mm": end, "layer": a["layer"]}
            else:
                boundary = b.boundary(end, a["layer"])
            decision = {"warn": "NG", "attention": "关注", "pass": "OK"}[distances["status"]]
            stress = any(d and orientations[k]["direction"] == "parallel" and d["distance_mm"] < attention
                         for k, d in (("edge", edge), ("v_cut", cut)))
            cut_text = f"{cut['distance_mm']:.4f} mm，{orientations['v_cut']['text']}" if cut else "未给分板线"
            hit = witness(a, boundary, closest["distance_mm"], orient["text"])
            if len(pads) == 2:
                hit["terminal_axis_mm"] = [point_coordinates(p.polygon.centroid) for p in pads.values()]
            data = {**distances, "orientation": orientations, "axis_pads": list(pads)}
            finding = (f"板边 {edge['distance_mm']:.4f} mm，{orientations['edge']['text']}。V-Cut {cut_text}。"
                       + ("近边平行，按项目规则提高板弯风险优先级。" if stress else ""))
            finding, decision, action = assembly_check(part, decision, finding,
                                                       "按实际分板受力方向复核，必要时移位或旋转", data)
            self.add(LAYOUT, "mlcc-edge-clearance", "MLCC 板边与分板", ref_of(part), standard(warn, attention),
                     finding, decision, action, hit=hit, data=data,
                     priority={"NG": "P0", "关注": "P1"}.get(decision) if stress else None)

        thermal = self.plan.get("thermal", {})
        hot = selected_parts(b, thermal, "hot_refs", lambda ref, hints:
                             re.match(r"^(Q|BR|BD|HS|T|TR|RP)\d", ref, re.I) or HOT_RE.search(hints)
                             or (re.match(r"L\d", ref, re.I) and INDUCTOR_CURRENT.search(hints))
                             or (re.match(r"R\d", ref, re.I) and re.search(r"2010|2512|3920", hints)))
        caps = selected_parts(b, thermal, "electrolytic_refs", lambda ref, hints:
                              re.match(r"EC\d", ref, re.I) or re.search(r"ELECTROLYT|电解|CAPAE|CAPPR|CP_RADIAL", hints, re.I)
                              or re.match(r"C\d", ref, re.I) and re.search(r"RADIAL|SMD[_-]?EL|ALUM", hints, re.I))
        warn, attention = thresholds(thermal, 1.5, 3)
        cap_ids = {cap["index"] for cap in caps}
        by_layer = defaultdict(list)
        for p in hot:
            if p["index"] in cap_ids:
                continue
            for obj in b.parts_by_id[p["index"]]:
                by_layer[obj.layer].append(obj)
        trees = {layer: STRtree([o.polygon for o in group]) for layer, group in by_layer.items()}
        for cap in caps:
            pairs = []
            for obj in b.parts_by_id[cap["index"]]:
                if obj.layer in trees:
                    other = by_layer[obj.layer][int(trees[obj.layer].nearest(obj.polygon))]
                    if obj.ref != other.ref:
                        pairs.append((obj, other))
            if not pairs:
                anchor = part_anchor(cap)
                self.add(LAYOUT, "thermal", "热源与电解电容", ref_of(cap), standard(warn, attention),
                         "缺同面可比热源或投影。", "待确认", "核对热源清单及器件本体",
                         hit=witness(anchor) if anchor["xy_mm"] else None, data={"component": anchor})
                continue
            first, second = min(pairs, key=lambda pair: pair[0].polygon.distance(pair[1].polygon))
            hit = gap(first, second)
            distance = hit["measurement_mm"]
            data = {"distance_mm": distance}
            geometry_text = f"同面最短焊盘或可读本体投影距 {distance:.4f} mm。"
            if distance == 0:
                area = first.polygon.intersection(second.polygon).area
                data["overlap_mm2"] = area
                hit["label"] = f"投影交叠 {area:.5f} mm²"
                geometry_text += f"{hit['label']}，实物外形待核。"
            finding, decision, action = assembly_check(
                cap, verdict(distance, warn, attention), geometry_text,
                "结合功耗、风道和电容寿命复核", data)
            self.add(LAYOUT, "thermal", "热源与电解电容", f"{first.ref} / {second.ref}", standard(warn, attention),
                     finding, decision, action, hit=hit, data=data)
        if not caps:
            self.add(LAYOUT, "thermal", "热源与电解电容", "全板", standard(warn, attention),
                     f"热源候选 {len(hot)}，未选中电解电容。", "待确认", "核对电容类型 · Components6")
        self.overlap()

    def overlap(self):
        b = self.board
        pads = [p for group in b.pads.values() for p in group if p.net]
        excluded = {ref_of(p) for p in b.parts if re.match(r"(?:HS|SH|SHIELD)\d", ref_of(p), re.I)
                    or re.search(r"HEAT.?SINK|SHIELD|屏蔽罩|散热片", p["hints"], re.I)}
        bodies = [obj for obj in b.bodies if obj.ref not in excluded]
        pairs = {}
        for group in (pads, bodies):
            tree = STRtree([obj.polygon for obj in group])
            for i, first in enumerate(group):
                for j in sorted(tree.query(first.polygon, predicate="intersects")):
                    second = group[j]
                    if (i >= j or first.layer != second.layer or first.ref == second.ref
                            or first.stream == "Pads6" and first.net == second.net):
                        continue
                    overlap = first.polygon.intersection(second.polygon)
                    ratio = overlap.area / min(first.polygon.area, second.polygon.area)
                    if ratio < (0.2 if first.stream == "ComponentBodies6" else 0.01):
                        continue
                    key = (*sorted((first.ref, second.ref)), first.layer, first.stream)
                    if key not in pairs or pairs[key][0] < overlap.area:
                        pairs[key] = overlap.area, ratio, first, second, overlap.representative_point()
        for area, ratio, first, second, point in pairs.values():
            self.add(LAYOUT, "overlap", "同面占用重叠", f"{first.ref} / {second.ref}", "异网焊盘或本体投影交叠",
                     f"重叠 {area:.5f} mm²，占较小投影 {ratio:.1%}。",
                     "NG" if first.stream == "Pads6" else "关注", "核对 DRC、装配变体与高度",
                     hit=witness(first.anchor(point), second.anchor(point), 0),
                     data={"area_mm2": area, "fraction": ratio})
        if not pairs:
            # A pair must be on one face, with different owners and (for pads) different nets.
            comparable = False
            for side in OUTER.values():
                lands = [p for p in pads if p.layer == side]
                if (len({p.ref for p in bodies if p.layer == side}) >= 2 or
                        len({p.ref for p in lands}) >= 2 and len({p.net for p in lands}) >= 2):
                    comparable = True
                    break
            self.add(LAYOUT, "overlap", "同面占用重叠", "全板", "筛查异网焊盘与本体同类投影",
                     f"已筛 {len(pads)} 个有网焊盘投影和 {len(bodies)} 个本体，未见显著交叠。"
                     if comparable else "缺少同面不同器件的异网焊盘对或本体对。",
                     "OK" if comparable else "待确认",
                     "按可读投影初筛 · Pads6 / ComponentBodies6")

    def power(self):
        b, plan = self.board, self.plan
        nets = selected_nets(b, plan, "power_nets", POWER_RE)
        loads = plan.get("power_nets", {})
        ratio = plan.get("neck_ratio", 0.6)
        self.limit = plan.get("max_delta_t_c", 10)
        copper_um = plan.get("minimum_copper_um")
        groups = defaultdict(lambda: defaultdict(list))
        for i, obj in b.lines.items():
            if obj.net in nets and i in b.tracks:
                groups[obj.net][obj.layer].append(b.tracks[i])
        pads = defaultdict(list)
        for obj in b.copper:
            if obj.stream == "Pads6" and obj.net in nets:
                pads[obj.net, obj.layer].append(obj)
        if not nets:
            self.add(POWER, "ampacity", "功率走线", "全板", "核对功率网络范围", "未选中网络。",
                     "待确认", "按主回路提供网名 · Nets6")
        for net in sorted(nets):
            load = loads.get(net) if isinstance(loads, dict) else None
            if not groups[net]:
                self.add(POWER, "ampacity", "功率走线", net, "需有可读直线段",
                         "未见可用 Tracks6，可能仅靠铺铜或焊盘连接。", "待确认", "复核铜面和实际路径 · Nets6")
                continue
            for layer, raw in sorted(groups[net].items()):
                # Filter only fully hidden copper, never centerlines, partial
                # overlaps, pours or a union of adjacent features. Keep the
                # original groups intact for direct via contact checks.
                candidates = pads[net, layer] + [b.lines[t["record"]] for t in raw]
                index = STRtree([obj.polygon for obj in candidates])
                tracks, covered = [], []
                for t in raw:
                    polygon = b.lines[t["record"]].polygon
                    for i in sorted(index.query(polygon)):
                        other = candidates[i]
                        if (other.stream == "Tracks6"
                                and b.tracks[other.index]["width_mm"] <= t["width_mm"]):
                            continue
                        if other.polygon.covers(polygon):
                            covered.append({**t, "covered_by": other.anchor(polygon.centroid)})
                            break
                    else:
                        tracks.append(t)
                raw_min = min(raw, key=lambda t: t["width_mm"])
                result = {"raw_min_width_mm": raw_min["width_mm"], "raw_narrowest": raw_min,
                          "covered_tracks": covered}
                if not tracks:
                    sample = covered[0]
                    self.add(POWER, "ampacity", "最小线宽与温升", net, "需有可独立量测的直线段",
                             f"{layer} 共 {len(raw)} 段全部被同网焊盘或宽线覆盖，未估算载流。", "待确认",
                             "核对实际载流铜面及焊盘连接",
                             hit=witness(track_hit(b, sample)["a"], sample["covered_by"], label="完全覆盖"),
                             data={**result, "min_width_mm": None, "narrowest": None, "neck_down": False, "necks": []})
                    continue
                narrow = min(tracks, key=lambda t: t["width_mm"])
                width = narrow["width_mm"]
                # Necks require a local, connected change. A distant branch is not evidence.
                junctions = defaultdict(list)
                for t in tracks:
                    for point in (t["start"], t["end"]):
                        junctions[point].append(t)
                necks = []
                for xy, connected in junctions.items():
                    if len(connected) < 2:
                        continue
                    small, *_, large = sorted(connected, key=lambda t: t["width_mm"])
                    if small["width_mm"] <= large["width_mm"] * ratio + EPS:
                        necks.append({"narrow_record": small["record"], "wide_record": large["record"],
                                      "xy_mm": xy, "width_mm": small["width_mm"], "from_mm": large["width_mm"]})
                hit = track_hit(b, narrow)
                result.update(min_width_mm=width, narrowest=narrow, neck_down=bool(necks), necks=necks)
                decision = "待确认"
                desc = f"{layer} 最窄 {width:.5f} mm，{len(necks)} 处颈缩候选。"
                if covered:
                    desc += f"已排除同网完全覆盖段 {len(covered)} 条。"
                if copper_um:
                    calc = measure_ampacity({"track_records": [narrow["record"]], "minimum_copper_um": copper_um,
                                             "max_delta_t_c": self.limit, **({"current_a": load} if load is not None else {})},
                                            b.tracks)
                    result["ampacity"] = calc
                    desc += f"{copper_um:g} µm、ΔT {self.limit:g} °C 估算 {calc['max_current_a']:.3f} A。"
                    desc += (f"{load:g} A 时 ΔT≈{calc['estimated_delta_t_c']:.2f} °C。" if load is not None
                             else "未给持续电流。")
                    decision = {"fail": "NG", "warn": "关注", "pass": "OK", "reference_only": "待确认"}[calc["status"]]
                else:
                    desc += "缺最小成品铜厚，未估算载流。"
                self.add(POWER, "ampacity", "最小线宽与温升", net, "IPC-2221 经验式，利用率 ≥90% 关注、>100% 告警",
                         desc, decision, "核对支路分流、最薄铜厚及散热条件", hit=hit, data=result)
                for neck in necks:
                    first, second = (b.lines[neck[k]] for k in ("narrow_record", "wide_record"))
                    point = Point(neck["xy_mm"])
                    self.add(POWER, "neck_down", "走线颈缩", net, f"同层相接段窄宽比 ≤{ratio:g}",
                             f"{neck['from_mm']:.5f} → {neck['width_mm']:.5f} mm。", "关注",
                             "核实是否主干，确认瓶颈长度和并行铜面",
                             hit={**witness(first.anchor(point), second.anchor(point), neck["width_mm"], "线宽"),
                                  "from_mm": neck["from_mm"]},
                             data=neck, priority="P1")
            self.via_groups(net, groups[net], load)

    def via_groups(self, net, layers, load):
        b = self.board
        config = self.plan.get("via", {})
        wide, small = config.get("wide_mm", 1.0), config.get("small_mm", 0.4)
        wall, radius = config.get("wall_um"), config.get("group_mm", 1.5)
        rule = f"线宽 ≥{wide:g} mm 且单孔 ≤{small:g} mm，或总估算载流低于需求"
        sides = ("top", "bottom")
        indices = {side: STRtree([b.lines[t["record"]].polygon for t in layers[side]]) for side in sides}
        vias = []
        for center, hole, sizes, lands in b.vias:
            if lands["top"].net != net:
                continue
            matches = {side: [layers[side][j] for j in sorted(indices[side].query(
                lands[side].polygon, predicate="intersects"))] for side in sides}
            if not all(matches.values()):
                continue
            via = {"anchor": lands["top"].anchor(center), "bottom": lands["bottom"].anchor(center),
                   "hole_mm": hole, "top_diameter_mm": sizes[1], "bottom_diameter_mm": sizes[32],
                   "min_ring_mm": (min(sizes[1], sizes[32]) - hole) / 2,
                   "tracks": {side: [t["record"] for t in tracks] for side, tracks in matches.items()},
                   "max_width_mm": max(t["width_mm"] for tracks in matches.values() for t in tracks)}
            if wall:
                # Unroll the barrel using the inner circumference. This is a proxy, not a via rating.
                estimate = measure_ampacity({"layer": "internal", "width_mm": math.pi * hole,
                                             "minimum_copper_um": wall, "max_delta_t_c": self.limit}, {})
                via["estimated_a"] = estimate["max_current_a"]
            vias.append(via)
        # The two centres are quantised independently. Allow one native grid
        # step only for grouping, never for a clearance or a measured width.
        search_radius = radius + UNIT_MM
        clusters, cells = [], defaultdict(list)
        for via in vias:
            x, y = (math.floor(v / search_radius) for v in via["anchor"]["xy_mm"])
            # Every member must be within radius of the first, so distant groups can be skipped.
            nearby = (idx for i in range(x-1, x+2) for j in range(y-1, y+2) for idx in cells.get((i, j), ()))
            for index in sorted(nearby):
                cluster = clusters[index]
                if (all(math.dist(other["anchor"]["xy_mm"], via["anchor"]["xy_mm"]) <= search_radius
                        for other in cluster)
                        and all(set(via["tracks"][side]).intersection(*(v["tracks"][side] for v in cluster))
                                for side in sides)):
                    cluster.append(via)
                    break
            else:
                cells[x, y].append(len(clusters))
                clusters.append([via])
        if not clusters:
            self.add(POWER, "via_transition", "换层过孔", net, rule, "直接接触上下两面同网直线的贯通孔 0 颗。",
                     "待确认" if all(layers[s] for s in sides) else "NC",
                     "范围仅限顶底直线直接换层，核查铜面、通孔焊盘与盲埋孔 · Vias6 / Tracks6",
                     data={"via_count": 0})
        for group in clusters:
            limiting = min(group, key=lambda v: v["hole_mm"])
            width = max(v["max_width_mm"] for v in group)
            total = sum(v["estimated_a"] for v in group) if wall else None
            single = len(group) == 1 and width >= wide and limiting["hole_mm"] <= small
            insufficient = total is not None and load is not None and total < load
            min_ring = min(v["min_ring_mm"] for v in group)
            decision = ("NG" if insufficient or min_ring <= 0 else "关注" if single else
                        "待确认" if load is None or total is None else "OK")
            desc = (f"顶底换层 {len(group)} 颗，接线最大 {width:.4f} mm，最小孔径 {limiting['hole_mm']:.4f} mm，"
                    f"最小焊环 {min_ring:.4f} mm。")
            desc += f"孔壁 {wall:g} µm，等效总载流 {total:.3f} A。" if wall else "未给孔壁铜厚。"
            desc += f"需求 {load:g} A。" if load is not None else "需求电流待核。"
            hit = witness(limiting["anchor"], limiting["bottom"], limiting["hole_mm"], "孔径")
            hit["via_group"] = [v["anchor"] for v in group]
            neighbours = via_pour_neighbours(b, limiting, search_radius) if single else []
            if neighbours:
                hit["via_neighbours"] = [v["anchor"] for v in neighbours]
                desc += f"另有 {len(neighbours)} 颗同网邻孔经面铜相接，分流未计。"
            self.add(POWER, "via_transition", "换层过孔载流瓶颈", net, rule, desc, decision,
                     "核查孔壁镀铜、分流与并联路径，必要时加孔",
                     hit=hit,
                     data={"via_count": len(group), "vias": group, "total_estimated_a": total,
                           "group_mm": radius, "group_tolerance_mm": UNIT_MM,
                           "pour_neighbours": neighbours,
                           "shared_tracks": {side: sorted(set.intersection(*(set(v["tracks"][side]) for v in group)))
                                             for side in sides},
                           "required_a": load, "single_small_via": single, "insufficient": insufficient,
                           "max_delta_t_c": self.limit, "wall_um": wall})

    def dfm(self, render_overview):
        b = self.board
        mask = self.plan.get("mask", {})
        warn, attention = thresholds(mask, 0.18, 0.25)
        covered = set(mask.get("covered_pad_records", []))
        if covered - b.owner.keys():
            raise ValueError("covered_pad_records 含未知 Pads6 编号")
        exposed = [p for p in b.copper if p.stream == "Pads6" and p.layer in OUTER.values()
                   and p.index not in covered]
        tree = STRtree([p.polygon for p in exposed])
        close, pad_nets = defaultdict(list), defaultdict(set)
        for i, pad in enumerate(exposed):
            owner = b.owner[pad.index]
            if not pad.net or owner is None or not pad.ref:
                continue
            pad_nets[owner, pad.layer].add(pad.net)
            for j in sorted(tree.query(pad.polygon, predicate="dwithin", distance=attention)):
                other = exposed[j]
                if (i >= j or other.layer != pad.layer or owner != b.owner[other.index]
                        or not other.net or other.net == pad.net):
                    continue
                distance = pad.polygon.distance(other.polygon)
                if distance < attention:
                    close[owner, pad.layer].append((distance, pad, other))
        for pairs in close.values():
            distance, pad, other = min(pairs, key=lambda t: t[0])
            self.add(DFM, "mask_bridge", "阻焊桥风险", f"{pad.ref} {pad.pad} / {other.pad}", standard(warn, attention),
                     f"同面异网焊盘 {len(pairs)} 对低于关注值，最小铜边距 {distance:.5f} mm。",
                     verdict(distance, warn, attention), "扣除两侧开窗扩展，核对阻焊 Gerber 与板厂能力",
                     hit=gap(pad, other), data={"distance_mm": distance, "pairs": [
                         gap(a, c) for _, a, c in pairs]})
        if not close:
            comparable = sum(len(nets) >= 2 for nets in pad_nets.values())
            self.add(DFM, "mask_bridge", "阻焊桥风险", "全板", standard(warn, attention),
                     f"{len(exposed)} 个可读外层焊盘投影，{comparable} 组同器件同面异网焊盘可比，未见低于阈值候选。"
                     if comparable else "缺少同器件、同面且网络已知的异网焊盘对。",
                     "OK" if comparable else "待确认",
                     "按铜边距预筛，复核开窗扩展 · Pads6", data={"comparable_groups": comparable})
        hits = comparable_texts = 0
        exposed_layers = {p.layer for p in exposed}
        for text in b.texts:
            if not text["text"].strip():
                continue
            layer = {33: "top", 34: "bottom"}[text["layer_code"]]
            if layer not in exposed_layers:
                continue
            comparable_texts += 1
            point = Point(text["xy_mm"])
            for j in sorted(tree.query(point, predicate="intersects")):
                pad = exposed[j]
                if pad.layer != layer:
                    continue
                hits += 1
                anchor = {"stream": "Texts6", "index": text["index"], "offset": text["offset"],
                          "layer": layer, "xy_mm": text["xy_mm"], "ref": text["text"][:24]}
                depth = point.distance(pad.polygon.boundary)
                self.add(DFM, "silk_on_pad", "丝印文字压焊盘", f"{pad.ref or '自由焊盘'}-{pad.pad}",
                         "同面丝印锚点避开裸露焊盘", f"{text['text'][:60]} 锚点落入焊盘，距铜边 "
                         f"{depth:.4f} mm。", "关注",
                         "复核实际字形、隐藏属性及阻焊开窗",
                         hit=witness(anchor, pad.anchor(point), label=f"锚点至铜边 {depth:.4f} mm · 字形待核"),
                         data={"text": text["text"], "to_edge_mm": depth})
        if not hits:
            self.add(DFM, "silk_on_pad", "丝印锚点与焊盘", "全板", "同面丝印锚点避开裸露焊盘",
                     f"已检查 {comparable_texts} 个同面有效文字锚点，未发现命中。"
                     if comparable_texts else "缺少可与裸露焊盘同面比较的有效文字锚点。",
                     "OK" if comparable_texts else "待确认",
                     "字形边界与开窗仍需复核 · Texts6 / Pads6", data={"comparable_texts": comparable_texts})
        self.test_points(exposed)
        for side, title in (("top", "顶面"), ("bottom", "底面")):
            view = f"overview_{side}.png" if render_overview else "未生成整板图"
            self.add(VISUAL, "visual_review", f"{title}极性、1 脚与布局", title,
                     "对照原分辨率整板、局部图及同版丝印和装配文件",
                     "待目视核对极性、1 脚、可读性、回流路径和热源。锚点图不含实际丝印字形。",
                     "待确认", f"按位号记录所见和文件版次 · {view} / Texts6 / Pads6",
                     location=f"{title}全板", data={"layer": side, "reviewed": False})

    def test_points(self, exposed):
        b = self.board
        refs = {p["index"] for p in b.parts if re.match(r"TP", ref_of(p), re.I)}
        pads = [p for p in exposed if b.owner[p.index] in refs]
        diameter = min(((b.pad_sizes[p.index, p.layer], p) for p in pads), key=lambda x: x[0], default=None)
        spacing = None
        for side in OUTER.values():
            group = [p for p in pads if p.layer == side]
            if len(group) < 2:
                continue
            points = [p.polygon.centroid for p in group]
            tree = STRtree(points)
            for i, point in enumerate(points):
                # Search to the current best distance, including coincident centres.
                candidates = range(i) if spacing is None else sorted(
                    tree.query(point, predicate="dwithin", distance=spacing[0] + EPS))
                for j in candidates:
                    if j >= i or b.owner[group[i].index] == b.owner[group[j].index]:
                        continue
                    d = point.distance(points[j])
                    if spacing is None or d < spacing[0]:
                        spacing = d, group[i].anchor(point), group[j].anchor(points[j])
        d_min = diameter[0] if diameter else None
        pitch = spacing[0] if spacing else None
        hit = witness(spacing[1], spacing[2], pitch, "中心距") if spacing else None
        data = {"count": len(refs), "min_diameter_mm": d_min, "min_pitch_mm": pitch,
                "readable_count": len({b.owner[p.index] for p in pads})}
        if diameter:
            data["diameter_anchor"] = diameter[1].anchor(diameter[1].polygon.centroid)
            hit = hit or witness(data["diameter_anchor"], distance=d_min, label="最小短径")
        fmt = lambda n: "无可比值" if n is None else f"{n:.4f} mm"
        self.add(DFM, "test_points", "测试点可达性", "TP*", "按位号计数，同面异位号中心距",
                 f"{len(refs)} 处，最小焊盘短径 {fmt(d_min)}，最小中心距 {fmt(pitch)}。",
                 "待确认" if spacing is None or data["readable_count"] != len(refs) else "OK",
                 "核对针床、开窗和测试覆盖 · Components6 / Pads6", hit=hit, data=data)


def segment_index(boundary):
    return STRtree([LineString((a, b)) for line in shapely.get_parts(boundary)
                    for a, b in zip(line.coords, list(line.coords)[1:]) if a != b])


def orientation(pads, boundary, xy):
    """Compare the terminal axis to a closest boundary segment, modulo 180 degrees."""
    points = [p.polygon.centroid for p in pads]
    if len(points) != 2 or points[0].distance(points[1]) < EPS:
        return {"direction": "unknown", "angle_deg": None, "text": "长轴不确定"}
    axis = math.atan2(points[1].y - points[0].y, points[1].x - points[0].x)
    location = Point(xy)
    near = boundary.query(location, predicate="dwithin", distance=EPS)
    if not len(near):
        near = boundary.query_nearest(location)
    # At a corner both directions can be limiting. Report the more conservative angle.
    def difference(line):
        a, b = line.coords
        tangent = math.atan2(b[1] - a[1], b[0] - a[0])
        return abs(math.degrees(math.remainder(axis - tangent, math.pi)))

    segment = min((boundary.geometries[i] for i in near), key=difference)
    angle = difference(segment)
    direction, label = (("parallel", "平行") if angle <= 15 else
                        ("perpendicular", "垂直，应力方向较优") if angle >= 75 else ("oblique", "斜向"))
    return {"direction": direction, "angle_deg": angle, "segment_mm": list(segment.coords),
            "text": f"{angle:.1f}° {label}"}


def track_hit(board, track):
    center = LineString([track["start"], track["end"]]).centroid
    return witness(board.lines[track["record"]].anchor(center), distance=track["width_mm"], label="线宽")


def scan(pcb, *, design=None, plan=None, figures_dir=None, render_overview=False, sources=()):
    """Return evidence keyed by report ID. Full CAD primitives stay local to this scan."""
    pcb = Path(pcb)
    plan = {} if plan is None else plan
    cuts = validate_plan(plan)
    original = source(pcb)
    board = BoardData(pcb, design, original["sha256"])
    report = Report(board, plan, cuts)
    report.board_checks()
    report.layout()
    report.power()
    scan_emi(report)
    report.dfm(render_overview)
    if source(pcb) != original:
        raise ValueError("取证过程中原档发生变化，需重新取证")
    figures = []
    if figures_dir is not None:
        from pcb_drawing_images import build_figures

        figures = build_figures(figures_dir, report.rows, report.witnesses, outline=board.outline,
                                copper=board.copper + board.bodies, openings=board.drawing_openings(),
                                placements=board.parts,
                                overview=render_overview, texts=board.texts, cuts=cuts)
    elif render_overview:
        raise ValueError("render_overview 需要图片目录")
    rows, info = report.rows, report.board_summary
    review = {
        "scope": "原生 CAD 名义几何初筛，坐标单位 mm。启发式候选、制造条件和视觉事项须对照同版原图复核。",
        "sources": [f"{pcb.name} · SHA-256 {original['sha256']}", *sources],
        "boardSummary": (f"{info['width_mm']:.4f} × {info['height_mm']:.4f} mm · "
                         f"{info['copper_layer_count']} 铜层 · NPTH {info['npth']} · "
                         f"板切口 {info['cutouts']} · 槽孔 {info['slotted_drills']} · "
                         f"安装孔候选 {info['mounting_holes']} · 越界 {len(info['outside_outline'])}"),
        "rows": rows, "figures": figures}
    summary = {"rows": len(rows), "decisions": dict(Counter(r["decision"] for r in rows)),
               "categories": dict(Counter(r["category"] for r in rows)), "warnings": len(board.warnings),
               "inline_images": sum("rowId" in f for f in figures), "overview_images": sum(
                   bool(f.get("appendix")) for f in figures)}
    return {"schema_version": 1, "source": original, "plan": plan, "summary": summary, "boardSummary": info,
            "warnings": board.warnings, "measurements": report.details, "witnesses": report.witnesses,
            "pcbReview": review}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pcb", required=True, type=Path)
    parser.add_argument("--design", type=Path, help="read-altium.py 生成的同版证据")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--figures-dir", type=Path, help="默认在输出旁创建 <stem>-figures")
    parser.add_argument("--render-overview", action="store_true")
    parser.add_argument("--review-out", type=Path, help="可直接构建独立工作簿的 pcbReview 片段")
    parser.add_argument("--summary-out", type=Path, help="仅含计数的紧凑摘要")
    parser.add_argument("--no-figures", action="store_true", help="仅量测，不生成定位图")
    args = parser.parse_args(argv)
    if args.no_figures and (args.figures_dir or args.render_overview):
        parser.error("--no-figures 与图片参数冲突")
    try:
        inputs = [p for p in (args.pcb, args.design, args.plan) if p]
        outputs = [p for p in (args.out, args.review_out, args.summary_out) if p]
        if len({p.resolve() for p in inputs + outputs}) != len(inputs + outputs):
            raise ValueError("各输入和输出需要独立路径")
        for output in outputs:
            if output.exists() or output.is_symlink():
                raise ValueError(f"请使用新输出路径 {output}")
        directory = None if args.no_figures else args.figures_dir or args.out.with_name(args.out.stem + "-figures")

        def read(path):
            return json.loads(path.read_text(encoding="utf-8-sig")) if path else None

        design, plan = read(args.design), read(args.plan)
        if args.design and design is None or args.plan and plan is None:
            raise ValueError("design 与 plan 需要 JSON 对象")
        result = scan(args.pcb, design=design, plan=plan, figures_dir=directory,
                      render_overview=args.render_overview, sources=[p.name for p in inputs[1:]])
        write_json(args.out, result, inputs)
        if args.review_out:
            write_json(args.review_out, {"pcbReview": result["pcbReview"]}, inputs)
        if args.summary_out:
            write_json(args.summary_out, result["summary"], inputs)
        if sys.stdout is not None:
            print(json.dumps(result["summary"], ensure_ascii=False, separators=(",", ":")))
    except (OSError, ValueError, KeyError, struct.error, shapely.GEOSException) as exc:
        parser.exit(2, f"PCB 图纸评审失败。{exc}\n")


if __name__ == "__main__":
    main()
