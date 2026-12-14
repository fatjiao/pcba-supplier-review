"""Loop, inner-layer, isolation projection and EMI checks for the drawing report."""

from collections import defaultdict
import re

from shapely import get_parts, union_all
from shapely.geometry import Point
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from pcb_geometry import outline_polygon, point_coordinates
from pcb_process_evidence import measure
from pcb_process_geometry import INNER_SIGNALS
from pcb_drawing_native import gap, part_anchor, ref_of, selected_nets, selected_parts, witness


EMI = "关键环路与EMI"
SENSITIVE_RE = re.compile(r"XTAL|XIN|XOUT|OSC|CLK|CLOCK|FB|FEEDBACK|NTC|SENSE|ISEN|SHUNT|(?:^|_)CS\d*(?:_|$)", re.I)
SWITCH_RE = re.compile(r"HV|VBUS|HIGH.?VOLT|DRAIN|MAINS|SWITCH|AC[_+-]?[LN]|(?:^|_)(?:SW|LX|L|N|PHASE)\d*(?:_|$)", re.I)


def loops(report):
    board = report.board
    plans = report.plan.get("loops", [])
    if not plans:
        report.add(EMI, "loop-area", "关键环路投影面积", "全板", "按已确认的同一外层闭合直线序列量测",
                   "未指定去程、回流路径。", "待确认", "核对原理图并在 plan.loops 指定 Tracks6 顺序与依据")
    for i, spec in enumerate(plans):
        label = spec.get("id", f"环路 {i+1}")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("loops.id 需要非空字符串")
        result = measure(dict(spec, kind="loop-area"), board.tracks)
        area, points = result["projected_area_mm2"], result["loop_points_mm"]
        records = spec["track_records"]
        a, b = [board.lines[records[j]].anchor(Point(points[j])) for j in (0, len(records) // 2)]
        hit = witness(a, b, label=f"{area:.4f} mm²")
        hit["path_xy_mm"] = points
        limit = spec.get("max_area_mm2")
        rule = f"投影面积 ≤{limit:g} mm²" if limit else "需给定面积上限并确认回流路径"
        decision = ("NG" if area > limit else "OK") if limit else "待确认"
        report.add(EMI, "loop-area", "关键环路投影面积", label, rule,
                   f"{len(records)} 段外层直线闭合，投影面积 {area:.4f} mm²。", decision,
                   f"核对开关电流回流路径并缩小包围面积 · {spec['evidence']}", hit=hit, data=result)


def inner_layers(report):
    inner = report.board.inner
    two = inner["status"] == "not_applicable_2_layer"
    if not inner["layers"]:
        report.add(EMI, "inner-layer-clearance", "内层异网铜距", "全板", "核验铜层链和内层投影",
                   "双面板无内层，not_applicable_2_layer。" if two else "未能确认叠构及内层覆盖。",
                   "NC" if two else "待确认", "核对叠构 · Board6[0]", data=inner)
    for layer in inner["layers"]:
        record = dict(layer)
        for key in ("clearance_witness", "antipad_witness", "unassigned_net_candidate",
                    "unassigned_net_antipad_candidate"):
            if layer.get(key):
                name = INNER_SIGNALS[layer["id"]]
                record[key] = {**layer[key], **{k: dict(layer[key][k], layer=name) for k in ("contact", "copper")}}
        data = {"status": inner["status"], "layer_count_detected": inner["layer_count_detected"],
                "diagnostics": inner["diagnostics"], "layer": record,
                "min_clearance_mm": record["min_clearance_mm"], "min_antipad_clearance_mm": record["min_antipad_clearance_mm"]}
        best = record.get("clearance_witness")
        unknown = record.get("unassigned_net_candidate")
        nominal = record.get("rule_nominal_antipad_mm")
        if best:
            finding = f"镀孔接触投影至异网铜最短 {best['distance_mm']:.4f} mm。"
            if record["min_antipad_clearance_mm"] is not None:
                finding += f"反焊盘最短 {record['min_antipad_clearance_mm']:.4f} mm。"
        elif nominal is not None:
            finding = f"负片平面仅有规则参考值 {nominal:.4f} mm，实际反焊盘待核。"
        else:
            finding = "缺可比的异网铜或实际平面图形。"
        if unknown:
            finding += f"未分配网络候选最短 {unknown['distance_mm']:.4f} mm。"
        chosen = best or unknown
        hit = witness(chosen["contact"], chosen["copper"], chosen["distance_mm"]) if chosen else None
        action = "核对层序、制造图和间距规则 · Board6[0]"
        if nominal is not None:
            action += f" · Rules6[{record['rule']['index']}]"
        report.add(EMI, "inner-layer-clearance", "内层异网铜距", record["name"],
                   "异网不得接触，间距及反焊盘按同版制造规则复核", finding,
                   "NG" if best and best["distance_mm"] == 0 else "待确认",
                   action, hit=hit, data=data)


def isolator(ref, hints):
    return (re.fullmatch(r"(?:PC|OC|OP|ISO|CY|YC|T|XFMR)\d+[A-Z]*", ref, re.I)
            or re.search(r"OPTO|PHOTO.?COUPLER|ISOLATOR|TRANSFORMER|Y[12]?[-_ ]?CAP|光耦|变压器|Y电容", hints, re.I))


def isolation_zones(report):
    board = report.board
    for part in selected_parts(board, report.plan, "isolation_refs", isolator):
        owner = part["index"]
        pads = board.pads[owner]
        bodies = [obj for obj in board.parts_by_id[owner] if obj.stream == "ComponentBodies6"]
        if bodies:
            zone = union_all([obj.polygon for obj in bodies])
            source = "本体投影"
        elif len({obj.index for obj in pads}) >= 2:
            zone = union_all([obj.polygon for obj in pads]).convex_hull
            source = "焊盘凸包估计"
        else:
            anchor = part_anchor(part)
            report.add(EMI, "isolation_crossing", "隔离件下方走线与浮铜", ref_of(part), "核对隔离窗口",
                       "缺本体投影且焊盘不足，无法构造检查范围。", "待确认",
                       "按实际隔离窗口补充 plan.isolation_bands",
                       hit=witness(anchor) if anchor["xy_mm"] else None, data={"component": anchor})
            continue
        yield ref_of(part), zone, {obj.net for obj in pads if obj.net}, source, {
            **part_anchor(part),
            "projection_records": [[obj.stream, obj.index] for obj in (bodies or pads)]}
    for i, spec in enumerate(report.plan.get("isolation_bands", [])):
        allowed = set(spec.get("allowed_nets", []))
        if allowed - board.nets:
            raise ValueError(f"isolation_bands.allowed_nets 未匹配网络 {sorted(allowed - board.nets)}")
        zone = outline_polygon(spec["xy_mm"], "isolation_bands.xy_mm")
        if not zone.intersection(board.outline).area:
            raise ValueError("isolation_bands 未覆盖板内有效面积")
        yield spec["id"], zone, allowed, spec["evidence"], {"stream": "plan.isolation_bands", "index": i,
                                                           "ref": spec["id"], "xy_mm": spec["xy_mm"]}


def isolation(report):
    copper = report.board.copper
    tree = STRtree([obj.polygon for obj in copper])
    conductors = {"Tracks6", "Arcs6", "Regions6", "Fills6"}
    has_copper = any(obj.stream in conductors for obj in copper)
    zones = list(isolation_zones(report))
    if not zones and not any(d["kind"] == "isolation_crossing" for d in report.details.values()):
        report.add(EMI, "isolation_crossing", "隔离带走线与浮铜", "全板", "按隔离件或计划指定区域筛查",
                   "无可用隔离窗口。", "待确认", "核对隔离件清单及 plan.isolation_bands · Components6")
    for name, zone, allowed, source, anchor in zones:
        rule = "筛查隔离投影内非所属网络走线、铺铜及未分配铜"
        # A route may consist of dozens of tracks and copper fragments. Group
        # within this projection and layer only. Unassigned objects need their
        # own contact checks and cannot be assumed to share a net.
        groups = defaultdict(list)
        data = {"projection": anchor, "projection_source": source, "allowed_nets": sorted(allowed)}
        for i in sorted(tree.query(zone, predicate="intersects")):
            obj = copper[i]
            if obj.stream not in conductors or obj.net in allowed:
                continue
            overlap = obj.polygon.intersection(zone)
            if overlap.area <= 0:
                continue
            groups[obj.layer, obj.net or int(i)].append((obj, overlap))
        for members in groups.values():
            # Preserve every original record and both endpoints. Show the
            # largest intersection in the local image, not an arbitrary join.
            records = []
            for obj, overlap in members:
                p = overlap.representative_point()
                q = nearest_points(p, zone.boundary)[1]
                boundary = {k: anchor[k] for k in ("stream", "index", "ref")}
                boundary.update(xy_mm=point_coordinates(q), layer=obj.layer)
                records.append({"a": obj.anchor(p), "b": boundary, "overlap_mm2": overlap.area})
            representative = max(records, key=lambda record: record["overlap_mm2"])
            obj = members[0][0]
            area = (union_all([polygon for _, polygon in members]).area
                    if len(members) > 1 else representative["overlap_mm2"])
            # A missing net assignment alone cannot prove a floating conductor.
            contacts = sorted({copper[j].net for j in tree.query(obj.polygon, predicate="intersects")
                               if copper[j].layer == obj.layer and copper[j].net}) if not obj.net else []
            floating = not obj.net and not contacts
            label = "非所属网铜" if obj.net else "浮铜候选" if floating else "未分配铜与有网铜相接"
            prefix = "所示图元 " if len(members) > 1 else ""
            hit = witness(representative["a"], representative["b"],
                          label=f"{prefix}{representative['overlap_mm2']:.5f} mm²")
            # Retain only the nearby edges for the inline picture, using the same XY frame as the copper.
            local = zone.boundary.intersection(Point(hit["b"]["xy_mm"]).buffer(4))
            hit["projection_edges_mm"] = [list(edge.coords) for edge in get_parts(local)
                                          if edge.geom_type in ("LineString", "LinearRing") and not edge.is_empty]
            finding = (f"{label} {len(members)} 个图元，投影交叠并集 {area:.5f} mm²，图示最大单项。"
                       if len(members) > 1 else f"{label}，投影交叠 {area:.5f} mm²。")
            report.add(EMI, "isolation_crossing", "隔离带走线与浮铜", f"{name} / {obj.net or '未分配'}", rule,
                       finding, "关注" if obj.net else "待确认",
                       f"确认隔离边界和实际连通性，必要时移线或清铜 · {source}", hit=hit,
                       data={**data, "net": obj.net, "floating_candidate": floating,
                             "touching_nets": contacts, "overlap_mm2": area, "records": records})
        if not groups:
            report.add(EMI, "isolation_crossing", "隔离带走线与浮铜", name, rule,
                       f"检查投影 {zone.area:.4f} mm²，未见额外走线或面铜。" if has_copper else "全板缺可读走线或面铜。",
                       "OK" if has_copper else "待确认",
                       f"复核实际制造图 · {source} · {anchor['stream']}[{anchor['index']}]",
                       hit=witness({"layer": "top", **anchor, "xy_mm": point_coordinates(zone.representative_point())})
                       if not has_copper else None, data=data)


def sensitive(report):
    board, plan = report.board, report.plan
    signals = selected_nets(board, plan, "sensitive_nets", SENSITIVE_RE)
    switches = selected_nets(board, plan, "switch_nets", SWITCH_RE)
    limit = plan.get("sensitive_clearance_mm", 1.0)
    rule = f"同层异网接触告警，铜距 <{limit:g} mm 关注，仅作 EMI 初筛"
    if not signals or not switches:
        report.add(EMI, "sensitive_clearance", "敏感网与开关节点间距", "全板", rule,
                   f"敏感网 {len(signals)}，高压或开关网 {len(switches)}，缺可比组合。",
                   "待确认", "核对网络映射 · Nets6")
        return
    inputs, targets = defaultdict(list), defaultdict(list)
    for obj in board.copper:
        if obj.net in signals:
            inputs[obj.net].append(obj)
        if obj.net in switches:
            targets[obj.layer].append(obj)
    trees = {layer: STRtree([obj.polygon for obj in items]) for layer, items in targets.items()}
    for net in sorted(signals):
        best = None
        # A name can match both heuristics. Never measure a net against itself.
        indices = trees if net not in switches else {
            layer: STRtree([obj.polygon if obj.net != net else None for obj in items])
            for layer, items in targets.items()}
        for obj in inputs[net]:
            tree = indices.get(obj.layer)
            if tree is None or not len(tree):
                continue
            nearest, distances = tree.query_nearest(obj.polygon, return_distance=True)
            distance = float(distances[0])
            if best is None or distance < best[0]:
                best = distance, obj, targets[obj.layer][int(min(nearest))]
        if not best:
            report.add(EMI, "sensitive_clearance", "敏感网与开关节点间距", net, rule,
                       "缺同层异网可比铜。", "待确认", "复核跨层耦合、平面及网络映射 · Nets6",
                       data={"sensitive_net": net})
            continue
        distance, first, second = best
        report.add(EMI, "sensitive_clearance", "敏感网与开关节点间距", f"{net} / {second.net}", rule,
                   f"同层最小铜距 {distance:.4f} mm。", "NG" if distance == 0 else "关注" if distance < limit else "OK",
                   "核对耦合、回流及隔离要求", hit=gap(first, second),
                   data={"sensitive_net": net, "switch_net": second.net, "distance_mm": distance, "limit_mm": limit})


def scan_emi(report):
    loops(report)
    inner_layers(report)
    isolation(report)
    sensitive(report)
