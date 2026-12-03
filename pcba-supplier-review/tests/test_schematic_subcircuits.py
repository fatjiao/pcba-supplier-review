"""Exercise the sheet topology checks using synthetic schematic records."""

from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from schematic_review_evidence import sheet_evidence


class Drawing:
    def __init__(self):
        self.document = {"source": {"path": "synthetic.SchDoc"}, "components": [], "net_labels": []}
        self.points = {}
        self.next_record = 0

    def record(self):
        result = self.next_record
        self.next_record += 1
        return result

    def part(self, ref, value, *connections, library="", kind="0", pin_names=None):
        record = self.record()
        pin_names = pin_names or {}
        pins = []
        for index, connection in enumerate(connections, 1):
            terminal, name = connection if isinstance(connection, tuple) else (str(index), connection)
            if name not in self.points:
                point = len(self.points) + 1
                self.points[name] = point
                if not name.startswith("#"):
                    self.document["net_labels"].append({
                        "record_index": self.record(),
                        "fields": {"TEXT": name, "LOCATION.X": str(point), "LOCATION.Y": "0"},
                    })
            fields = {"DESIGNATOR": terminal, "NAME": pin_names.get(terminal, "")}
            pins.append({"record_index": self.record(), "fields": fields,
                         "connection_point": {"x": self.points[name], "y": 0}})
        self.document["components"].append({
            "record_index": record, "byte_offset": record, "designator": ref, "comment": value,
            "fields": {"LIBREFERENCE": library, "COMPONENTKIND": kind}, "pins": pins,
        })

    def check(self, key):
        return sheet_evidence(self.document)["subcircuit_checks"][key]


