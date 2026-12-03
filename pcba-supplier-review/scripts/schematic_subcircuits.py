"""Topology checks on the active, confirmed nets of a single schematic sheet."""

from collections import Counter, defaultdict, deque
from functools import cache
import math
from pathlib import Path
import re
from runpy import run_path


def is_ref(component, prefix):
    return re.fullmatch(rf"(?:{prefix})\d+[A-Z]*", component["ref"], re.I) is not None


def is_transformer(component):
    return is_ref(component, "T|TR") or bool(re.search(r"\btransformer\b|变压器", component["library"], re.I))


def ref_order(ref):
    prefix, number, suffix = re.split(r"(\d+)", ref.upper(), maxsplit=1)
    return prefix, int(number), suffix


@cache
def specification_reader():
    return run_path(str(Path(__file__).with_name("compare-specs.py")))["observations_from"]


def nominal(comment, kind):
    if not isinstance(comment, str):
        return None
    values = {item["value"] for item in specification_reader()(comment, kind, None)["nominal"]}
    if len(values) == 1:
        value = float(values.pop())
        return value if math.isfinite(value) else None
    if not values and kind == "capacitor":
        # Common drawing shorthand, e.g. 47p, 2N2, 1U and 474±10%.
        match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([pnuµμ])(\d*)\b", comment, re.I)
        if match:
            whole, unit, fraction = match.groups()
            if fraction and "." in whole:
                return None
            exponent = {"p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6}[unit.lower()]
            value = float(f"{whole}{'.' + fraction if fraction else ''}e{exponent}")
            return value if math.isfinite(value) else None
        mark = re.match(r"^\s*(\d{2})(\d)(?=\s*(?:±|[JKM]\b))", comment, re.I)
        if mark:
            return float(f"{mark[1]}e{int(mark[2]) - 12}")
    return None


def not_fitted(comment):
    return isinstance(comment, str) and re.match(
        r"^\s*(?:NC|N/C|DNP|DNI|DNL|NM|不装|不贴)(?:\W|$)", comment, re.I
    )


def rail_name(name):
    return re.fullmatch(r"(?:GND\d*|AGND|PGND|VSS|VDD|VCC|VBUS|COM|EARTH|PE|HS1|"
                        r"[+\-]?\d+(?:\.\d+)?V(?:CC\d*)?(?:/.*)?|"
                        r"AC[NL](?:[-_]\d+)?|L|N|LINE|NEUTRAL)", name.strip(), re.I)


def add_edge(graph, start, end, component, *, reverse=False):
    graph[start].append((end, component))
    if reverse:
        graph[end].append((start, component))


def walks(graph, start, *, blocked=(), stops=()):
    """Return the first shortest component path from start to each reachable net."""
    paths = {start: []}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node in stops:
            continue
        for neighbor, component in graph.get(node, ()):
            if neighbor in paths or neighbor in blocked:
                continue
            paths[neighbor] = [*paths[node], (node, neighbor, component)]
            queue.append(neighbor)
    return paths


class Topology:
    def __init__(self, document, active_components, nets):
        self.nets = {
            key: net for key, net in nets.items() if not net["label_conflict"]
            and (len(net["terminals"]) > 1 or net["label_names"] or net["power_names"] or net["port_names"])
        }
        pin_nets = {term["record"]: net for net, row in self.nets.items() for term in row["terminals"]}
        raw = {component["record_index"]: component for component in document.get("components", [])}
        self.components = []
        for component in active_components:
            if (component["component_kind"] == "2" and not is_ref(component, "SS|SW|S")) or not_fitted(component["comment"]):
                continue
            record = raw[component["record"]]
            fields = {pin["record_index"]: pin["fields"] for pin in record.get("pins", [])}
            pins = [
                {**pin, "net": pin_nets.get(pin["record"]),
                 "name": (fields[pin["record"]].get("NAME") or "").strip().upper(),
                 "orientation": fields[pin["record"]].get("PINCONGLOMERATE")}
                for pin in component["pins"]
            ]
            self.components.append({**component, "pins": pins,
                                    "library": record["fields"].get("LIBREFERENCE") or ""})

        self.by_net = defaultdict(list)
        self.component_by_pin = {}
        for component in self.components:
            for pin in component["pins"]:
                self.component_by_pin[pin["record"]] = component
                if pin["net"] is not None:
                    self.by_net[pin["net"]].append((component, pin))
        self.resistors = []
        self.capacitors = []
        self.diodes = []
        self.drivers = []
        self.bridges = []
        self.ac_links = defaultdict(list)
        self.power_links = defaultdict(list)
        for component in self.components:
            self.index_component(component)

    def net(self, key):
        return {"net_id": key, "name": self.nets[key]["name"]}

    def path(self, steps):
        return [{"ref": component["ref"], "record": component["record"],
                 "from_net": self.net(start), "to_net": self.net(end)}
                for start, end, component in steps]

    def is_supply(self, node):
        net = self.nets[node]
        return bool(net["power_names"] or any(rail_name(name) for name in net["label_names"]))

    def index_component(self, component):
        pins = component["pins"]
        nodes = [pin["net"] for pin in pins]
        two_pin = len(nodes) == 2 and distinct(nodes)
        comment = component["comment"]
        if two_pin and (is_ref(component, "R") or
                        (is_ref(component, "C") and re.match(r"^\s*R\s*/\s*0R\b", comment or "", re.I))):
            ohms = nominal(comment, "resistor")
            self.resistors.append((component, *nodes, ohms))
            if ohms == 0:
                add_edge(self.power_links, *nodes, component, reverse=True)
        elif two_pin and is_ref(component, "C|CX|CY|EC"):
            self.capacitors.append((component, *nodes, nominal(comment, "capacitor")))
        if is_ref(component, "DB|BR"):
            ac = [pin["net"] for pin in pins if pin_role(pin, {"~", "AC", "AC1", "AC2", "ACIN1", "ACIN2"})]
            positive = role_net(component, {"+", "DC+", "POS"})
            negative = role_net(component, {"-", "−", "DC-", "NEG"})
            if len(ac) == 2 and distinct([*ac, positive, negative]):
                self.bridges.append((component, tuple(ac), positive, negative))
        if is_ref(component, "D|ZD"):
            for anode, cathode in diode_pairs(component):
                self.diodes.append((component, anode, cathode))
                add_edge(self.power_links, anode, cathode, component)
        if is_ref(component, "Q"):
            gate = role_net(component, {"B", "BASE", "G", "GATE"})
            output = role_net(component, {"C", "COLLECTOR", "D", "DRAIN"})
            return_net = role_net(component, {"E", "EMITTER", "S", "SOURCE"})
            if distinct([gate, output, return_net]):
                self.drivers.append((component, gate, output, return_net))
        if two_pin and (is_ref(component, "F|FUSE|L|LF|FB") or
                        (is_ref(component, "NTC") and re.match(r"^\s*(?:NTC\s*)?\d+D\d+\b", comment or "", re.I))):
            add_edge(self.ac_links, *nodes, component, reverse=True)
            add_edge(self.power_links, *nodes, component, reverse=True)
        elif is_ref(component, "LF") and len(pins) == 4:
            for first, second in choke_pairs(component):
                add_edge(self.ac_links, first, second, component, reverse=True)
                add_edge(self.power_links, first, second, component, reverse=True)


def distinct(nodes):
    return None not in nodes and len(set(nodes)) == len(nodes)


def pin_role(pin, roles):
    return pin["name"] in roles or str(pin["pin"]).strip().upper() in roles


def role_net(component, roles):
    matches = [pin["net"] for pin in component["pins"] if pin_role(pin, roles)]
    return matches[0] if len(matches) == 1 else None


def diode_pairs(component):
    if len(component["pins"]) == 2:
        pair = (role_net(component, {"A", "ANODE"}), role_net(component, {"K", "CATHODE"}))
        return [pair] if distinct(pair) else []
    if re.match(r"^\s*(BAV99|BAT54S)\b", component["comment"] or "", re.I):
        # Series dual diode: A1=1, K1/A2=3, K2=2. Pin NAME may carry
        # the number when the library designator is a footprint alias.
        first, middle, last = (role_net(component, {number}) for number in ("1", "3", "2"))
        return [pair for pair in [(first, middle), (middle, last)] if distinct(pair)]
    return []


def choke_pairs(component):
    pins = component["pins"]
    if component["library"].strip().upper() == "LF":
        # The Altium LF symbol uses windings 1–3 and 2–4, including its
        # rotated displays whose raw pin directions need not follow the winding.
        first, third, second, fourth = (role_net(component, {label}) for label in ("1", "3", "2", "4"))
        if all(node is not None for node in (first, third, second, fourth)):
            return [(a, b) for a, b in ((first, third), (second, fourth)) if a != b]
    # Pair contacts on the same axis with opposing pin orientations.
    if any(pin["xy"] is None or not str(pin["orientation"]).isdigit() for pin in pins):
        return []
    axes = [int(pin["orientation"]) & 3 for pin in pins]
    pairs = []
    for index, pin in enumerate(pins):
        direction = axes[index]
        line_axis = 1 - direction % 2
        opposite = [
            j for j, other in enumerate(pins)
            if axes[j] == (direction + 2) % 4 and pin["xy"][line_axis] == other["xy"][line_axis]
        ]
        if len(opposite) != 1:
            return []
        other = opposite[0]
        if index < other and distinct([pin["net"], pins[other]["net"]]):
            pairs.append((pin["net"], pins[other]["net"]))
    return pairs if len(pairs) == 2 else []


def resistor_graph(sheet, aliases=None):
    aliases = aliases or {}
    graph = defaultdict(dict)
    resistor_records = {component["record"] for component, *_ in sheet.resistors}
    hubs = set()
    terminals = defaultdict(list)
    for node, net in sheet.nets.items():
        terminals[aliases.get(node, node)].append(net)
    for node, nets in terminals.items():
        if not any(sheet.is_supply(net["net_id"]) or net["port_names"] for net in nets) and all(
            terminal["ref"].upper().startswith("TP")
            or sheet.component_by_pin.get(terminal["record"], {}).get("record") in resistor_records
            for net in nets for terminal in net["terminals"]
        ):
            hubs.add(node)
    for component, start, end, ohms in sheet.resistors:
        start, end = aliases.get(start, start), aliases.get(end, end)
        if start != end:
            edge = graph[start].setdefault(end, [])
            graph[end][start] = edge
            edge.append({"kind": "resistor", "refs": [component["ref"]],
                         "record": component["record"], "equivalent_ohms": ohms})
    return graph, hubs


def combine_resistors(members, kind):
    if len(members) == 1:
        return members[0]
    values = [member["equivalent_ohms"] for member in members]
    equivalent = None
    if kind == "series" and None not in values:
        equivalent = math.fsum(values)
    elif kind == "parallel":
        if 0 in values:
            equivalent = 0
        elif None not in values:
            scale = min(values)
            equivalent = scale / math.fsum(scale / value for value in values)
    return {"kind": kind, "refs": sorted((ref for member in members for ref in member["refs"]), key=ref_order),
            "equivalent_ohms": equivalent, "members": members}


def resistor_path(graph, hubs, start, end):
    """Reduce an isolated two-terminal series/parallel network, retaining its expression tree."""
    if start == end:
        return None
    queue = deque([start])
    reduced = {start: {}}
    while queue:
        node = queue.popleft()
        for neighbor, edges in graph.get(node, {}).items():
            if neighbor != end and neighbor != start and neighbor not in hubs:
                continue
            if neighbor not in reduced:
                reduced[neighbor] = {}
                queue.append(neighbor)
            combined = combine_resistors(edges, "parallel")
            reduced[node][neighbor] = reduced[neighbor][node] = combined
    if end not in reduced:
        return None
    while True:
        for node in tuple(reduced):
            if node in (start, end) or len(reduced[node]) > 2:
                continue
            neighbors = reduced.pop(node)
            for neighbor in neighbors:
                del reduced[neighbor][node]
            if len(neighbors) == 2:
                left, right = neighbors
                joined = combine_resistors([neighbors[left], neighbors[right]], "series")
                existing = reduced[left].get(right)
                if existing is not None:
                    joined = combine_resistors([existing, joined], "parallel")
                reduced[left][right] = reduced[right][left] = joined
            break
        else:
            break
    if len(reduced) == 2:
        return reduced[start].get(end)
    if not reduced[start] or not reduced[end]:
        return None
    # Connectivity still supplies path evidence for a mesh with no series/parallel reduction.
    members = [edge for node, edges in reduced.items() for neighbor, edge in edges.items() if node < neighbor]
    return combine_resistors(members, "mesh")


def network_result(expression):
    def topologies(node):
        return {node["kind"]} | {kind for member in node.get("members", ()) for kind in topologies(member)}

    kinds = topologies(expression)
    topology = "series_parallel" if {"series", "parallel"} <= kinds else expression["kind"]
    return {"refs": expression["refs"], "equivalent_ohms": expression["equivalent_ohms"],
            "topology": topology, "resistor_network": expression}


def optocoupler_input(component):
    """Return the LED anode and cathode nets when the symbol identifies them."""
    identity = f"{component['comment'] or ''} {component['library']}"
    pinout_1_2 = re.search(r"\b(?:OPTOISO1|(?:PC|EL|LTV-?)817)[A-Z]*\b", identity, re.I)
    if not pinout_1_2 and not re.search(r"opto(?:iso|coupl)|光耦", identity, re.I):
        return None
    anode_roles = {"A", "ANODE", "LED+", "LED +"}
    cathode_roles = {"K", "CATHODE", "LED-", "LED -"}
    if any(pin_role(pin, anode_roles | cathode_roles) for pin in component["pins"]):
        pair = role_net(component, anode_roles), role_net(component, cathode_roles)
    elif pinout_1_2 and len(component["pins"]) == 4:
        pair = role_net(component, {"1"}), role_net(component, {"2"})
    else:
        return None
    return pair if distinct(pair) else None


def discharge_junctions(sheet, aliases):
    junctions = defaultdict(list)
    devices = [(part, a, k, "diode", 0.7) for part, a, k in sheet.diodes]
    for part in sheet.components:
        if is_ref(part, "U|PC|OC") and (pair := optocoupler_input(part)):
            devices.append((part, *pair, "opto_led", 1.2))
    for part, anode, cathode, kind, drop in devices:
        if aliases[anode] != aliases[cathode]:
            junctions[(aliases[anode], aliases[cathode])].append((part, anode, cathode, kind, drop))
    return junctions


def ac_semiconductor_branches(sheet, resistor_index, junctions, ac_terminals, capacitance):
    a, b = ac_terminals
    graph, hubs = resistor_index
    branches = []
    for (anode, cathode), forward in junctions.items():
        reverse = junctions.get((cathode, anode), ())
        if reverse and anode > cathode:
            continue
        # Only passive resistor hubs may be traversed within a leg. In
        # particular, neither AC line nor either junction end is a through node.
        leg_hubs = hubs - {a, b, anode, cathode}
        for start, end in ((a, b), (b, a)):
            if start == cathode or end == anode:
                continue
            legs = []
            for first, second in ((start, anode), (cathode, end)):
                if first == second:
                    continue
                if (leg := resistor_path(graph, leg_hubs, first, second)) is None:
                    break
                legs.append(leg)
            else:
                if not legs or (len(legs) == 2 and set(legs[0]["refs"]) & set(legs[1]["refs"])):
                    continue
                resistance = combine_resistors(legs, "series")
                ohms = resistance["equivalent_ohms"]
                if ohms is not None and ohms <= 0:
                    continue
                tau = ohms * capacitance if ohms and capacitance else None
                peak = 264 * math.sqrt(2)
                directions = []
                for devices, positive, negative in ((forward, start, end), (reverse, end, start)):
                    for part, from_net, to_net, kind, drop in devices:
                        directions.append({
                            "ref": part["ref"], "kind": kind,
                            "path": sheet.path([(from_net, to_net, part)]),
                            "positive_net": sheet.net(ac_terminals[positive]),
                            "negative_net": sheet.net(ac_terminals[negative]),
                            "assumed_forward_drop_v": drop,
                            "estimated_1s_residual_v_at_264vac": (
                                drop + (peak - drop) * math.exp(-1 / tau) if tau else None
                            ),
                        })
                branches.append({
                    **network_result(resistance), "tau_s": tau, "directions": directions,
                    "semiconductor_pair": list(dict.fromkeys(item["ref"] for item in directions)) if reverse else [],
                    "estimated_1s_residual_v_at_264vac": (
                        max(item["estimated_1s_residual_v_at_264vac"] for item in directions) if reverse and tau else None
                    ),
                })
    return branches


def pwm_startup_input(sheet, graph, reservoir, positive, negative):
    # The reservoir can feed VCC/VDD directly or through a local series resistor.
    supply_nets = [(reservoir, None)]
    supply_nets.extend((node, edges) for node, edges in graph.get(reservoir, {}).items()
                       if node not in (positive, negative))
    for node, coupling in supply_nets:
        for part, pin in sheet.by_net[node]:
            if (is_ref(part, "U") and pin_role(pin, {"VCC", "VDD"})
                    and role_net(part, {"GND", "PGND", "VSS"}) == negative
                    and (re.search(r"\bPWM\b", f"{part['comment'] or ''} {part['library']}", re.I)
                         or any(pin_role(p, {"GATE", "DRAIN"}) for p in part["pins"]))):
                return {"ref": part["ref"], "pin": pin["pin"], "pin_name": pin["name"], "net": sheet.net(node),
                        "reservoir_to_supply_resistance": (
                            network_result(combine_resistors(coupling, "parallel")) if coupling else None
                        )}
    return None


def xcap_discharge_checks(sheet, resistor_index):
    aliases = {}
    for node in sheet.nets:
        if node not in aliases:
            for reached in walks(sheet.ac_links, node):
                aliases[reached] = node
    ac_resistors = resistor_graph(sheet, aliases)
    junctions = discharge_junctions(sheet, aliases)
    groups = defaultdict(list)
    for component, a, b, value in sheet.capacitors:
        if is_ref(component, "CX") and aliases[a] != aliases[b]:
            groups[tuple(sorted((aliases[a], aliases[b])))].append((component, a, b, value))
    findings = []
    for (a, b), capacitors in groups.items():
        ac_path = resistor_path(*ac_resistors, a, b)
        ac_terminals = {aliases[node]: node for node in capacitors[0][1:3]}
        dc_paths = []
        auxiliary_paths = []
        related_bridges = []
        for bridge, ac, positive, negative in sheet.bridges:
            if {aliases[node] for node in ac} != {a, b}:
                continue
            if not related_bridges:
                ac_terminals = {aliases[node]: node for node in ac}
            capacitor_routes = []
            for cap, first, second, _ in capacitors:
                traces = []
                for endpoint in (first, second):
                    input_net = next(node for node in ac if aliases[node] == aliases[endpoint])
                    traces.append({"capacitor_net": sheet.net(endpoint), "bridge_net": sheet.net(input_net),
                                   "path": sheet.path(walks(sheet.ac_links, endpoint)[input_net])})
                capacitor_routes.append({"ref": cap["ref"], "routes": traces})
            related_bridges.append({"ref": bridge["ref"], "record": bridge["record"],
                                    "ac_nets": [sheet.net(node) for node in ac],
                                    "dc_nets": [sheet.net(positive), sheet.net(negative)],
                                    "capacitor_ac_routes": capacitor_routes})
            dc_pairs = {(positive, negative): {"basis": "bridge_dc_output_pair"}}
            # A reservoir sharing one bridge DC rail establishes a DC-side
            # auxiliary rail without assuming it is the bridge's other pin.
            for cap, x, y, _ in sheet.capacitors:
                if is_ref(cap, "EC"):
                    for common, other in ((x, y), (y, x)):
                        if common in (positive, negative) and aliases[other] not in (a, b):
                            opposite = negative if common == positive else positive
                            dc_pairs.setdefault((opposite, other), {
                                "basis": "dc_side_auxiliary_rail",
                                "reservoir_ref": cap["ref"], "reservoir_record": cap["record"],
                                "common_rail": sheet.net(common),
                            })
            for (start, end), evidence in dc_pairs.items():
                if path := resistor_path(*resistor_index, start, end):
                    result = {**network_result(path), **evidence, "bridge_ref": bridge["ref"],
                              "endpoints": [sheet.net(start), sheet.net(end)]}
                    if evidence["basis"] == "bridge_dc_output_pair":
                        dc_paths.append(result)
                    else:
                        controller = (pwm_startup_input(sheet, resistor_index[0], end, positive, negative)
                                      if start == positive else None)
                        if controller:
                            result.update(role="pwm_vcc_startup_not_xcap_discharge", controller_input=controller)
                        else:
                            result["role"] = "dc_auxiliary_feed_not_xcap_discharge"
                        auxiliary_paths.append(result)
        values = [value for _, _, _, value in capacitors]
        capacitance = math.fsum(values) if None not in values else None
        branches = ac_semiconductor_branches(sheet, ac_resistors, junctions, ac_terminals, capacitance)
        bidirectional = next((branch for branch in branches if branch["semiconductor_pair"]), None)
        if ac_path:
            status = "ac_discharge_path_found"
            note = "已找到交流输入两线之间的电阻通路。结合实装阻值和整机拔插工况核对残压。"
            discharge = network_result(ac_path)
        elif bidirectional:
            status = "ac_discharge_via_bidirectional_diode_branch"
            discharge = bidirectional
            devices = [f"{item['ref']} LED" if item["kind"] == "opto_led" else item["ref"]
                       for item in bidirectional["directions"]]
            if len(devices) == 2:
                failure = f"{' 或 '.join(devices)} 单独开路时，对应极性失去该支路的泄放。"
            else:
                failure = "某极性的唯一导通器件开路时，对应极性失去该支路的泄放。"
            note = (f"交流泄放复用反并联支路（{'、'.join(devices)}）。单故障下，{failure}"
                    "结合适用的 IEC 60335 单故障条款及整机拔插残压实测确认。")
        elif branches:
            status = "ac_discharge_via_unidirectional_diode_branch"
            discharge = None
            note = "识别到单向交流泄放支路。各支路只覆盖自身导通极性，图页未确认反并联双向泄放。需复核整机拔插残压。"
        elif dc_paths:
            status = "dc_side_only_no_ac_discharge"
            discharge = None
            note = "仅找到整流桥直流侧电阻通路。需复核交流两线的泄放路径及整机拔插残压。"
        else:
            status = "no_ac_discharge_path_found"
            discharge = None
            note = "图页上未识别到交流两线间的泄放通路。复核图面覆盖、实装及整机拔插残压。"
        findings.append({"status": status, "risk_note": note,
                         "capacitors": [{"ref": cap["ref"], "record": cap["record"],
                                         "endpoints": [sheet.net(x), sheet.net(y)], "capacitance_F": value}
                                        for cap, x, y, value in capacitors],
                         "total_capacitance_F": capacitance,
                         "bridge_rectifiers": related_bridges, "dc_side_paths": dc_paths,
                         "auxiliary_startup_paths": auxiliary_paths,
                         "ac_discharge_path": discharge, "ac_semiconductor_branches": branches})
    return findings


def rcd_snubber_groups(sheet, resistor_index):
    findings = []
    seen = set()
    positive_nets = {positive for _, _, positive, _ in sheet.bridges}
    negative_nets = {negative for _, _, _, negative in sheet.bridges}
    positive_nets.update(node for node, net in sheet.nets.items() if re.fullmatch(
        r"VBUS|VCC|VDD|B\+|HVDC\+|\+\d+(?:\.\d+)?V", net["name"], re.I
    ))
    negative_nets.update(node for node, net in sheet.nets.items() if re.fullmatch(
        r"GND\d*|PGND|AGND|VSS|B-|HVDC-", net["name"], re.I
    ))
    for diode, a, k in sheet.diodes:
        for switch_net, clamp in ((a, k), (k, a)):
            switch_refs = [part["ref"] for part, _ in sheet.by_net[switch_net] if is_ref(part, "Q")]
            transformers = {part["record"]: part for part, _ in sheet.by_net[switch_net] if is_transformer(part)}
            if not switch_refs or not transformers:
                continue
            rails = {pin["net"] for part in transformers.values() for pin in part["pins"]
                     if pin["net"] is not None and pin["net"] not in (switch_net, clamp)}
            for cap, x, y, value in sheet.capacitors:
                if not is_ref(cap, "C"):
                    continue
                for rail, cap_end in ((x, y), (y, x)):
                    if rail not in rails or cap_end == switch_net:
                        continue
                    if (rail in positive_nets and switch_net != a) or (rail in negative_nets and switch_net != k):
                        continue
                    resistance = resistor_path(*resistor_index, clamp, rail)
                    damping = resistor_path(*resistor_index, clamp, cap_end) if cap_end != clamp else None
                    if resistance is None or (cap_end != clamp and damping is None):
                        continue
                    if damping and set(damping["refs"]) & set(resistance["refs"]):
                        continue
                    key = (diode["record"], clamp, cap["record"])
                    if key in seen:
                        continue
                    seen.add(key)
                    findings.append({
                        **network_result(resistance), "diode_ref": diode["ref"], "diode_record": diode["record"],
                        "capacitor_ref": cap["ref"], "capacitor_record": cap["record"], "capacitance_F": value,
                        "capacitor_series_resistance": network_result(damping) if damping else None,
                        "switch_refs": sorted(set(switch_refs), key=ref_order),
                        "transformer_refs": [part["ref"] for part in transformers.values()],
                        "switch_net": sheet.net(switch_net), "clamp_net": sheet.net(clamp),
                        "rail_net": sheet.net(rail), "clamp_from_diode": "cathode" if switch_net == a else "anode",
                    })
    return findings


def relay_coils(sheet):
    """Use explicit coil pins or the flyback diode and an attached driver to identify the coil."""
    diode_ends = {frozenset((a, k)) for _, a, k in sheet.diodes}
    drive_nets = {node for _, _, output, return_net in sheet.drivers for node in (output, return_net)}
    for relay in sheet.components:
        if not is_ref(relay, "RY"):
            continue
        pins = [pin for pin in relay["pins"] if pin["net"] is not None]
        explicit = [pin for pin in pins if
                    pin_role(pin, {"A1", "A2", "COIL+", "COIL-", "COIL1", "COIL2", "COIL 1", "COIL 2"})]
        pairs = [explicit] if len(explicit) == 2 else [
            [first, second] for index, first in enumerate(pins) for second in pins[index + 1:]
            if {first["net"], second["net"]} & drive_nets
            and frozenset((first["net"], second["net"])) in diode_ends
        ]
        pair = pairs[0] if len(pairs) == 1 and distinct([pin["net"] for pin in pairs[0]]) else []
        yield relay, pair, ("explicit_coil_pins" if explicit and pair else
                            "flyback_diode_and_driver" if pair else "coil_pins_unresolved")


def driver_chains(sheet, coil):
    power_terminals = defaultdict(list)
    for stage in sheet.drivers:
        _, _, output, return_net = stage
        power_terminals[output].append((return_net, stage))
        power_terminals[return_net].append((output, stage))
    chains = []
    for pin in coil:
        start = pin["net"]
        if sheet.is_supply(start) and any(not sheet.is_supply(other["net"]) for other in coil):
            continue
        for node, stage in power_terminals[start]:
            chain = [stage]
            traversed = {start, node}
            while not sheet.is_supply(node):
                following = [(end, part) for end, part in power_terminals[node] if end not in traversed]
                if len(following) != 1:
                    break
                node, stage = following[0]
                traversed.add(node)
                chain.append(stage)
            chains.append(chain)
    return chains


def controller_pins(sheet):
    signals = defaultdict(list)
    for component in sheet.components:
        if not is_ref(component, "U"):
            continue
        identity = f"{component['comment'] or ''} {component['library']}"
        is_controller = re.search(
            r"\b(?:MCU\b|STM(?:8|32)|ATMEGA|ATTINY|PIC\d|MSP430|FT62|SWM\d|ESP32|RP20|GD32)", identity, re.I
        )
        for pin in component["pins"]:
            node = pin["net"]
            if node is None or sheet.is_supply(node):
                continue
            name = pin["name"] or (pin["pin"] or "").upper()
            if re.search(r"(?:^|/)(?:P[A-Z]\d+|P\d+\.\d+|GPIO\d*|IO\d+)(?:$|/)", name) or (
                is_controller and (re.search(r"(?:^|/)(?:OUT\d*|PWM\d*|RELAY\d*|HEAT\d*)(?:$|/)", name)
                                   or re.match(r"^(?:RELAY|HEAT)(?:\d|\b|_)", sheet.nets[node]["name"], re.I))
            ):
                signals[node].append((component, pin))
    return signals


def single_fault_control_chains(sheet, coils):
    graph = defaultdict(list)
    for component, first, second, _ in sheet.resistors:
        add_edge(graph, first, second, component, reverse=True)
    for component, anode, cathode in sheet.diodes:
        add_edge(graph, cathode, anode, component)
    for component, gate, output, return_net in sheet.drivers:
        signal_output = return_net if sheet.is_supply(output) and not sheet.is_supply(return_net) else output
        add_edge(graph, signal_output, gate, component)
    controller = controller_pins(sheet)
    blocked = {node for node in sheet.nets if sheet.is_supply(node)}
    findings = []
    for relay, coil, basis in coils:
        chains = driver_chains(sheet, coil)
        for chain in chains or [[]]:
            stages = []
            reached_signals, common_paths = [], []
            preceding_stages = Counter()
            for part, gate, _, _ in chain:
                other_stage_nets = {stage[1] for stage in chain if stage[1] != gate}
                other_stage_nets.update(stage[2] for stage in chain)
                paths = walks(graph, gate, blocked=blocked | other_stage_nets, stops=controller)
                signal_keys, signals = set(), []
                for node, steps in paths.items():
                    for ic, pin in controller.get(node, ()):
                        signal_keys.add((ic["record"], pin["record"]))
                        signals.append({"ref": ic["ref"], "pin": pin["pin"], "pin_name": pin["name"],
                                        "pin_record": pin["record"], "net": sheet.net(node),
                                        "path_from_driver": sheet.path(steps)})
                reached_signals.append(signal_keys)
                preceding_stages.update({
                    component["ref"] for steps in paths.values() for _, _, component in steps if is_ref(component, "Q")
                })
                common_paths.append({
                    node for node in paths
                    if node not in blocked and (node == gate or node in controller or sheet.nets[node]["label_names"]
                                                or len(sheet.by_net[node]) >= 3)
                })
                stages.append({"ref": part["ref"], "record": part["record"], "control_net": sheet.net(gate),
                               "controller_pins": signals})
            shared_pins = {pin for pin, count in Counter(pin for pins in reached_signals for pin in pins).items()
                           if count >= 2}
            shared_nets = {node for node, count in Counter(node for nodes in common_paths for node in nodes).items()
                           if count >= 2}
            shared_drivers = [ref for ref, count in preceding_stages.items() if count >= 2]
            if shared_pins or shared_nets or shared_drivers:
                status = "shared_upstream_control_signal"
                note = "多个驱动级共用上游控制节点。对该共用节点单独施加故障并复核继电器及加热输出状态。"
            elif len(stages) > 1 and all(reached_signals):
                status = "separate_upstream_signals_observed"
                note = "各驱动级追踪到不同控制引脚。按项目工况继续核对共用控制器、电源和执行件的故障。"
            elif len(stages) == 1:
                status = "single_driver_stage"
                note = "本图页识别到一级继电器驱动。"
            else:
                status = "upstream_control_unresolved"
                note = "需核对线圈引脚、驱动连接和跨页控制网络。"
            findings.append({
                "relay_ref": relay["ref"], "relay_record": relay["record"],
                "coil_identification": basis, "coil_pins": [
                    {"pin": pin["pin"], "pin_record": pin["record"], "net": sheet.net(pin["net"])} for pin in coil
                ],
                "driver_refs": [stage["ref"] for stage in stages], "driver_stages": stages, "status": status,
                "shared_upstream_nets": [sheet.net(node) for node in sorted(shared_nets)],
                "shared_upstream_driver_refs": sorted(shared_drivers, key=ref_order),
                "shared_controller_pins": [
                    {"ref": part["ref"], "pin": pin["pin"], "pin_record": pin["record"], "net": sheet.net(node)}
                    for node, pins in controller.items() for part, pin in pins
                    if (part["record"], pin["record"]) in shared_pins
                ],
                "risk_note": note,
            })
    return findings


def power_origins(sheet):
    origins = {positive for _, _, positive, _ in sheet.bridges}
    for _, anode, cathode in sheet.diodes:
        if any(is_transformer(part) for part, _ in sheet.by_net[anode]):
            origins.add(cathode)
    for node, net in sheet.nets.items():
        if any(
            is_ref(part, "U") and pin_role(pin, {"VOUT", "V_OUT", "VCCOUT", "VDDOUT", "5V-OUT"})
            for part, pin in sheet.by_net[node]
        ):
            origins.add(node)
        names = net["label_names"] + net["power_names"]
        if any(re.fullmatch(r"(?:ACL|LINE|MAINS_L|\+?\d+(?:\.\d+)?V(?:CC)?(?:/.*)?|\+?\dV\d)", name, re.I)
               for name in names):
            origins.add(node)
    return origins


def switch_contacts(component):
    pins = component["pins"]
    common = [pin for pin in pins if pin_role(pin, {"COM", "COMMON", "C"})]
    throws = [pin for pin in pins if pin_role(pin, {"NO", "NC", "N.O.", "N.C."})]
    if len(common) == 1 and throws:
        return [(common[0], pin) for pin in throws]
    if len(pins) == 2:
        return [tuple(pins)]
    return []


def interlock_coverage_checks(sheet, coils):
    origins = power_origins(sheet)
    findings = []
    for component in sheet.components:
        if not (is_ref(component, "SS|SW|S") and (is_ref(component, "SS") or re.search(
                r"micro\s*switch|safety|interlock|thermostat|微动|联锁", component["comment"] or "", re.I))):
            continue
        for first, second in switch_contacts(component):
            nodes = {first["net"], second["net"]}
            record = {"switch_ref": component["ref"], "switch_record": component["record"],
                      "contacts": [{"pin": pin["pin"], "pin_record": pin["record"],
                                    "net": sheet.net(pin["net"]) if pin["net"] is not None else None}
                                   for pin in (first, second)]}
            supply_paths = {}
            for origin in sorted(origins, key=lambda node: (node not in nodes, node)):
                for node, path in walks(sheet.power_links, origin).items():
                    supply_paths.setdefault(node, (origin, path))
            feeds = nodes & supply_paths.keys()
            if len(nodes) != 2 or None in nodes or len(feeds) != 1:
                status = ("switch_contacts_independently_powered" if len(feeds) == 2
                          else "switch_feed_unresolved")
                findings.append({**record, "status": status, "covered_rails": [], "switched_loads": [],
                                 "covered_relay_coils": [], "bypassed_relay_coils": [],
                                 "risk_note": "需复核触点两侧电源、开关状态及外部接线。"})
                continue
            feed = next(iter(feeds))
            switched = next(iter(nodes - {feed}))
            cut_paths = walks(sheet.power_links, switched, blocked=supply_paths)
            covered_coils, bypassed_coils = [], []
            for relay, coil, _ in coils:
                coil_nets = {pin["net"] for pin in coil}
                if cut := coil_nets & cut_paths.keys():
                    covered_coils.append({"ref": relay["ref"], "record": relay["record"],
                                          "switched_nets": [
                                              {**sheet.net(node), "path": sheet.path(cut_paths[node])}
                                              for node in sorted(cut)
                                          ]})
                elif live := coil_nets & supply_paths.keys():
                    bypassed_coils.append({"ref": relay["ref"], "record": relay["record"],
                                           "unswitched_nets": [
                                               {**sheet.net(node), "feed_origin": sheet.net(supply_paths[node][0]),
                                                "path": sheet.path(supply_paths[node][1])}
                                               for node in sorted(live)
                                           ]})
            loads = [
                {"ref": part["ref"], "record": part["record"], "pin": pin["pin"],
                 "net": sheet.net(node), "path_from_switched_contact": sheet.path(path)}
                for node, path in cut_paths.items() for part, pin in sheet.by_net[node] if is_ref(part, "U|Q|CN|J|M")
            ]
            phases_by_part = {
                part["ref"]: {sheet.nets[pin["net"]]["name"] for pin in part["pins"]
                              if pin["net"] is not None} & {"U", "V", "W"}
                for node in cut_paths for part, _ in sheet.by_net[node] if is_ref(part, "U|Q")
            }
            phases = set().union(*phases_by_part.values())
            three_phase = [ref for ref, used in phases_by_part.items() if used] if phases == {"U", "V", "W"} else []
            origin, path = supply_paths[feed]
            findings.append({
                **record,
                "status": "relay_coil_supply_bypasses_interlock" if bypassed_coils else "switched_branch_identified",
                "feed_net": sheet.net(feed), "feed_origin": sheet.net(origin), "feed_path": sheet.path(path),
                "switched_contact_net": sheet.net(switched),
                "covered_rails": [
                    {**sheet.net(node), "path_from_switched_contact": sheet.path(path)}
                    for node, path in cut_paths.items() if node == switched or sheet.is_supply(node)
                ],
                "switched_loads": loads, "three_phase_load_refs": sorted(three_phase, key=ref_order),
                "covered_relay_coils": covered_coils, "bypassed_relay_coils": bypassed_coils,
                "risk_note": ("已定位开关切断的供电支路，另列具有独立供电路径的继电器线圈。"
                              "结合外部加热线路、触点配置及单故障工况复核整机联锁覆盖。"),
            })
    return findings


def subcircuit_checks(document, components, nets):
    sheet = Topology(document, components, nets)
    resistors = resistor_graph(sheet)
    coils = list(relay_coils(sheet))
    return {
        "xcap_discharge_checks": xcap_discharge_checks(sheet, resistors),
        "rcd_snubber_groups": rcd_snubber_groups(sheet, resistors),
        "single_fault_control_chains": single_fault_control_chains(sheet, coils),
        "interlock_coverage_checks": interlock_coverage_checks(sheet, coils),
    }
