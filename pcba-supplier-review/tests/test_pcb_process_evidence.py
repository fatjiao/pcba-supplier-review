"""Known-answer manufacturing and native layer geometry checks for FB-20."""

from io import BytesIO
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from altium_io import UNIT_MM
from pcb_geometry import Copper
from pcb_process_evidence import measure, measure_ampacity
from pcb_process_geometry import (mlcc_distances, positive_layer_clearance, read_inner_layer_clearance,
                                  read_mlcc_edge_clearance, vcut_axes)
from shapely.geometry import box


def track(index, start, end, width=0.5, layer="top"):
    return {"record": index, "offset": index * 10, "layer": layer,
            "start": start, "end": end, "width_mm": width}


class TraceEvidenceTests(unittest.TestCase):
    def test_ampacity_known_external_and_internal_answers(self):
        args = {"kind": "ipc2152-ampacity", "width_mm": 1, "minimum_copper_um": 35,
                "current_a": 2, "max_delta_t_c": 10}
        row = measure_ampacity({**args, "layer": "external"}, {})
        self.assertAlmostEqual(row["max_current_a"], 2.3915621991)
        self.assertAlmostEqual(row["estimated_delta_t_c"], 6.6606850456)
        self.assertAlmostEqual(row["estimated_temp_c"], 31.6606850456)
        self.assertEqual(row["status"], "pass")
        inside = measure_ampacity({**args, "layer": "internal"}, {})
        self.assertAlmostEqual(inside["max_current_a"], 1.1957810995)
        self.assertEqual(inside["status"], "fail")
        warn = measure_ampacity({**args, "layer": "external", "current_a": 2.2}, {})
        self.assertEqual(warn["status"], "warn")

    def test_ampacity_tracks_target_only_and_bad_input(self):
        args = {"track_records": [1, 2], "minimum_copper_um": 35, "max_delta_t_c": 20}
        tracks = {1: track(1, (0, 0), (3, 0), 0.5, "mid1"), 2: track(2, (3, 0), (3, 2), 0.25, "mid1")}
        row = measure_ampacity(args, tracks)
        self.assertEqual((row["layer"], row["width_mm"], row["status"]), ("internal", 0.25, "reference_only"))
        self.assertIsNone(row["estimated_temp_c"])
        with self.assertRaisesRegex(ValueError, "layer"):
            measure_ampacity({**args, "layer": "external"}, tracks)
        with self.assertRaisesRegex(ValueError, "minimum_copper_um"):
            measure_ampacity({**args, "minimum_copper_um": True}, tracks)

    def test_rectangle_loop_area_and_legacy_section(self):
        points = [(0, 0), (3, 0), (3, 2), (0, 2), (0, 0)]
        tracks = {index: track(index, a, b) for index, (a, b) in enumerate(zip(points, points[1:]))}
        plan = {"kind": "loop-area", "track_records": list(tracks), "evidence": "Known CAD rectangle"}
        result = measure(plan, tracks)
        self.assertEqual(result["projected_area_mm2"], 6)
        self.assertEqual(result["loop_points_mm"], points)
        with self.assertRaisesRegex(ValueError, "未闭合"):
            measure({**plan, "track_records": [0, 1, 2]}, tracks)
        section = measure({**plan, "kind": "trace-section", "minimum_copper_um": 35}, tracks)
        self.assertAlmostEqual(section["section_input_mm2"], 0.0175)