class XCapacitorTests(unittest.TestCase):
    def drawing(self):
        draw = Drawing()
        draw.part("CX10", "0.15UF/275VAC", "ACL", "ACN")
        draw.part("LF1", "100UH", "ACL", "ACN", "ACL-7", "ACN-8", library="LF")
        draw.part("CX11", "0.22UF/275VAC", "ACL-7", "ACN-8")
        draw.part("DB1", "bridge", ("+", "VBUS"), ("-", "GND"), ("AC1", "ACL-7"), ("AC2", "ACN-8"))
        return draw

    def test_series_parallel_ac_discharge(self):
        draw = self.drawing()
        draw.part("R1", "1M", "ACL", "#mid")
        draw.part("R2", "1M", "#mid", "ACN")
        draw.part("R3", "2M", "ACL-7", "ACN-8")
        match, = draw.check("xcap_discharge_checks")
        self.assertEqual(match["status"], "ac_discharge_path_found")
        self.assertAlmostEqual(match["total_capacitance_F"], 370e-9)
        self.assertEqual(match["ac_discharge_path"]["equivalent_ohms"], 1e6)
        self.assertEqual(match["ac_discharge_path"]["topology"], "series_parallel")
        self.assertEqual(match["bridge_rectifiers"][0]["capacitor_ac_routes"][0]["routes"][0]["path"][0]["ref"], "LF1")

    def diode_branch(self, *, return_diode="antiparallel", led_fitted=True):
        draw = self.drawing()
        draw.part("R2", "220K", "ACL-7", "#led_anode")
        draw.part("U1", "Optocoupler" if led_fitted else "DNP/Optocoupler",
                  "#led_anode", "#led_cathode", "#collector", "#emitter", library="OPTOISO1")
        anode, cathode = "#led_cathode", "#led_anode"
        if return_diode == "same_direction":
            anode, cathode = cathode, anode
        draw.part("D1", "DNP/1N4148" if return_diode == "unfitted" else "1N4148", ("A", anode), ("K", cathode))
        draw.part("R3", "820K", "#led_cathode", "ACN-8")
        draw.part("R4", "820K", "#led_cathode", "ACN-8")
        return draw

    def test_series_parallel_resistors_and_antiparallel_led_diode(self):
        match, = self.diode_branch().check("xcap_discharge_checks")
        self.assertEqual(match["status"], "ac_discharge_via_bidirectional_diode_branch")
        path = match["ac_discharge_path"]
        self.assertEqual(path["refs"], ["R2", "R3", "R4"])
        self.assertCountEqual(path["semiconductor_pair"], ["U1", "D1"])
        self.assertEqual(path["topology"], "series_parallel")
        self.assertEqual(path["equivalent_ohms"], 630000.0)
        self.assertAlmostEqual(path["tau_s"], 0.2331)
        self.assertAlmostEqual(path["estimated_1s_residual_v_at_264vac"], 6.31, delta=0.05)
        self.assertCountEqual([row["ref"] for row in path["directions"]], ["U1", "D1"])

    def test_unidirectional_diode_branch_does_not_cover_both_polarities(self):
        for return_diode, led_fitted, conducting_refs in (
            ("antiparallel", False, ["D1"]),
            ("unfitted", True, ["U1"]),
            ("same_direction", True, ["U1", "D1"]),
        ):
            with self.subTest(return_diode=return_diode, led_fitted=led_fitted):
                draw = self.diode_branch(return_diode=return_diode, led_fitted=led_fitted)
                match, = draw.check("xcap_discharge_checks")
                self.assertEqual(match["status"], "ac_discharge_via_unidirectional_diode_branch")
                self.assertIsNone(match["ac_discharge_path"])
                branch, = match["ac_semiconductor_branches"]
                self.assertCountEqual([row["ref"] for row in branch["directions"]], conducting_refs)
                self.assertIsNone(branch["estimated_1s_residual_v_at_264vac"])
                self.assertIn("单向", match["risk_note"])

    def test_dc_only_and_unpopulated_ac_branch(self):
        draw = self.drawing()
        draw.part("R1", "DNP/1M", "ACL", "ACN")
        draw.part("R2", "1M5", "VBUS", "#mid")
        draw.part("R3", "1M5", "#mid", "GND")
        match, = draw.check("xcap_discharge_checks")
        self.assertEqual(match["status"], "dc_side_only_no_ac_discharge")
        self.assertIsNone(match["ac_discharge_path"])
        path, = match["dc_side_paths"]
        self.assertEqual(path["basis"], "bridge_dc_output_pair")
        self.assertEqual(path["equivalent_ohms"], 3e6)

    def test_auxiliary_feed_is_reported_separately(self):
        draw = self.drawing()
        draw.part("R1", "DNP/1M", "ACL", "ACN")
        draw.part("R2", "1M5", "VBUS", "#mid")
        draw.part("R3", "1M5", "#mid", "AUX")
        draw.part("EC1", "10uF", "AUX", "GND")
        match, = draw.check("xcap_discharge_checks")
        self.assertEqual(match["status"], "no_ac_discharge_path_found")
        self.assertIsNone(match["ac_discharge_path"])
        self.assertEqual(match["dc_side_paths"], [])
        path, = match["auxiliary_startup_paths"]
        self.assertEqual(path["role"], "dc_auxiliary_feed_not_xcap_discharge")
        self.assertEqual(path["reservoir_ref"], "EC1")
        self.assertEqual(path["equivalent_ohms"], 3e6)

    def test_no_ac_or_dc_discharge(self):
        draw = self.drawing()
        draw.part("CX3", "NC", "ACL", "ACN")
        match, = draw.check("xcap_discharge_checks")
        self.assertEqual(match["status"], "no_ac_discharge_path_found")
        self.assertEqual(len(match["capacitors"]), 2)
        self.assertEqual(match["dc_side_paths"], [])


    def test_antiparallel_discharge_excludes_pwm_startup(self):
        draw = self.drawing()
        draw.part("R12", "270K", "ACL-7", "#led_positive")
        draw.part("OC7", "Optocoupler", ("A", "#led_positive"), ("K", "#led_negative"),
                  ("C", "#detector_output"), ("E", "#detector_return"))
        draw.part("D8", "Small-signal diode", ("A", "#led_negative"), ("K", "#led_positive"))
        draw.part("R13", "470K", "#led_negative", "ACN-8")
        draw.part("R30", "1M8", "VBUS", "#startup_midpoint")
        draw.part("R31", "2M2", "#startup_midpoint", "AUX_RESERVOIR")
        draw.part("EC7", "22UF", "AUX_RESERVOIR", "GND")
        draw.part("R32", "47R", "AUX_RESERVOIR", "VDD")
        draw.part("U8", "Offline controller", ("2", "VDD"), ("4", "GND"), ("7", "SWITCH_NODE"),
                  pin_names={"2": "VDD", "4": "GND", "7": "DRAIN"})
        match, = draw.check("xcap_discharge_checks")

        self.assertEqual(match["status"], "ac_discharge_via_bidirectional_diode_branch")
        self.assertCountEqual([capacitor["ref"] for capacitor in match["capacitors"]], ["CX10", "CX11"])
        self.assertAlmostEqual(match["total_capacitance_F"], 370e-9, places=12)
        path = match["ac_discharge_path"]
        self.assertEqual(path["refs"], ["R12", "R13"])
        self.assertCountEqual(path["semiconductor_pair"], ["OC7", "D8"])
        self.assertEqual(path["equivalent_ohms"], 740000.0)
        self.assertAlmostEqual(path["tau_s"], 0.2738)
        self.assertAlmostEqual(path["estimated_1s_residual_v_at_264vac"], 10.85, delta=0.05)
        self.assertCountEqual([
            (row["ref"], row["kind"], row["positive_net"]["name"], row["negative_net"]["name"])
            for row in path["directions"]
        ], [("OC7", "opto_led", "ACL-7", "ACN-8"), ("D8", "diode", "ACN-8", "ACL-7")])
        for detail in ("单故障", "OC7", "D8", "开路", "实测"):
            self.assertIn(detail, match["risk_note"])

        self.assertEqual(match["dc_side_paths"], [])
        startup, = match["auxiliary_startup_paths"]
        self.assertEqual(startup["refs"], ["R30", "R31"])
        self.assertEqual(startup["role"], "pwm_vcc_startup_not_xcap_discharge")
        self.assertEqual(startup["reservoir_ref"], "EC7")
        self.assertEqual(startup["equivalent_ohms"], 4000000.0)
        controller = startup["controller_input"]
        self.assertEqual((controller["ref"], controller["pin"], controller["pin_name"]), ("U8", "2", "VDD"))
        coupling = controller["reservoir_to_supply_resistance"]
        self.assertEqual(coupling["refs"], ["R32"])
        self.assertEqual(coupling["equivalent_ohms"], 47.0)


