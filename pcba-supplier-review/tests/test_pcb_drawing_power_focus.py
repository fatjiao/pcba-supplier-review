"""Synthetic checks for choosing exposed trace widths and power networks."""

from math import ceil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pcb_drawing_fixture import write_pcb
from altium_io import UNIT_MM
from pcb_drawing_review import POWER_RE, scan
from test_pcb_drawing_review import find, pad, primitive, trace, via
from test_pcb_process_evidence import PcbStreams, region


def inspect(traces, pads=(), vias=(), fills=()):
    board = PcbStreams((1, 32))
    board.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
    board.add("Nets6", [(b"", [b"|NAME=DRIVE_PWM_12V"]), (b"", [b"|NAME=AUX"])])
    board.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=J1|LAYER=TOP|X=5mm|Y=5mm"])])
    board.add("Pads6", pads)
    board.add("Tracks6", traces)
    board.add("Vias6", vias)
    board.add("Fills6", fills)
    with TemporaryDirectory() as tmp:
        pcb = write_pcb(Path(tmp) / "width.PcbDoc", board.streams)
        # Explicit plans can still select logic signals for inspection.
        return scan(pcb, plan={"power_nets": {"DRIVE_PWM_12V": 1}, "minimum_copper_um": 35})


class PowerScreening(unittest.TestCase):
    def test_via_group_grid_rounding_does_not_split_a_shared_transition(self):
        traces = [trace(0, (2, 5), (9, 5), 1.2, side) for side in (1, 32)]
        x = round(4 / UNIT_MM) * UNIT_MM
        separation = ceil(1.5 / UNIT_MM) * UNIT_MM
        for extra, expected in [(0, [3]), (2 * UNIT_MM, [2, 1])]:
            result = inspect(traces, vias=[via(x, 5), via(x + 0.75, 5), via(x + separation + extra, 5)])
            groups = find(result, "via_transition")
            self.assertEqual([g[1]["via_count"] for g in groups], expected)
            self.assertEqual(groups[0][1]["shared_tracks"], {"top": [0], "bottom": [1]})
            self.assertFalse(groups[0][1]["single_small_via"])

    def test_voltage_suffixes_and_phase_polarity(self):
        for name in ("12V_ADC", "ADC1_3V3", "DRIVE_PWM_12V", "SPEED_FG_3V3", "PHASE-L", "A-L", "CLK_N"):
            self.assertIsNone(POWER_RE.search(name), name)
        for name in ("VDD", "GND", "AC-L", "AC_N", "ACN", "L", "N", "L2", "L_IN", "12V", "AUX_3V3", "SW"):
            self.assertIsNotNone(POWER_RE.search(name), name)

    def test_hidden_stub_does_not_mask_uncovered_arm(self):
        result = inspect([trace(0, (2, 4), (5, 4), 2),
                          trace(0, (5, 4), (5, 4.3), 0.15),
                          trace(0, (5, 4), (9, 4), 0.6)])
        (_, width, _), = find(result, "ampacity")
        self.assertAlmostEqual(width["raw_min_width_mm"], 0.15, places=5)
        self.assertAlmostEqual(width["min_width_mm"], 0.6, places=5)
        self.assertEqual(width["ampacity"]["track_records"], [2])
        covered, = width["covered_tracks"]
        self.assertEqual((covered["record"], covered["covered_by"]["stream"], covered["covered_by"]["index"]),
                         (1, "Tracks6", 0))
        (_, neck, hit), = find(result, "neck_down")
        self.assertEqual((neck["narrow_record"], neck["wide_record"]), (2, 0))
        self.assertAlmostEqual(hit["from_mm"], 2, places=5)
        self.assertAlmostEqual(hit["measurement_mm"], 0.6, places=5)

    def test_fully_covered_layer_still_matches_via(self):
        result = inspect([trace(0, (5, 5), (5.4, 5), 0.2), trace(0, (5, 5), (8, 5), 1, 32)],
                         pads=[pad(0, "1", 5, 5, 2)], vias=[via(5, 5)])
        row, info, hit = next(t for t in find(result, "ampacity") if t[2]["a"]["layer"] == "top")
        self.assertEqual(row["decision"], "待确认")
        self.assertIsNone(info["min_width_mm"])
        self.assertNotIn("ampacity", info)
        self.assertEqual(hit["b"]["stream"], "Pads6")
        self.assertEqual(info["covered_tracks"][0]["covered_by"]["index"], 0)
        self.assertFalse(find(result, "neck_down"))
        (_, transition, _), = find(result, "via_transition")
        self.assertEqual(transition["vias"][0]["tracks"], {"top": [0], "bottom": [1]})

    def test_nearby_via_on_common_fill_is_evidence_only(self):
        traces = [trace(0, (3, 5), (5, 5), 1.2), trace(0, (3, 5), (8, 5), 1.2, 32)]
        vias = [via(5, 5), via(6.2, 5)]
        for net, count in ((0, 1), (1, 0)):
            fills = [(b"\x06", [primitive(1, net, 65535, 4, 4, 7, 6)])]
            (_, data, hit), = find(inspect(traces, vias=vias, fills=fills), "via_transition")
            self.assertEqual(data["via_count"], 1)
            self.assertEqual(len(data["pour_neighbours"]), count)
            self.assertEqual(len(hit.get("via_neighbours", [])), count)
            if count:
                self.assertEqual(data["pour_neighbours"][0]["shared"]["top"], [["Fills6", 0]])

    def test_partial_coverage_other_nets_layers_and_pours_do_not_hide_tracks(self):
        result = inspect([trace(0, (3, 5), (7, 5), 0.3), trace(0, (3, 5), (7, 5), 0.3),
                          trace(0, (3, 5), (7, 5), 1, 32), trace(1, (3, 5), (7, 5), 2)],
                         pads=[pad(0, "1", 5, 5, 4)],
                         fills=[(b"\x06", [primitive(1, 0, 65535, 1, 1, 10, 10)])])
        _, data, _ = next(t for t in find(result, "ampacity") if t[2]["a"]["layer"] == "top")
        self.assertFalse(data["covered_tracks"])
        self.assertAlmostEqual(data["min_width_mm"], 0.3, places=5)

    def test_two_adjacent_lands_cannot_jointly_suppress_a_trace(self):
        result = inspect([trace(0, (3.5, 5), (6.5, 5), 0.2)],
                         pads=[pad(0, "1", 4, 5, 2.2), pad(0, "2", 6, 5, 2.2)])
        (_, data, _), = find(result, "ampacity")
        self.assertFalse(data["covered_tracks"])
        self.assertAlmostEqual(data["min_width_mm"], 0.2, places=5)