class MlccTests(unittest.TestCase):
    def test_pad_body_board_and_vcut_distances(self):
        outline = box(0, 0, 10, 10)
        pad = Copper("top", None, "C1", "1", "Pads6", 7, 37, box(2, 4, 3, 5))
        body = Copper("top", None, "C1", None, "ComponentBodies6", 9, 55, box(1.5, 4, 3.5, 5))
        lines = vcut_axes([{"id": "score", "xy_mm": [[4, 0], [4, 10]], "evidence": "Fixture panel drawing"}])
        result = mlcc_distances(outline, [pad, body], lines, 1, 3)
        self.assertEqual(result["min_edge_distance_mm"], 1.5)
        self.assertEqual(result["min_v_cut_distance_mm"], 0.5)
        self.assertEqual(result["min_stress_distance_mm"], 0.5)
        self.assertEqual(result["status"], "warn")
        self.assertEqual(result["edge_witness"]["component_anchor"]["stream"], "ComponentBodies6")
        self.assertEqual(result["v_cut_witness"]["boundary_xy_mm"][0], 4)
        self.assertEqual(mlcc_distances(outline, [pad], [], 2, 3)["status"], "attention")

    def test_overhang_and_unsourced_vcut(self):
        pad = Copper("top", None, "C1", "1", "Pads6", 7, 37, box(-0.5, 4, 1, 5))
        row = mlcc_distances(box(0, 0, 10, 10), [pad], [], 2, 3)
        self.assertTrue(row["outside_outline"])
        self.assertEqual(row["min_edge_distance_mm"], 0)
        outside = Copper("top", None, "C1", "1", "Pads6", 7, 37, box(-7, 4, -6, 5))
        row = mlcc_distances(box(0, 0, 10, 10), [outside], [], 2, 3)
        self.assertTrue(row["outside_outline"])
        self.assertEqual(row["min_edge_distance_mm"], 6)
        self.assertEqual(row["status"], "warn")
        with self.assertRaisesRegex(ValueError, "evidence"):
            vcut_axes([{"id": "score", "xy_mm": [[4, 0], [4, 10]]}])

    def test_auto_detected_mlcc_with_missing_second_pad(self):
        ole = PcbStreams([1, 32])
        ole.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=C4|PATTERN=0805C|LAYER=TOP|X=5mm|Y=5mm"])])
        ole.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        ole.add("Pads6", [smd_pad(0, "1", 1), smd_pad(0, "2", 0)])
        with patch("pcb_process_geometry.olefile.OleFileIO", return_value=ole), patch(
            "pcb_process_geometry.NATIVE.text_evidence"
        ):
            result = read_mlcc_edge_clearance("known.PcbDoc", {"kind": "mlcc-edge-clearance"})
        self.assertEqual(result["candidate_count"], 1)
        row = result["components"][0]
        self.assertEqual((row["ref"], row["pad_count"], row["status"]), ("C4", 1, "insufficient_geometry"))
        self.assertIn("Pads6[1]: missing copper land", row["issues"])


class PcbStreams:
    """Minimal in-memory equivalent of the OLE stream interface."""

    def __init__(self, order):
        self.streams = {}
        board = {}
        for a, b in zip(order, order[1:]):
            board[f"LAYER{a}NEXT"] = str(b)
            board[f"LAYER{b}PREV"] = str(a)
        board["PLANE1NETNAME"] = "GND"
        self.add("Board6", [(b"", [self.properties(board)])])
        self.add("Components6", [])
        self.add("Nets6", [(b"", [b"|NAME=SIGNAL"]), (b"", [b"|NAME=GND"])])
        self.add("Pads6", [])

    @staticmethod
    def properties(fields):
        return "".join(f"|{key}={value}" for key, value in fields.items()).encode()

    def add(self, stream, rows):
        self.streams[f"{stream}/Header"] = struct.pack("<I", len(rows))
        self.streams[f"{stream}/Data"] = b"".join(prefix + b"".join(struct.pack("<I", len(value)) + value
                                                                for value in blocks) for prefix, blocks in rows)

    def exists(self, stream):
        return stream in self.streams

    def openstream(self, stream):
        return BytesIO(self.streams[stream])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def via(location, span):
    data = bytearray(75)
    data[0] = 74
    struct.pack_into("<HHH", data, 3, 0, 65535, 65535)
    struct.pack_into("<4i", data, 13, *(round(value / UNIT_MM) for value in (*location, 0.4, 0.2)))
    data[29:31] = bytes(span)
    return b"\x03", [data]


def smd_pad(owner, name, width):
    data = bytearray(75)
    data[0] = 1
    struct.pack_into("<HHH", data, 3, 0, 65535, owner)
    struct.pack_into("<4i", data, 13, *(round(value / UNIT_MM) for value in (5, 5, width, width)))
    data[49] = 2
    name = name.encode()
    return b"\x02", [bytes([len(name)]) + name, b"", b"", b"", data, b""]