class SnubberTests(unittest.TestCase):
    def drawing(self, *, reversed_diode=False, transformer=True):
        draw = Drawing()
        if transformer:
            draw.part("T1", "flyback", "VBUS", "SW_NODE")
        draw.part("Q1", "MOSFET", ("G", "PWM"), ("D", "SW_NODE"), ("S", "GND"))
        a, k = ("CLAMP", "SW_NODE") if reversed_diode else ("SW_NODE", "CLAMP")
        draw.part("D1", "fast diode", ("A", a), ("K", k))
        draw.part("C1", "2N2/630V", "VBUS", "#cap")
        draw.part("R5", "22R", "#cap", "CLAMP")
        for series, midpoint in enumerate(("#first", "#second")):
            draw.part(f"R{2 * series + 1}", "100K", "CLAMP", midpoint)
            draw.part(f"R{2 * series + 2}", "100K", "VBUS", midpoint)
        return draw

    def test_equivalent_resistance(self):
        match, = self.drawing().check("rcd_snubber_groups")
        self.assertEqual(match["refs"], ["R1", "R2", "R3", "R4"])
        self.assertEqual(match["topology"], "series_parallel")
        self.assertEqual(match["equivalent_ohms"], 100000)
        self.assertEqual(match["capacitance_F"], 2.2e-9)
        self.assertEqual(match["capacitor_series_resistance"]["equivalent_ohms"], 22)

    def test_reversed_positive_bus_clamp_is_rejected(self):
        self.assertEqual(self.drawing(reversed_diode=True).check("rcd_snubber_groups"), [])

    def test_unanchored_rc_branch_is_rejected(self):
        self.assertEqual(self.drawing(transformer=False).check("rcd_snubber_groups"), [])


