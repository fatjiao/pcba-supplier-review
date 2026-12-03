"""Verify the safety domain graph with known net membership and ambiguous cases."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from compare_pcb_connectivity import partition_safety_domains


class Netlist:
    def __init__(self):
        self.nets = {}
        self.terminals = {}
        self.pcb = {"source": {"sha256": "same-pcb"}, "nets": [], "components": [], "pads": [], "conflicts": {}}

    def part(self, ref, *nets, value=None):
        owner = len(self.pcb["components"])
        self.pcb["components"].append({"index": owner, "source_ref": ref, "source_comment": value})
        for pin, name in enumerate(nets, 1):
            if name not in self.nets:
                number = self.nets[name] = len(self.nets)
                self.pcb["nets"].append({"index": number, "name": name})
                self.terminals[name] = []
            self.terminals[name].append({"ref": ref, "pin": str(pin)})
            self.pcb["pads"].append({"index": len(self.pcb["pads"]), "owner_index": owner,
                                     "pad": str(pin), "net_index": self.nets[name]})

    def compiled(self):
        return {"publication_evidence": "matched test publication", "pcb_sha256": "same-pcb",
                "nets": [{"name": name, "pins": pins} for name, pins in self.terminals.items()]}


class SafetyDomainTests(unittest.TestCase):
    def test_components_and_bridge_midpoints(self):
        netlist = Netlist()
        netlist.part("F1", "ACL", "ACL-7")
        netlist.part("DB1", "ACL-7", "ACN", "VBUS")
        netlist.part("T1", "VBUS", "12V")
        netlist.part("C1", "12V", "GND")
        netlist.part("U1", "ACL", "ACN", "5V", "GND", value="Optocoupler")
        netlist.part("CY1", "ACN", "y_mid")
        netlist.part("CY2", "y_mid", "GND")
        netlist.part("CX1", "ACL", "x_mid")
        netlist.part("CX2", "x_mid", "ACN")
        netlist.part("K1", "ACL", "relay_output", "12V", "GND")
        netlist.part("TP1", "relay_output")
        netlist.part("J1", "unknown", "unknown_2")
        netlist.part("C2", "GND", "5V")
        result = partition_safety_domains(netlist.pcb)
        self.assertEqual(result["domains"], {
            "primary": ["ACL", "ACL-7", "ACN", "VBUS"], "secondary": ["12V", "5V", "GND"],
            "bridge_midpoint": ["relay_output", "x_mid", "y_mid"], "unassigned": ["unknown", "unknown_2"],
        })
        self.assertEqual(result["unassigned_nets"], ["unknown", "unknown_2"])
        self.assertEqual({entry["ref"]: entry["kind"] for entry in result["barrier_components"]},
                         {"T1": "transformer", "U1": "optocoupler", "CY1": "y_capacitor",
                          "CY2": "y_capacitor", "K1": "relay"})
        self.assertEqual([entry["ref"] for entry in result["coupling_components"]], ["CX1", "CX2"])
        self.assertEqual(next(entry for entry in result["connected_components"] if entry["nets"][0]["name"]
                              == "relay_output")["reason"], "relay_island_candidate")

    def test_topological_cut_uses_both_seeded_sides(self):
        netlist = Netlist()
        netlist.part("R1", "ACL", "ACN")
        netlist.part("U12", "ACL", "ACN", "5V", "GND")
        netlist.part("C1", "5V", "GND")
        result = partition_safety_domains(netlist.pcb)
        self.assertEqual(result["barrier_components"][0]["reason"], "articulation_between_primary_and_secondary")
        self.assertEqual(result["domains"]["primary"], ["ACL", "ACN"])
        self.assertEqual(result["domains"]["secondary"], ["5V", "GND"])
        netlist.part("R2", "ACL", "5V")
        result = partition_safety_domains(netlist.pcb)
        self.assertEqual(result["barrier_components"], [])
        self.assertEqual(result["unassigned_nets"], ["5V", "ACL", "ACN", "GND"])
        self.assertEqual(result["connected_components"][0]["reason"], "conflicting_anchor_seeds")

    def test_parallel_capacitors_do_not_create_a_bridge_midpoint(self):
        netlist = Netlist()
        netlist.part("CY1", "ACL", "floating")
        netlist.part("CY2", "ACL", "floating")
        result = partition_safety_domains(netlist.pcb)
        self.assertEqual(result["domains"]["bridge_midpoint"], [])
        self.assertEqual(result["unassigned_nets"], ["floating"])

    def test_partial_schematic_label_is_not_accepted_as_alias(self):
        netlist = Netlist()
        netlist.part("C1", "GND1", "5V")
        netlist.part("R1", "GND1", "signal")

        def label(name, record, *refs):
            return {"name": name, "net_id": record, "label_names": [name], "power_names": [], "branch_ids": [],
                    "label_conflict": False, "terminals": [{"ref": ref, "pin": "1", "record": record + index}
                                                          for index, ref in enumerate(refs)]}

        sheet = {"components": [], "branches": [], "unsettled_pins": [], "no_erc_pins": [],
                 "nets": [label("GND", 10, "C1", "R1"), label("HV", 20, "C1", "missing")]}
        result = partition_safety_domains(netlist.pcb, sheets=[sheet])
        self.assertEqual(result["domains"]["secondary"], ["5V", "GND", "GND1", "signal"])
        self.assertEqual(result["connected_components"][0]["reason"], "anchor_overrides_naming_hint")
        self.assertEqual(result["connected_components"][0]["nets"][0]["schematic_aliases"],
                         [{"name": "GND", "schematic_terminal_count": 2, "matched_terminal_count": 2}])
        self.assertEqual(result["unmapped_schematic_labels"], [
            {"name": "HV", "schematic_terminal_count": 2, "matched_terminal_count": 1, "pcb_net_indices": [0]},
        ])

    def test_compiled_cli_prefers_confirmed_netlist_and_preserves_old_output(self):
        netlist = Netlist()
        netlist.part("T1", "ACL", "same_pcb_side")
        compiled = netlist.compiled()
        compiled["nets"][1]["name"] = "5V"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            partition_safety_domains(netlist.pcb, compiled={**compiled, "pcb_sha256": "other-pcb"})
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            partition_safety_domains({**netlist.pcb, "source": {}}, compiled={**compiled, "pcb_sha256": None})
        with TemporaryDirectory() as temporary:
            design, netlist_path, out = [Path(temporary, name) for name in ("design.json", "compiled.json", "out.json")]
            design.write_text(json.dumps({"pcb": netlist.pcb}), encoding="utf-8")
            netlist_path.write_text(json.dumps(compiled), encoding="utf-8")
            command = [sys.executable, "-B", str(SCRIPTS / "compare_pcb_connectivity.py"), str(design),
                       "--compiled", str(netlist_path), "--out", str(out)]
            subprocess.run(command, check=True)
            original = json.loads(out.read_text(encoding="utf-8"))
            subprocess.run([*command, "--partition-safety-domains"], check=True)
            updated = json.loads(out.read_text(encoding="utf-8"))
        self.assertNotIn("safetyDomains", original)
        result = updated.pop("safetyDomains")
        self.assertEqual(updated, original)
        self.assertEqual(result["source"], "compiled")
        self.assertEqual(result["domains"]["secondary"], ["5V"])


if __name__ == "__main__":
    unittest.main()