def region(layer, shell, hole=None):
    fields = b"|KIND=0"
    data = bytearray(22)
    data[0] = layer
    struct.pack_into("<HHH", data, 3, 65535, 0, 65535)
    struct.pack_into("<H", data, 14, int(hole is not None))
    struct.pack_into("<I", data, 18, len(fields))
    data += fields
    for ring in (shell, hole) if hole is not None else (shell,):
        data += struct.pack("<I", len(ring))
        for x, y in ring:
            data += struct.pack("<dd", x / UNIT_MM, y / UNIT_MM)
    return b"\x0b", [data]


class InnerLayerTests(unittest.TestCase):
    @staticmethod
    def scan(ole):
        with patch("pcb_process_geometry.olefile.OleFileIO", return_value=ole):
            return read_inner_layer_clearance("known.PcbDoc", {"kind": "inner-layer-clearance"})

    def test_two_layer_board(self):
        result = self.scan(PcbStreams([1, 32]))
        self.assertEqual(result["layer_count_detected"], 2)
        self.assertEqual(result["status"], "not_applicable_2_layer")
        self.assertIsNone(result["min_clearance_mm"])

    def test_saved_inner_pour_antipad_and_blind_via_span(self):
        ole = PcbStreams([1, 2, 3, 32])
        ole.add("Vias6", [via((0, 0), (1, 2)), via((0, 0), (3, 32))])
        ole.add("Polygons6", [(b"", [b"|NET=1|LAYER=MID1|OBEYPOLYGONCUTOUT=TRUE"])])
        ole.add("Regions6", [region(2, [(-3, -3), (3, -3), (3, 3), (-3, 3)],
                                     [(-0.65, -0.65), (0.65, -0.65), (0.65, 0.65), (-0.65, 0.65)])])
        result = self.scan(ole)
        self.assertEqual(result["layer_count_detected"], 4)
        first, second = result["layers"]
        self.assertEqual((first["id"], first["plated_contact_count"], first["status"]), (2, 1, "measured"))
        self.assertAlmostEqual(first["min_clearance_mm"], 0.45, places=5)
        self.assertAlmostEqual(first["min_antipad_clearance_mm"], 0.45, places=5)
        self.assertAlmostEqual(first["antipad_witness"]["drill_to_copper_mm"], 0.55, places=5)
        self.assertEqual(first["antipad_witness"]["copper"]["net"], "GND")
        self.assertEqual((second["id"], second["plated_contact_count"], second["status"]),
                         (3, 1, "no_comparable_copper"))

    def test_negative_plane_nominal_radial_rule(self):
        ole = PcbStreams([1, 39, 32])
        ole.add("Vias6", [via((0, 0), (1, 32))])
        rule = b"|RULEKIND=PlaneClearance|SCOPE1EXPRESSION=All|SCOPE2EXPRESSION=All|ENABLED=TRUE|CLEARANCE=20mil"
        ole.add("Rules6", [(b"\0\0", [rule])])
        result = self.scan(ole)
        plane = result["layers"][0]
        self.assertEqual((plane["id"], plane["kind"], plane["status"]), (39, "plane", "nominal_antipad_rule_only"))
        self.assertAlmostEqual(plane["rule_nominal_antipad_mm"], 0.508)
        self.assertIsNone(plane["min_antipad_clearance_mm"])
        self.assertEqual(result["status"], "partial")

    def test_unassigned_copper_does_not_override_named_gap(self):
        contact = Copper(2, "PWR", None, None, "Vias6", 0, 0, box(0, 0, 1, 1))
        named = Copper(2, "GND", None, None, "Tracks6", 1, 10, box(2, 0, 3, 1))
        unnamed = Copper(2, None, None, None, "Regions6", 2, 20, box(0.5, 0, 0.8, 1))
        result = positive_layer_clearance([(contact, box(0.4, 0.4, 0.6, 0.6))], [contact, named, unnamed])
        self.assertEqual(result["min_clearance_mm"], 1)
        self.assertEqual(result["unassigned_net_candidate"]["distance_mm"], 0)


if __name__ == "__main__":
    unittest.main()