class DriverTests(unittest.TestCase):
    def drawing(self, mode):
        draw = Drawing()
        draw.part("RY1", "relay", "ACL", "#heater", "#coil", "24V")
        draw.part("D1", "1N4148", ("A", "#coil"), ("K", "24V"))
        draw.part("Q2", "NPN", ("B", "#base2"), ("C", "#coil"), ("E", "#series"))
        draw.part("Q3", "NPN", ("B", "#base3"), ("C", "#series"), ("E", "GND"))
        draw.part("R1", "1K", "#base2", "CONTROL1")
        draw.part("R2", "1K", "#base3", "CONTROL2" if mode == "separate" else "CONTROL1")
        draw.part("R3", "47K", "#base2", "GND")
        draw.part("R4", "47K", "#base3", "GND")
        if mode == "upstream":
            draw.part("Q1", "NPN", ("B", "CONTROL_SOURCE"), ("C", "CONTROL1"), ("E", "GND"))
        else:
            draw.part("U1", "MCU", ("PA1", "CONTROL1"), ("PA2", "CONTROL2"), ("VSS", "GND"))
        return draw

    def test_shared_controller_pin(self):
        match, = self.drawing("shared").check("single_fault_control_chains")
        self.assertEqual(match["driver_refs"], ["Q2", "Q3"])
        self.assertEqual(match["status"], "shared_upstream_control_signal")
        self.assertEqual(match["shared_controller_pins"][0]["pin"], "PA1")

    def test_shared_upstream_transistor(self):
        match, = self.drawing("upstream").check("single_fault_control_chains")
        self.assertEqual(match["status"], "shared_upstream_control_signal")
        self.assertEqual(match["shared_upstream_driver_refs"], ["Q1"])
        self.assertEqual(match["shared_controller_pins"], [])

    def test_independent_signals_with_common_ground(self):
        match, = self.drawing("separate").check("single_fault_control_chains")
        self.assertEqual(match["status"], "separate_upstream_signals_observed")
        self.assertEqual(match["shared_upstream_nets"], [])
        self.assertEqual([[pin["pin"] for pin in stage["controller_pins"]] for stage in match["driver_stages"]],
                         [["PA1"], ["PA2"]])


class InterlockTests(unittest.TestCase):
    def drawing(self, feed):
        draw = Drawing()
        draw.part("SW11", "Micro Switch", ("COMMON", "MOTOR_SWITCHED"), ("NO", feed), kind="2")
        draw.part("D12", "forward rectifier", ("A", "MOTOR_SWITCHED"), ("K", "18VCC4"))
        draw.part("U13", "motor driver", ("VS", "18VCC4"), ("OUT1", "U"), ("OUT2", "V"), ("OUT3", "W"))
        draw.part("RY14", "coil with bypassed supply", ("A1", feed), ("A2", "GND"))
        draw.part("RY15", "coil with switched supply", ("A1", "18VCC4"), ("A2", "GND"))
        return draw

    def test_switched_load_and_coil_bypass(self):
        draw = self.drawing("18V")
        match, = draw.check("interlock_coverage_checks")
        self.assertEqual(match["status"], "relay_coil_supply_bypasses_interlock")
        self.assertEqual([rail["name"] for rail in match["covered_rails"]], ["MOTOR_SWITCHED", "18VCC4"])
        self.assertEqual(match["covered_rails"][1]["path_from_switched_contact"][0]["ref"], "D12")
        self.assertEqual(match["three_phase_load_refs"], ["U13"])
        self.assertEqual([row["ref"] for row in match["bypassed_relay_coils"]], ["RY14"])
        self.assertEqual([row["ref"] for row in match["covered_relay_coils"]], ["RY15"])

    def test_missing_feed_evidence(self):
        match, = self.drawing("UNKNOWN_SOURCE").check("interlock_coverage_checks")
        self.assertEqual(match["status"], "switch_feed_unresolved")
        self.assertEqual(match["bypassed_relay_coils"], [])

    def test_alternate_feed_prevents_coverage_claim(self):
        draw = self.drawing("18V")
        draw.part("D16", "bypass diode", ("A", "18V"), ("K", "18VCC4"))
        match, = draw.check("interlock_coverage_checks")
        self.assertEqual([rail["name"] for rail in match["covered_rails"]], ["MOTOR_SWITCHED"])
        self.assertEqual(match["covered_relay_coils"], [])
        self.assertEqual([row["ref"] for row in match["bypassed_relay_coils"]], ["RY14", "RY15"])


if __name__ == "__main__":
    unittest.main()
