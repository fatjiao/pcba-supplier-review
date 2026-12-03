"""Compare SCH and PCB connectivity, enrich Sheet3, or estimate safety domains."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from runpy import run_path


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def key(value):
    return str(value or "").strip().casefold()


def component_lookup(pcb):
    by_ref = defaultdict(list)
    by_source = defaultdict(list)
    for item in pcb["components"]:
        for ref in {key(item.get(field)) for field in ("source_ref", "physical_ref", "component_designator")} - {""}:
            by_ref[ref].append(item)
        if key(item.get("source_ref")):
            by_source[key(item["source_ref"])].append(item)
    return by_ref, by_source


def enrich(row, by_ref, schematic_package):
    ref = key(row.get("ref"))
    if not ref:
        return row
    candidates = by_ref.get(ref, [])
    if not candidates:
        return {**row, "threeWayStatus": "未在当前 PCB 位号证据找到"}
    locations = "; ".join(f"Components6 #{part['index']} @{part['offset']}" for part in candidates)
    matches = {"pcbEvidence": locations}
    for column, field in (("pcbPackage", "pattern"), ("pcbPhysicalRef", "physical_ref"), ("pcbLogicalRef", "source_ref")):
        matches[column] = " / ".join(dict.fromkeys(str(item[field]) for item in candidates if item.get(field)))
    if len(candidates) != 1:
        state = "多个 PCB 器件竞争同一位号"
    else:
        part = candidates[0]
        physical, logical = key(part.get("physical_ref")), key(part.get("source_ref"))
        if not physical or not logical:
            state = "PCB 实体或源位号缺证据"
        elif physical != logical:
            state = "PCB 实体与源位号不同"
        elif schematic_package and part.get("pattern") and key(schematic_package) != key(part["pattern"]):
            state = "SCH 生效封装与 PCB 原名不同，需核对别名"
        else:
            state = "PCB 位号匹配"
    if row.get("status"):
        state += f"｜图表：{row['status']}"
    return {**row, **matches, "threeWayStatus": state}


def compiled_net_terminals(compiled, pcb):
    pcb_sha256 = pcb.get("source", {}).get("sha256")
    if not pcb_sha256 or compiled.get("pcb_sha256") != pcb_sha256 or not compiled.get("publication_evidence"):
        raise ValueError("编译网表必须记录已核对的同版发布依据和 PCB 原件 SHA-256。")
    expected = {}
    assigned = {}
    for net in compiled["nets"]:
        name = net["name"]
        if not isinstance(name, str) or not name.strip() or name in expected:
            raise ValueError("编译网表网络名须非空且唯一。")
        terminals = {(key(pin["ref"]), key(pin["pin"])) for pin in net["pins"]}
        if not terminals or any(not all(terminal) or terminal in assigned for terminal in terminals):
            raise ValueError(f"网络 {name} 缺端点或端点重复归网。")
        expected[name] = terminals
        assigned.update(dict.fromkeys(terminals, name))
    return expected, assigned


def compiled_comparison(compiled, pcb, by_source):
    expected, assigned = compiled_net_terminals(compiled, pcb)

    by_owner = {item["index"]: item for item in pcb["components"]}
    actual = defaultdict(list)
    for pad in pcb["pads"]:
        part = by_owner.get(pad["owner_index"])
        if part and pad.get("pad"):
            actual[(key(part.get("source_ref")), key(pad["pad"]))].append(pad)
    mapped = {}
    unresolved = {}
    for terminal in assigned:
        owners = by_source.get(terminal[0], [])
        pads = actual.get(terminal, [])
        numbers = {pad.get("net_index") for pad in pads}
        reason = None
        if len(owners) != 1:
            reason = "源位号缺失或重复"
        elif not pads:
            reason = "缺少对应焊盘"
        elif len(numbers) != 1:
            reason = "同一端点有多种网络属性"
        elif None in numbers:
            reason = "对应焊盘没有网络属性"
        if reason:
            unresolved[terminal] = {"ref": terminal[0].upper(), "pin": terminal[1], "reason": reason,
                                    "pads": [pad["index"] for pad in pads]}
        else:
            mapped[terminal] = next(iter(numbers))

    shared = defaultdict(set)
    for terminal, number in mapped.items():
        shared[number].add(assigned[terminal])
    results = []
    for name, terminals in expected.items():
        nets = sorted({mapped[pin] for pin in terminals if pin in mapped})
        unverified = [unresolved[pin] for pin in sorted(terminals) if pin in unresolved]
        merged = sorted({other for number in nets for other in shared[number]} - {name})
        results.append({"schematic_net": name, "expected_terminals": len(terminals), "pcb_net_indices": nets,
                        "missing_or_ambiguous": unverified, "split_across_pcb_nets": len(nets) > 1,
                        "shared_with_other_schematic_nets": merged,
                        "pin_group_matches": not unverified and len(nets) == 1 and not merged})
    return {"publication_evidence": compiled["publication_evidence"], "nets": results,
            "scope": "比较提交网表中的引脚端点分组。焊盘网络属性不包含铜连通、DRC 或未提交网络。"}


def terminal_key(ref, pin):
    return key(ref), key(str(pin) if pin is not None else None)


def native_schematic_nets(sheets):
    nets = {}
    pins = defaultdict(list)
    mechanical = {}
    conflict_count = unsettled_count = no_erc_count = 0
    for page, sheet in enumerate(sheets, 1):
        page_fields = {"sheet": page, "source": sheet.get("source")}
        mechanical_refs = {key(part["ref"]) for part in sheet["components"] if part.get("component_kind") == "2"}
        # A mixed-kind duplicated reference needs record-level attribution.
        mechanical_refs.difference_update(key(part["ref"]) for part in sheet["components"] if part.get("component_kind") != "2")
        mechanical_records = set()
        for part in sheet["components"]:
            if part.get("component_kind") == "2":
                for pin in part["pins"]:
                    mechanical_records.add(pin["record"])
                    mechanical[page, pin["record"]] = {**page_fields, **pin}

        def is_mechanical(pin):
            return (pin.get("is_mechanical") or pin.get("component_kind") == "2"
                    or pin.get("record") in mechanical_records
                    or key(pin["ref"]) in mechanical_refs)

        branches = {branch["branch_id"]: branch for branch in sheet["branches"]}
        single_terminals = {pin["record"]: branch["branch_id"] for branch in branches.values()
                            if branch["single_terminal_candidate"] for pin in branch["terminals"]}
        conflict_count += sum(branch["label_conflict"] for branch in branches.values())
        for net in sheet["nets"]:
            explicit_names = set(net["label_names"]) | set(net["power_names"])
            name = next(iter(explicit_names)) if len(explicit_names) == 1 and not net["label_conflict"] else None
            group = ("name", name) if name else (page, net["net_id"])
            terminals = defaultdict(list)
            for pin in net["terminals"]:
                if is_mechanical(pin):
                    mechanical.setdefault((page, pin["record"]), {**page_fields, **pin})
                    continue
                endpoint = terminal_key(pin["ref"], pin["pin"])
                if not all(endpoint):
                    continue
                branch = single_terminals.get(pin["record"])
                state = "single_terminal_candidate" if branch is not None else "network_terminal"
                evidence = {**page_fields, **pin, "state": state, "schematic_net": net["name"],
                            "branch_ids": [branch] if branch is not None else net["branch_ids"]}
                pins[endpoint].append(evidence)
                terminals[endpoint].append(evidence)
            if terminals:
                entry = nets.setdefault(group, {"name": net["name"], "explicit_name": name, "terminals": defaultdict(list),
                                                "sheets": [], "label_conflict": net["label_conflict"]})
                entry["sheets"].append({**page_fields, "net_id": net["net_id"], "branch_ids": net["branch_ids"]})
                for endpoint, locations in terminals.items():
                    entry["terminals"][endpoint].extend(locations)
        for field in ("unsettled_pins", "no_erc_pins"):
            for pin in sheet[field]:
                if is_mechanical(pin):
                    mechanical.setdefault((page, pin["record"]), {**page_fields, **pin})
                    continue
                evidence = {**page_fields, **pin, "state": "no_erc" if field == "no_erc_pins" else pin["state"]}
                pins[terminal_key(pin["ref"], pin["pin"])].append(evidence)
                unsettled_count += field == "unsettled_pins"
                no_erc_count += field == "no_erc_pins"
    counts = {"sch_label_conflict_branches": conflict_count, "sch_electrical_unsettled_pins": unsettled_count,
              "sch_no_erc_pins": no_erc_count}
    return list(nets.values()), pins, list(mechanical.values()), counts


def native_pcb_pads(pcb, sch_pins, mechanical):
    by_owner = {part["index"]: part for part in pcb["components"]}
    names = {net["index"]: net.get("name") for net in pcb.get("nets", [])}
    mechanical_refs = {key(pin["ref"]) for pin in mechanical} - {ref for ref, _ in sch_pins}
    source_pads, physical_pads = defaultdict(list), defaultdict(list)
    groups = defaultdict(lambda: defaultdict(list))
    unowned_netted_pads = 0
    for pad in pcb["pads"]:
        part = by_owner.get(pad["owner_index"])
        number = pad["net_index"]
        if part is None:
            unowned_netted_pads += number is not None
            continue
        source, physical = part.get("source_ref"), part.get("physical_ref")
        logical_pin = terminal_key(source, pad["pad"])
        physical_pin = terminal_key(physical, pad["pad"])
        names.setdefault(number, pad.get("net"))
        location = {"pad_index": pad["index"], "pad_offset": pad.get("offset"), "xy_mm": pad.get("xy_mm"),
                    "component_index": pad["owner_index"], "component_offset": part.get("offset"),
                    "source_ref": source, "physical_ref": physical, "pin": pad["pad"],
                    "pcb_net_index": number, "pcb_net_name": names[number]}
        if all(logical_pin):
            source_pads[logical_pin].append(location)
        if all(physical_pin):
            physical_pads[physical_pin].append(location)
        refs = {logical_pin[0], physical_pin[0]} - {""}
        if number is not None and not (refs and refs <= mechanical_refs):
            # Keep component pads without a usable source endpoint visible as individual extra pads.
            endpoint = logical_pin if all(logical_pin) else ("", str(pad["index"]))
            groups[number][endpoint].append(location)
    return names, groups, source_pads, physical_pads, unowned_netted_pads


def pin_swap_candidates(nets, names, physical_pads, physical_ref_counts):
    by_ref = defaultdict(list)
    for index, net in enumerate(nets):
        for endpoint, locations in net["terminals"].items():
            ref, pin = endpoint
            pads = physical_pads.get(endpoint, [])
            actual = {pad["pcb_net_index"] for pad in pads}
            if physical_ref_counts[ref] != 1 or len(actual) != 1 or None in actual:
                continue
            # Establish the target without using either pad of the component under review.
            peers = {pad["pcb_net_index"] for peer in net["terminals"] if peer[0] != ref
                     for pad in physical_pads.get(peer, []) if pad["pcb_net_index"] is not None}
            if len(peers) != 1 and net["explicit_name"]:
                peers = {number for number in peers if key(names[number]) == key(net["explicit_name"])}
            if len(peers) != 1 or peers == actual:
                continue
            target = next(iter(peers))
            by_ref[ref].append((index, pin, target, next(iter(actual)), locations, pads))

    swaps = defaultdict(list)
    for candidates in by_ref.values():
        for index, pin, target, actual, locations, pads in candidates:
            reverse = [item for item in candidates if item[1] != pin and item[2:4] == (actual, target)]
            if len(reverse) != 1 or sum(item[2:4] == (target, actual) for item in candidates) != 1:
                continue
            other, other_pin, _, _, other_locations, other_pads = reverse[0]
            if (index, pin) < (other, other_pin):
                clue = {"type": "physical_pin_swap_candidate", "physical_ref": pads[0]["physical_ref"],
                        "schematic_pins": [*locations, *other_locations], "pcb_pads": [*pads, *other_pads],
                        "diagnostic_hint": "按实体位号定位，两脚的焊盘网络与其他端点锚定的 SCH 网络成对互换。"}
                swaps[index].append(clue)
                swaps[other].append(clue)
    return swaps


def extra_pin_evidence(locs, sch_pins, duplicate_refs, conflict_owners):
    matches = {}
    for field in ("source_ref", "physical_ref"):
        for pad in locs:
            endpoint = terminal_key(pad[field], pad["pin"])
            if all(endpoint):
                for pin in sch_pins.get(endpoint, []):
                    matches.setdefault((pin["sheet"], pin["record"]), {**pin, "matched_by": []})
                    matched_by = matches[(pin["sheet"], pin["record"])]["matched_by"]
                    if field not in matched_by:
                        matched_by.append(field)
    locations = list(matches.values())
    states = {pin["state"] for pin in locations}
    hints = []
    if "single_terminal_candidate" in states:
        hints.append("SCH 无标签单端支路落入 PCB 实网，复核漏贴标签或断线。")
    if "no_erc" in states:
        hints.append("SCH 引脚带有效 No ERC，复核 PCB 连网是否符合设计意图。")
    if states & {"no_wire", "unlocated", "crossing"}:
        hints.append("SCH 引脚归网未定，按页、记录及坐标复核。")
    if any(key(pad["source_ref"]) in duplicate_refs or pad["component_index"] in conflict_owners for pad in locs):
        hints.append("PCB 源位号存在冲突，交叉核对实体位号和源位号。")
    if any(pad["physical_ref"] and key(pad["source_ref"]) != key(pad["physical_ref"]) for pad in locs):
        hints.append("PCB 实体位号与源位号不同。")
    if not hints:
        hints.append("端点在另一 SCH 网络。" if locations else "当前 SCH 引脚证据无对应端点。")
    return {"ref": locs[0]["source_ref"], "pin": locs[0]["pin"], "pcb_pads": locs,
            "schematic_locations": locations, "diagnostic_hint": " ".join(hints)}


def schematic_pcb_comparison(sheets, pcb, by_source):
    nets, sch_pins, mechanical, counts = native_schematic_nets(sheets)
    names, groups, source_pads, physical_pads, unowned_netted_pads = native_pcb_pads(pcb, sch_pins, mechanical)
    physical_refs = Counter(key(part.get("physical_ref")) for part in pcb["components"])
    swaps = pin_swap_candidates(nets, names, physical_pads, physical_refs)
    duplicates = {ref for ref, parts in by_source.items() if len(parts) > 1}
    conflict_owners = {owner for group in pcb["conflicts"].get("source_designator_duplicates", [])
                       for owner in group["component_indices"]}
    mechanical_only = [pin for pin in mechanical if not any(
        terminal_key(pin["ref"], pin["pin"]) in pads for pads in (source_pads, physical_pads))]

    nets_by_terminal = defaultdict(set)
    for number, terminals in groups.items():
        for endpoint in terminals:
            nets_by_terminal[endpoint].add(number)
    overlaps = [Counter(number for endpoint in net["terminals"] for number in nets_by_terminal[endpoint]) for net in nets]
    sch_by_pcb = defaultdict(list)
    for index, overlap in enumerate(overlaps):
        for number in overlap:
            sch_by_pcb[number].append(index)

    def pcb_net(number):
        return {"pcb_net_name": names[number], "pcb_net_index": number, "pcb_total_count": len(groups[number])}

    def net_ref(index):
        return {"schematic_net": nets[index]["name"], "schematic_net_index": index,
                "sheets": [page["sheet"] for page in nets[index]["sheets"]]}

    def extra(number, endpoint):
        return extra_pin_evidence(groups[number][endpoint], sch_pins, duplicates, conflict_owners)

    results = []
    for index, (net, overlap) in enumerate(zip(nets, overlaps)):
        expected = net["terminals"]
        matched = sorted(overlap)
        missing = []
        physical_notes = list(swaps[index])
        for endpoint, locations in sorted(expected.items()):
            source = source_pads.get(endpoint, [])
            physical = physical_pads.get(endpoint, [])
            if not nets_by_terminal[endpoint]:
                missing.append({"ref": locations[0]["ref"], "pin": locations[0]["pin"], "schematic_locations": locations,
                                "pcb_pads": source, "physical_ref_pads": physical,
                                "reason": "source_pad_without_net" if source else "no_source_pad"})
            renamed = [pad for pad in physical if key(pad["source_ref"]) != endpoint[0]]
            if renamed:
                physical_notes.append({"type": "physical_ref_differs_from_source", "schematic_pins": locations,
                                       "pcb_pads": renamed, "diagnostic_hint": "实体位号及脚号命中，源位号指向其他器件或缺失。"})
        extras = [extra(number, endpoint) for number in matched for endpoint in sorted(groups[number].keys() - expected.keys())]
        merged = sorted({other for number in matched for other in sch_by_pcb[number]} - {index})
        ambiguous = sorted({endpoint[0] for endpoint in expected
                            if endpoint[0] in duplicates or any(pad["component_index"] in conflict_owners
                                                               for pad in source_pads[endpoint])})
        same_name = bool(len(matched) == 1 and net["explicit_name"] and
                         key(net["explicit_name"]) == key(names[matched[0]]))
        bijective = (len(matched) == 1 and not (missing or extras or merged or ambiguous or net["label_conflict"]))
        alias = bool(bijective and net["explicit_name"] and key(names[matched[0]]) and not same_name)
        if bijective:
            status = "alias_match" if alias else "exact_match"
        elif not matched:
            status = "missing_on_pcb"
        elif len(matched) > 1:
            status = "split"
        elif merged:
            status = "merged"
        elif extras and not (missing or ambiguous or net["label_conflict"]):
            status = "extra_on_pcb"
        else:
            status = "mismatch"
        results.append({**net_ref(index), "status": status, "sheet_nets": net["sheets"],
                        "sch_label_conflict": net["label_conflict"], "expected_terminals": len(expected),
                        "expected_terminal_locations": [pin for locations in expected.values() for pin in locations],
                        "matched_pcb_nets": [{**pcb_net(number), "overlap_count": overlap[number]} for number in matched],
                        "missing_electrical_pins": missing, "extra_pcb_pins": extras,
                        "split_across_pcb_nets": len(matched) > 1, "merged_with_other_sch_nets": [net_ref(i) for i in merged],
                        "ambiguous_source_refs": ambiguous, "net_name_alias": alias, "same_net_name": same_name,
                        "physical_ref_note": physical_notes})

    pcb_only = [{**pcb_net(number), "status": "extra_on_pcb",
                 "extra_pcb_pins": [extra(number, endpoint) for endpoint in sorted(groups[number])]}
                for number in sorted(groups.keys() - sch_by_pcb.keys())]
    statuses = Counter(row["status"] for row in results)
    mismatch = len(results) - statuses["exact_match"] - statuses["alias_match"]
    needs_review = (mismatch or pcb_only or counts["sch_label_conflict_branches"] or counts["sch_electrical_unsettled_pins"]
                    or any(row["physical_ref_note"] for row in results))
    scope = ("原生 SCH 图页几何与 PCB Pads6 焊盘网络属性的端点集合核对，主判定使用 source_ref，"
             "physical_ref 仅供定位。缺失指 SCH 网络端点无按源位号归网的焊盘，额外端点按全部命中 PCB 网络列出。"
             "无有效器件归属的带网自由焊盘单独计数。"
             "正式编译、层次端口、总线、隐藏引脚、项目变体、铜连通和 DRC 需独立取证。")
    if len(sheets) > 1:
        scope += f"共 {len(sheets)} 页，仅按明确且无冲突的同文网络标签或电源口聚合，匿名支路与端口留在原页。"
    else:
        scope += "单页内沿用网络标签及电源口的图页归网结果。"
    summary = {**counts, "total_sch_nets": len(results), "exact_match_nets": statuses["exact_match"],
               "alias_match_nets": statuses["alias_match"], "mismatch_nets": mismatch,
               "split_nets": sum(row["split_across_pcb_nets"] for row in results),
               "merged_nets": sum(bool(row["merged_with_other_sch_nets"]) for row in results),
               "nets_with_extra_pcb_pins": sum(bool(row["extra_pcb_pins"]) for row in results),
               "missing_electrical_pins": sum(len(row["missing_electrical_pins"]) for row in results),
               "mechanical_sch_only_pins": len(mechanical_only), "pcb_only_nets": len(pcb_only),
               "unowned_netted_pads_count": unowned_netted_pads,
               "status": "insufficient_schematic_evidence" if not results else "needs_review" if needs_review else "matched",
               "scope": scope}
    return {"summary": summary, "net_comparisons": results, "pcb_only_nets": pcb_only,
            "mechanical_sch_only_terminals": mechanical_only}


def sheet3_net_diffs(native):
    by_ref = defaultdict(list)
    for row in [*native["net_comparisons"], *native["pcb_only_nets"]]:
        refs = {key(pin["ref"]) for pin in row.get("missing_electrical_pins", [])}
        refs.update(row.get("ambiguous_source_refs", []))
        if row.get("split_across_pcb_nets"):
            refs.update(key(pin["ref"]) for pin in row["expected_terminal_locations"])
        for evidence in [*row["extra_pcb_pins"], *row.get("physical_ref_note", [])]:
            refs.update(key(pin["ref"]) for pin in evidence.get("schematic_pins", []))
            for pad in evidence["pcb_pads"]:
                refs.update(key(pad[field]) for field in ("source_ref", "physical_ref"))
        link = {field: row[field] for field in ("status", "schematic_net", "schematic_net_index", "pcb_net_name",
                                                "pcb_net_index") if field in row}
        for ref in refs - {""}:
            by_ref[ref].append(link)
    return by_ref


PRIMARY_SEED = re.compile(r"(?:ACL|ACN)(?:[-_]\d+)?|L|N|HV|VBUS|DC[+-]")
SECONDARY_SEED = re.compile(r"(?:1V[258]|2V5|3V3|[359]V|(?:12|15|18|24|36|48)V)(?:CC\d*)?|VDD|VCC|GND")
OPTO_REF = re.compile(r"(?:U|PC|OC)\d+[A-Z]*")
OPTO_VALUE = re.compile(r"(?<!\d)(?:817|1019|357)(?!\d)|OPTO[-_ ]?(?:ISO|COUPLER)", re.I)
BARRIER_REFS = (("transformer", r"T\d+[A-Z]*"), ("y_capacitor", r"CY\d+[A-Z]*"),
                ("relay", r"(?:RY|K)\d+[A-Z]*"), ("x_capacitor", r"CX\d+[A-Z]*"))


def safety_graph_inputs(pcb, sheets, compiled):
    """Keep distinct PCB net indices and corroborate schematic aliases by pin membership."""
    comments = defaultdict(set)
    for sheet in sheets:
        for part in sheet["components"]:
            if part.get("comment"):
                comments[key(part["ref"])].add(part["comment"])

    def component(ref, part=None):
        part = part or {}
        values = comments[key(ref)] | {part[field] for field in ("source_comment", "source_library_reference")
                                       if part.get(field)}
        return {"ref": ref, "values": sorted(values), "pcb_component_index": part.get("index"),
                "pins_by_net": defaultdict(set)}

    aliases = defaultdict(list)
    unmapped = []
    if compiled is not None:
        expected, _ = compiled_net_terminals(compiled, pcb)
        _, by_source = component_lookup(pcb)
        nets = dict(enumerate(expected))
        parts = {}
        for net, name in nets.items():
            for ref, pin in sorted(expected[name]):
                if ref not in parts:
                    owners = by_source[ref]
                    parts[ref] = component(ref.upper(), owners[0] if len(owners) == 1 else None)
                parts[ref]["pins_by_net"][net].add(pin)
        return nets, parts, aliases, unmapped

    nets = {row["index"]: row.get("name") or f"PCB_NET_{row['index']}" for row in pcb.get("nets", [])}
    pcb_parts = {part["index"]: part for part in pcb["components"]}
    parts = {index: component(part.get("source_ref") or part.get("physical_ref")
                              or part.get("component_designator"), part) for index, part in pcb_parts.items()}
    sch_nets, sch_pins, mechanical, _ = native_schematic_nets(sheets)
    mechanical_refs = {key(pin["ref"]) for pin in mechanical} - {ref for ref, _ in sch_pins}
    _, by_source = component_lookup(pcb)
    nets_by_terminal = defaultdict(set)
    for pad in pcb["pads"]:
        net, owner = pad["net_index"], pad["owner_index"]
        if net is None:
            continue
        nets.setdefault(net, pad.get("net") or f"PCB_NET_{net}")
        if owner is None or owner not in parts or key(parts[owner]["ref"]) in mechanical_refs:
            continue
        if pad.get("pad") is not None:
            parts[owner]["pins_by_net"][net].add(str(pad["pad"]))
            source = key(pcb_parts[owner].get("source_ref"))
            if source and len(by_source[source]) == 1:
                nets_by_terminal[source, key(pad["pad"])].add(net)

    for sch_net in sch_nets:
        label = sch_net["explicit_name"]
        if not label:
            continue
        terminals = sch_net["terminals"]
        matches = [nets_by_terminal[endpoint] for endpoint in terminals]
        pcb_nets = set().union(*matches)
        evidence = {"name": label, "schematic_terminal_count": len(terminals),
                    "matched_terminal_count": sum(bool(match) for match in matches)}
        if len(pcb_nets) == 1 and all(matches):
            net = next(iter(pcb_nets))
            if key(label) != key(nets[net]):
                aliases[net].append(evidence)
        else:
            unmapped.append({**evidence, "pcb_net_indices": sorted(pcb_nets)})
    return nets, parts, aliases, unmapped


def safety_components(nets, parts, removed):
    """Connected network components after node removal from the bipartite graph."""
    members = defaultdict(list)
    for owner, part in parts.items():
        if owner not in removed:
            for net in part["pins_by_net"]:
                members[net].append(owner)
    groups = []
    net_group = {}
    visited_parts = set()
    for first in sorted(nets):
        if first in net_group:
            continue
        group = []
        group_index = len(groups)
        queue = [first]
        net_group[first] = group_index
        for net in queue:
            group.append(net)
            for owner in members[net]:
                if owner in visited_parts:
                    continue
                visited_parts.add(owner)
                for neighbor in parts[owner]["pins_by_net"]:
                    if neighbor not in net_group:
                        net_group[neighbor] = group_index
                        queue.append(neighbor)
        groups.append(sorted(group))
    return groups, net_group


def safety_seeds(names):
    seeds = []
    for name in names:
        upper = name.strip().upper()
        if PRIMARY_SEED.fullmatch(upper):
            seeds.append({"net": name, "domain": "primary", "strength": "anchor"})
        elif SECONDARY_SEED.fullmatch(upper):
            seeds.append({"net": name, "domain": "secondary", "strength": "anchor"})
        elif upper == "GND1":
            seeds.append({"net": name, "domain": "primary", "strength": "naming_hint"})
    return seeds


def safety_seed_domain(seeds):
    anchors = {seed["domain"] for seed in seeds if seed["strength"] == "anchor"}
    candidates = {seed["domain"] for seed in seeds}
    if len(anchors) > 1:
        return "unassigned", "conflicting_anchor_seeds"
    if anchors:
        return next(iter(anchors)), "anchor_overrides_naming_hint" if len(candidates) > 1 else "anchor_seeds"
    if candidates:
        return next(iter(candidates)), "naming_hint_only"
    return "unassigned", "no_seed"


def safety_barriers(nets, parts, seeds_by_net):
    cuts = {}
    possible_optos = []
    for owner, part in parts.items():
        ref = (part["ref"] or "").strip().upper()
        if len(part["pins_by_net"]) < 2:
            continue
        kind = next((kind for kind, pattern in BARRIER_REFS if re.fullmatch(pattern, ref)), None)
        if kind:
            cuts[owner] = (kind, "reference_designator")
        elif OPTO_REF.fullmatch(ref):
            if any(OPTO_VALUE.search(value) for value in part["values"]):
                cuts[owner] = ("optocoupler", "part_value_or_library")
            elif len(part["pins_by_net"]) >= 4:
                possible_optos.append(owner)

    # Evaluate candidates against the same baseline, independent of component order.
    baseline = set(cuts)
    for owner in possible_optos:
        groups, net_group = safety_components(nets, parts, baseline | {owner})
        contacts = Counter(net_group[net] for net in parts[owner]["pins_by_net"])
        sides = set()
        for group, count in contacts.items():
            if count < 2:
                continue
            group_seeds = [seed for net in groups[group] for seed in seeds_by_net[net]
                           if seed["strength"] == "anchor"]
            sides.add(safety_seed_domain(group_seeds)[0])
        if sides >= {"primary", "secondary"}:
            cuts[owner] = ("optocoupler", "articulation_between_primary_and_secondary")
    return cuts


def bridge_reason(index, group, domains, cuts_by_group, parts):
    group_nets = set(group)
    capacitors = [set(parts[owner]["pins_by_net"]) - group_nets
                  for owner, kind, neighboring in cuts_by_group[index]
                  if kind in {"x_capacitor", "y_capacitor"} and neighboring and len(parts[owner]["pins_by_net"]) == 2]
    if len(capacitors) >= 2 and len(set().union(*capacitors)) >= 2:
        return "series_safety_capacitors"
    for _, kind, neighboring in cuts_by_group[index]:
        if kind == "relay" and len(group) == 1 and {domains[other] for other in neighboring} >= {"primary", "secondary"}:
            return "relay_island_candidate"
    return None


def partition_safety_domains(pcb, *, sheets=(), compiled=None):
    """Infer safety domains from pin-to-net membership and preserve the classification evidence."""
    nets, parts, aliases, unmapped = safety_graph_inputs(pcb, sheets, compiled)
    names_by_net = {net: [name, *(alias["name"] for alias in aliases[net])] for net, name in nets.items()}
    seeds_by_net = {net: safety_seeds(names) for net, names in names_by_net.items()}
    cuts = safety_barriers(nets, parts, seeds_by_net)
    groups, net_group = safety_components(nets, parts, cuts)
    group_seeds = [[seed for net in group for seed in seeds_by_net[net]] for group in groups]
    labels = [safety_seed_domain(seeds) for seeds in group_seeds]
    seed_domains = [domain for domain, _ in labels]
    cuts_by_group = defaultdict(list)
    for owner, (kind, _) in cuts.items():
        linked = {net_group[net] for net in parts[owner]["pins_by_net"]}
        for index in linked:
            cuts_by_group[index].append((owner, kind, linked - {index}))

    domains = {name: [] for name in ("primary", "secondary", "bridge_midpoint", "unassigned")}
    connected = []
    for index, group in enumerate(groups):
        domain, reason = labels[index]
        if reason == "no_seed" and (bridge := bridge_reason(index, group, seed_domains, cuts_by_group, parts)):
            domain, reason = "bridge_midpoint", bridge
        domains[domain].extend(name for net in group for name in names_by_net[net])
        connected.append({"id": index, "domain": domain, "reason": reason, "seeds": group_seeds[index],
                          "cut_refs": sorted(parts[owner]["ref"] for owner, _, _ in cuts_by_group[index]),
                          "nets": [{"name": nets[net], "pcb_net_index": net if compiled is None else None,
                                    "schematic_aliases": aliases[net]} for net in group]})

    barriers, couplings = [], []
    for owner, (kind, reason) in sorted(cuts.items(), key=lambda item: (parts[item[0]]["ref"], item[0])):
        part = parts[owner]
        terminals = [{"net": nets[net], "pins": sorted(pins), "connected_component_id": net_group[net],
                      "domain": connected[net_group[net]]["domain"]} for net, pins in sorted(part["pins_by_net"].items())]
        result = {"ref": part["ref"], "kind": kind, "reason": reason, "values": part["values"],
                  "pcb_component_index": part["pcb_component_index"], "terminals": terminals}
        (couplings if kind == "x_capacitor" else barriers).append(result)
    domains = {domain: sorted(set(names), key=lambda name: (key(name), name)) for domain, names in domains.items()}
    return {"source": "compiled" if compiled is not None else "native_pcb_with_schematic_aliases" if sheets else "native_pcb",
            "barrier_components": barriers, "coupling_components": couplings, "domains": domains,
            "connected_components": connected, "unassigned_nets": domains["unassigned"],
            "unmapped_schematic_labels": unmapped,
            "scope": "按器件与网络关系推定分域。隔离器件与桥接中点为审核候选，需核对引脚分组、发布关系及实际绝缘。"
                     "原生模式按 PCB 网络索引保留焊盘网络分组，原理图提供完全映射的标签别名。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path, help="read-altium.py 输出的原生证据")
    parser.add_argument("--review", type=Path, help="已有 review.json，追加 Sheet3 PCB 字段")
    parser.add_argument("--compiled", type=Path, help="经发布关系核对的编译网表 JSON")
    parser.add_argument("--sch-evidence", type=Path, help="schematic_review_evidence.py 输出的图页几何证据")
    parser.add_argument("--partition-safety-domains", action="store_true", help="追加一次、二次、桥接中点与未分域取证")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inputs = [file.resolve() for file in (args.design, args.review, args.compiled, args.sch_evidence) if file]
    if args.out.resolve() in inputs:
        parser.error("输出须使用新路径。")
    design = read(args.design)
    pcb = design["pcb"]
    by_ref, by_source = component_lookup(pcb)
    result = read(args.review) if args.review else {}
    result["pcbDesignatorConflicts"] = pcb["conflicts"]
    if args.review:
        packages = {key(row.get("ref")): row.get("package") for row in result["schematic"]}
        result["comparison"] = [enrich(row, by_ref, packages.get(key(row.get("ref"))))
                                for row in result["comparison"]]
    compiled = read(args.compiled) if args.compiled else None
    if compiled is not None:
        result["compiledPcbConnectivity"] = compiled_comparison(compiled, pcb, by_source)
    sheets = []
    documents = design.get("schematic", {}).get("documents", [])
    if args.sch_evidence or documents:
        if args.sch_evidence:
            sheets = read(args.sch_evidence)["sheets"]
        else:
            sheet_evidence = run_path(str(Path(__file__).resolve().parent / "schematic_review_evidence.py"))["sheet_evidence"]
            sheets = [sheet_evidence(document) for document in documents]
        native = schematic_pcb_comparison(sheets, pcb, by_source)
        result["schematicPcbConnectivity"] = native
        if args.review:
            diffs = sheet3_net_diffs(native)
            for row in result["comparison"]:
                if key(row.get("ref")) in diffs:
                    row["pcbNetDiff"] = diffs[key(row["ref"])]
    if args.partition_safety_domains:
        result["safetyDomains"] = partition_safety_domains(pcb, sheets=sheets, compiled=compiled)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
