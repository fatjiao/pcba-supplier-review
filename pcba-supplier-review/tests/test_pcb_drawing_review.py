"""Synthetic native PCB files, engineering witnesses and the full report hand-off."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from runpy import run_path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image
from altium_io import UNIT_MM
from pcb_drawing_fixture import write_pcb
from test_pcb_process_evidence import PcbStreams, region
import pcb_drawing_review as drawing
from feishu_workbook import read_workbook
from pcb_process_geometry import NATIVE


def primitive(layer, net, owner=65535, *coordinates, length=75):
    body = bytearray(length)
    body[0] = layer
    struct.pack_into("<HHH", body, 3, net, 65535, owner)
    struct.pack_into(f"<{len(coordinates)}i", body, 13, *(round(x / UNIT_MM) for x in coordinates))
    return body


def pad(owner, name, x, y, width=1, net=0, layer=1, hole=0):
    data = primitive(layer, net, owner, x, y, width, width, width, width, width, width, hole)
    data[49:52] = b"\x02" * 3
    return b"\x02", [bytes([len(name)]) + name.encode(), b"", b"", b"", data, b""]


def text(layer, x, y, label, owner=65535):
    data = primitive(layer, 65535, owner, x, y, length=125)
    data[41] = int(owner != 65535)
    return b"\x05", [data, bytes([len(label)]) + label.encode()]


def trace(net, a, b, width=0.2, layer=1):
    return b"\x04", [primitive(layer, net, 65535, *a, *b, width)]


def via(x, y, span=(1, 32)):
    data = primitive(74, 0, 65535, x, y, 0.65, 0.3)
    data[29:31] = bytes(span)
    return b"\x03", [data]


def body(owner, x, y):
    _, (data,) = region(57, [(x, y), (x+2, y), (x+2, y+2), (x, y+2)])
    struct.pack_into("<H", data, 7, owner)
    return b"\x0c", [data]


def fixture(order=(1, 32), parallel=False):
    pcb = PcbStreams(order)
    pcb.add("Nets6", [(b"", [f"|NAME={net}".encode()]) for net in ("PWR", "GND", "SW", "FB", "AUX")])
    pcb.add("BoardRegions", [region(56, [(0, 0), (40, 0), (40, 28), (0, 28)])])
    parts = [
        ("C1", "0805", 6, 1.5), ("C2", "0603", 11, 3), ("Q1", "MOSFET", 7, 9),
        ("EC1", "RADIAL", 11, 9), ("U1", "QFN", 20, 12), ("TP1", "TEST", 30, 7),
        ("TP2", "TEST", 32, 7), ("PC1", "OPTO", 26, 19), ("J1", "HEADER", 40, 9),
        ("MH1", "HOLE", 3, 19), ("U2", "QFN", 34, 13), ("U3", "QFN", 35, 13),
        ("HS1", "HEATSINK", 34, 13)]
    pcb.add("Components6", [(b"", [pcb.properties(dict(SOURCEDESIGNATOR=ref, PATTERN=pattern,
                                                        X=f"{x}mm", Y=f"{y}mm", LAYER="TOP"))])
                            for ref, pattern, x, y in parts])
    pcb.add("Pads6", [
        pad(0, "1", 5, 1.5), pad(0, "2", 7, 1.5, net=1),
        pad(1, "1", 11, 3), pad(1, "2", 11, 5, net=1),
        pad(2, "1", 7, 9), pad(3, "1", 11, 9),
        pad(4, "1", 20, 12), pad(4, "2", 21.1, 12, net=1), pad(4, "3", 22.31, 12, net=2),
        pad(5, "1", 30, 7, 1.2), pad(6, "1", 32, 7, 0.8),
        pad(7, "1", 24, 19, net=1), pad(7, "2", 28, 19), pad(8, "1", 40, 9),
        pad(9, "1", 3, 19, 3.2, 65535, 74, 3.2),
        pad(10, "1", 34, 14), pad(11, "1", 34.1, 14, net=1)])
    pcb.add("ComponentBodies6", [body(2, 6, 8), body(3, 9, 8), body(10, 33, 12), body(11, 34, 12),
                                 body(12, 33, 12)])
    pcb.add("Texts6", [text(33, 20, 12, "U1", 4), text(34, 20, 12, "OTHER"),
                       text(33, 30, 7, "+"), text(33, 0.5, 0.5, "LABEL")])
    pcb.add("Tracks6", [trace(0, (4, 16), (8, 16), 1.2), trace(0, (8, 16), (10, 16), 0.25),
                        trace(0, (4, 16), (8, 16), 1.2, 32),
                        trace(2, (25, 15), (25, 23)), trace(3, (25.8, 15), (25.8, 17)),
                        trace(4, (12, 20), (15, 20)), trace(4, (15, 20), (15, 22)),
                        trace(4, (15, 22), (12, 22)), trace(4, (12, 22), (12, 20)),
                        trace(1, (24, 19), (24.5, 19)),
                        *([trace(1, (5, 16), (5, 18), layer=2)] if len(order) > 2 else [])])
    vias = [via(6, 16), via(20, 20)]
    if parallel:
        vias.append(via(6.9, 16))
    pcb.add("Vias6", vias)
    pcb.add("Fills6", [(b"\x06", [primitive(1, 65535, 65535, 26, 18.8, 26.2, 19.2)])])
    _, (cut,) = region(56, [(18, 23), (22, 23), (22, 24), (18, 24)])
    fields = b"|KIND=0|ISBOARDCUTOUT=TRUE"
    cut[22:29] = fields
    struct.pack_into("<I", cut, 18, len(fields))
    pcb.add("Regions6", [(b"\x0b", [cut])])
    return pcb.streams


def plan():
    return {"power_nets": {"PWR": 3}, "minimum_copper_um": 35, "via": {"wall_um": 20},
            "loops": [{"track_records": [5, 6, 7, 8], "evidence": "合成闭合环路", "max_area_mm2": 5}],
            "v_cuts": [{"id": "score", "xy_mm": [[0, 6], [15, 6]], "evidence": "合成拼板图"}]}


def find(result, kind):
    return [(row, result["measurements"][row["id"]], result["witnesses"].get(row["id"]))
            for row in result["pcbReview"]["rows"] if result["measurements"][row["id"]]["kind"] == kind]


class DrawingChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.path = write_pcb(cls.root / "example.PcbDoc", fixture())
        cls.result = drawing.scan(cls.path, plan=plan())

    def test_board_outline_and_mounts(self):
        summary = self.result["boardSummary"]
        self.assertAlmostEqual(summary["width_mm"], 40)
        self.assertAlmostEqual(summary["height_mm"], 28)
        self.assertEqual(summary["copper_layer_count"], 2)
        self.assertEqual(summary["layer_names"], ["Top Layer", "Bottom Layer"])
        self.assertEqual((summary["npth"], summary["cutouts"], summary["mounting_holes"]), (1, 1, 1))
        self.assertEqual(summary["outside_outline"], ["J1"])
        row, data, hit = find(self.result, "outside_outline")[0]
        self.assertTrue(data["outside_outline"])
        self.assertEqual((hit["a"]["index"], hit["b"]["stream"]), (13, "BoardRegions"))
        self.assertIn("CTI", find(self.result, "manufacturing")[0][1]["missing"])

    def test_mlcc_axis_and_vcut(self):
        first, second = find(self.result, "mlcc-edge-clearance")
        self.assertEqual(len(first[2]["terminal_axis_mm"]), 2)
        self.assertAlmostEqual(first[2]["terminal_axis_mm"][0][1], first[2]["terminal_axis_mm"][1][1])
        self.assertEqual((first[0]["decision"], first[0]["priority"]), ("NG", "P0"))
        self.assertEqual(first[1]["orientation"]["edge"]["direction"], "parallel")
        self.assertEqual(second[1]["orientation"]["edge"]["direction"], "perpendicular")
        self.assertAlmostEqual(second[1]["min_edge_distance_mm"], 2.5, places=5)
        self.assertAlmostEqual(second[1]["min_v_cut_distance_mm"], 0.5, places=5)
        self.assertEqual(second[2]["b"]["stream"], "plan.v_cuts")
        altered = drawing.scan(self.path, plan={"mlcc": {"warn_mm": 0.2, "attention_mm": 1.2}})
        self.assertEqual([row["decision"] for row, _, _ in find(altered, "mlcc-edge-clearance")], ["关注", "OK"])

    def test_unpopulated_value_retains_measurement_and_needs_variant_confirmation(self):
        comments = [{"designator": ref, "comment": value}
                    for ref, value in [("C1", "NC/0805"), ("EC1", "DNP"), ("C2", "NC7")]]
        design = {"pcb": {"source": self.result["source"]}, "schematic": {"documents": [{"components": comments}]}}
        result = drawing.scan(self.path, design=design)
        first, second = find(result, "mlcc-edge-clearance")
        for row, data, hit in (first, find(result, "thermal")[0]):
            self.assertEqual((row["decision"], data["geometry_decision"], data["assembly_hint"]),
                             ("待确认", "NG", "SCH"))
            self.assertAlmostEqual(hit["measurement_mm"], 1, places=5)
        self.assertNotIn("assembly_hint", second[1])
        comments.append({"designator": "C1", "comment": "10nF"})
        self.assertEqual(find(drawing.scan(self.path, design=design), "mlcc-edge-clearance")[0][0]["decision"], "NG")

    def test_power_inductor_body_intersection_is_quantified(self):
        pcb = PcbStreams((1, 32))
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        parts = [("EC1", "RADIAL"), ("L1", "10uH/2.2A"), ("L2", "10uH/0.2A")]
        pcb.add("Components6", [(b"", [pcb.properties(dict(SOURCEDESIGNATOR=ref, PATTERN=pattern,
                                                           X="4mm", Y="4mm", LAYER="TOP"))])
                                for ref, pattern in parts])
        pcb.add("ComponentBodies6", [body(0, 3, 3), body(1, 4.5, 4.5), body(2, 3, 3)])
        result = drawing.scan(write_pcb(self.root / "coils.PcbDoc", pcb.streams))
        (row, data, hit), = find(result, "thermal")
        self.assertEqual((row["target"], row["decision"]), ("EC1 / L1", "NG"))
        self.assertAlmostEqual(data["overlap_mm2"], 0.25, places=5)
        self.assertIn("0.25000", hit["label"])
        self.assertIsNone(drawing.INDUCTOR_CURRENT.search("10uH/0.2A"))

    def test_repurposed_chip_footprint_respects_unique_value_and_explicit_override(self):
        values = [{"designator": "C1", "comment": "R/0R/0805"},
                  {"designator": "C2", "comment": "100nF/0603"}]
        design = {"pcb": {"source": self.result["source"]}, "schematic": {"documents": [{"components": values}]}}
        scan = drawing.scan(self.path, design=design)
        self.assertEqual([r["target"] for r, _, _ in find(scan, "mlcc-edge-clearance")], ["C2"])
        excluded, = scan["boardSummary"]["excluded_mlcc"]
        self.assertEqual((excluded["ref"], excluded["source"]), ("C1", "SCH"))
        explicit = drawing.scan(self.path, design=design, plan={"mlcc": {"refs": ["C1"]}})
        self.assertEqual(find(explicit, "mlcc-edge-clearance")[0][0]["target"], "C1")
        for value in ("0Ω", "RES 0R", "0R0/0805", "JUMPER", "电解电容"):
            self.assertIsNotNone(drawing.NON_MLCC_VALUE.search(value))
        self.assertIsNone(drawing.NON_MLCC_VALUE.search("1uF/16V/0603"))

    def test_heat_and_conservative_overlap(self):
        row, data, hit = find(self.result, "thermal")[0]
        self.assertEqual(row["decision"], "NG")
        self.assertEqual(data["distance_mm"], 1)
        self.assertEqual(hit["a"]["stream"], "ComponentBodies6")
        overlaps = find(self.result, "overlap")
        self.assertEqual(len(overlaps), 2)
        self.assertEqual({r["decision"] for r, _, _ in overlaps}, {"NG", "关注"})
        self.assertTrue(all("HS1" not in r["target"] for r, _, _ in overlaps))

    def test_current_and_connected_neck(self):
        row, data, hit = next(t for t in find(self.result, "ampacity") if t[2]["a"]["layer"] == "top")
        self.assertEqual((row["decision"], data["narrowest"]["record"]), ("NG", 1))
        self.assertGreater(data["ampacity"]["estimated_delta_t_c"], 10)
        self.assertAlmostEqual(data["min_width_mm"], 0.25, places=5)
        self.assertEqual(hit["a"]["index"], 1)
        neck, = find(self.result, "neck_down")
        self.assertEqual((neck[1]["narrow_record"], neck[1]["wide_record"]), (1, 0))
        self.assertAlmostEqual(neck[1]["xy_mm"][0], 8, places=5)

    def test_vias_only_where_both_faces_touch(self):
        row, info, hit = find(self.result, "via_transition")[0]
        self.assertEqual(row["decision"], "NG")
        self.assertTrue(info["insufficient"] and info["single_small_via"])
        self.assertEqual(info["via_count"], 1)
        self.assertEqual((hit["a"]["stream"], hit["a"]["index"]), ("Vias6", 0))
        self.assertAlmostEqual(info["vias"][0]["min_ring_mm"], 0.175, places=5)
        pcb = write_pcb(self.root / "multi.PcbDoc", fixture(parallel=True))
        _, data, hit = find(drawing.scan(pcb, plan=plan()), "via_transition")[0]
        self.assertEqual(data["via_count"], 2)
        self.assertEqual(len(hit["via_group"]), 2)
        self.assertFalse(data["single_small_via"])
        self.assertAlmostEqual(data["total_estimated_a"], 2 * info["total_estimated_a"])

    def test_no_copper_or_via_thickness_assumptions(self):
        auto = drawing.scan(self.path)
        self.assertEqual(find(auto, "ampacity")[0][0]["decision"], "待确认")
        row, data, _ = next(t for t in find(auto, "via_transition") if t[0]["target"] == "PWR")
        self.assertEqual(row["decision"], "关注")
        self.assertIsNone(data["total_estimated_a"])
        self.assertIn("V-Cut", find(auto, "manufacturing")[0][1]["missing"])

    def test_loop_and_inner_signals(self):
        row, loop, _ = find(self.result, "loop-area")[0]
        self.assertAlmostEqual(loop["projected_area_mm2"], 6, places=4)
        self.assertEqual(row["decision"], "NG")
        self.assertEqual(find(self.result, "inner-layer-clearance")[0][1]["status"], "not_applicable_2_layer")
        path = write_pcb(self.root / "layers.PcbDoc", fixture(order=(1, 2, 3, 32)))
        layers = find(drawing.scan(path), "inner-layer-clearance")
        self.assertEqual(len(layers), 2)
        self.assertAlmostEqual(layers[0][1]["min_clearance_mm"], 0.575, places=5)
        self.assertEqual(layers[0][2]["a"]["layer"], "mid1")

    def test_emi_floating_isolation_and_same_layer_gap(self):
        entries = find(self.result, "isolation_crossing")
        self.assertEqual({d["net"] for _, d, _ in entries}, {None, "SW"})
        self.assertEqual([h["a"]["stream"] for _, d, h in entries if d["floating_candidate"]], ["Fills6"])
        row, data, _ = find(self.result, "sensitive_clearance")[0]
        self.assertAlmostEqual(data["distance_mm"], 0.6, places=5)
        self.assertEqual(row["decision"], "关注")
        custom = drawing.scan(self.path, plan={"isolation_refs": [], "sensitive_clearance_mm": 0.5,
            "isolation_bands": [{"id": "zone", "xy_mm": [[24, 15], [26, 15], [26, 16], [24, 16]],
                                 "allowed_nets": ["SW"], "evidence": "合成隔离带"}]})
        self.assertEqual(find(custom, "isolation_crossing")[0][1]["net"], "FB")
        self.assertEqual(find(custom, "sensitive_clearance")[0][0]["decision"], "OK")

    def test_mask_overlay_anchor_and_tp(self):
        _, data, hit = find(self.result, "mask_bridge")[0]
        self.assertAlmostEqual(data["distance_mm"], 0.1, places=5)
        self.assertEqual(len(data["pairs"]), 2)
        self.assertEqual(hit["a"]["index"], 6)
        self.assertEqual([h["a"]["index"] for _, _, h in find(self.result, "silk_on_pad")], [0, 2])
        tp = find(self.result, "test_points")[0][1]
        self.assertEqual(tp["count"], 2)
        self.assertAlmostEqual(tp["min_pitch_mm"], 2, places=5)
        self.assertAlmostEqual(tp["min_diameter_mm"], 0.8, places=5)
        result = drawing.scan(self.path, plan={"mask": {"covered_pad_records": [6, 9]}})
        self.assertEqual(find(result, "mask_bridge")[0][0]["decision"], "关注")
        self.assertEqual(find(result, "silk_on_pad")[0][0]["decision"], "OK")
        self.assertTrue(all(not d["reviewed"] for _, d, _ in find(self.result, "visual_review")))

    def test_unsupported_inner_pad_does_not_hide_bottom_land(self):
        pcb = PcbStreams([1, 2, 3, 32])
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        pcb.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=U1|LAYER=BOTTOM|X=5mm|Y=5mm"])])
        through = pad(0, "1", 5, 5, layer=74, hole=0.3)
        data = through[1][4]
        data[60], data[62], data[50] = 1, 1, 255  # Plated, separate inner stack, unsupported inner shape.
        pcb.add("Pads6", [through, pad(0, "2", 6.1, 5, layer=32, net=1)])
        pcb.add("Texts6", [text(33, 5, 5, "TOP"), text(34, 5, 5, "BOT")])
        result = drawing.scan(write_pcb(self.root / "partial-stack.PcbDoc", pcb.streams))
        for layer in ("mid1", "mid2"):
            self.assertTrue(any(f"Pads6[0] {layer}" in s for s in result["warnings"]))
        self.assertEqual(find(result, "coverage")[0][0]["decision"], "待确认")
        self.assertEqual({(h["b"]["layer"], h["b"]["index"]) for _, _, h in find(result, "silk_on_pad")},
                         {("top", 0), ("bottom", 0)})
        row, info, hit = find(result, "mask_bridge")[0]
        self.assertEqual((row["decision"], hit["a"]["layer"], hit["b"]["layer"]), ("NG", "bottom", "bottom"))
        self.assertAlmostEqual(info["distance_mm"], 0.1, places=5)

    def test_unavailable_pairs_cannot_pass(self):
        pcb = PcbStreams([1, 32])
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        pcb.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=TP1|LAYER=TOP|X=4mm|Y=4mm"])])
        pcb.add("Pads6", [pad(0, "1", 4, 4), pad(0, "2", 7, 4)])
        pcb.add("Texts6", [text(33, 4, 4, " "), text(34, 4, 4, "BOTTOM")])
        result = drawing.scan(write_pcb(self.root / "same-net.PcbDoc", pcb.streams))
        for kind in ("mask_bridge", "silk_on_pad", "overlap", "test_points"):
            with self.subTest(kind=kind):
                self.assertEqual(find(result, kind)[0][0]["decision"], "待确认")
        self.assertEqual(find(result, "mask_bridge")[0][1]["comparable_groups"], 0)
        self.assertEqual(find(result, "silk_on_pad")[0][1]["comparable_texts"], 0)
        self.assertIsNone(find(result, "test_points")[0][1]["min_pitch_mm"])

    def test_no_copper_in_isolation_review_and_valid_negative_control(self):
        pcb = PcbStreams([1, 32])
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        pcb.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=PC1|LAYER=BOTTOM|X=5mm|Y=5mm"])])
        pcb.add("Pads6", [pad(0, "1", 4, 5, layer=32), pad(0, "2", 6, 5, net=1, layer=32)])
        pcb.add("Texts6", [text(34, 8, 5, "SIDE")])
        result = drawing.scan(write_pcb(self.root / "pads-only.PcbDoc", pcb.streams))
        row, _, hit = find(result, "isolation_crossing")[0]
        self.assertEqual((row["decision"], hit["a"]["layer"]), ("待确认", "bottom"))
        self.assertEqual(find(result, "mask_bridge")[0][0]["decision"], "OK")
        self.assertEqual(find(result, "silk_on_pad")[0][0]["decision"], "OK")
        pcb.add("Tracks6", [trace(1, (8, 8), (9, 8), layer=32)])
        control = drawing.scan(write_pcb(self.root / "with-trace.PcbDoc", pcb.streams))
        self.assertEqual(find(control, "isolation_crossing")[0][0]["decision"], "OK")

    def test_opposite_faces_do_not_supply_comparable_pairs(self):
        pcb = PcbStreams([1, 32])
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        pcb.add("Components6", [(b"", [b"|SOURCEDESIGNATOR=TP1|LAYER=TOP|X=3mm|Y=4mm"]),
                                (b"", [b"|SOURCEDESIGNATOR=TP2|LAYER=BOTTOM|X=6mm|Y=4mm"])])
        pcb.add("Pads6", [pad(0, "1", 3, 4), pad(1, "1", 6, 4, net=1, layer=32)])
        result = drawing.scan(write_pcb(self.root / "opposite.PcbDoc", pcb.streams))
        for kind in ("mask_bridge", "overlap", "test_points"):
            self.assertEqual(find(result, kind)[0][0]["decision"], "待确认")
        self.assertEqual(find(result, "test_points")[0][1]["readable_count"], 2)

    def test_invalid_inputs_and_same_version(self):
        for invalid in ([], {"unknown": True}, {"power_nets": ["MISSING"]}, {"mlcc": {"refs": ["C999"]}},
                        {"mask": {"covered_pad_records": [888]}}, {"thermal": {"warn_mm": 5}},
                        {"via": {"wall_um": False}}, {"v_cuts": [{"id": "x", "xy_mm": [[0, 0], [4, 0]]}]},
                        {"loops": [{"track_records": [0, 1], "evidence": "synthetic"}]}):
            with self.subTest(plan=invalid), self.assertRaises(ValueError):
                drawing.scan(self.path, plan=invalid)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            drawing.scan(self.path, design={"pcb": {"source": {"sha256": "wrong"}}})
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            drawing.main(["--pcb", str(self.path), "--out", str(self.path)])

    def test_cli_native_to_verified_workbook(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            config, source, evidence = (root / f"{name}.json" for name in ("plan", "design", "evidence"))
            config.write_text(json.dumps(plan()), encoding="utf-8")
            source.write_text(json.dumps({"pcb": NATIVE.read_pcb(self.path)}), encoding="utf-8")
            fragment, summary = root / "fragment.json", root / "summary.json"
            proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "pcb_drawing_review.py"),
                                   "--pcb", str(self.path), "--plan", str(config), "--design", str(source),
                                   "--out", str(evidence), "--figures-dir", str(root / "views"),
                                   "--render-overview", "--review-out", str(fragment), "--summary-out", str(summary)],
                                  capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            info = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(proc.stdout), info["summary"])
            self.assertEqual(json.loads(summary.read_text(encoding="utf-8")), info["summary"])
            self.assertLess(len(proc.stdout), 600)
            review = json.loads(fragment.read_text(encoding="utf-8"))["pcbReview"]
            self.assertEqual(review, info["pcbReview"])
            self.assertEqual(len(info["summary"]["categories"]), 6)
            self.assertEqual({r["id"] for r in review["rows"] if r["decision"] in {"NG", "关注", "待确认"}
                              and r["id"] in info["witnesses"]}, {f["rowId"] for f in review["figures"] if "rowId" in f})
            for side in ("top", "bottom"):
                with Image.open(root / "views" / f"overview_{side}.png") as image:
                    self.assertEqual(max(image.size), 4096)
            output = root / "drawing.xlsx"
            build = run_path(str(SCRIPTS / "build-review.py"))
            report = build["workbook_report"]({"pcbReview": review}, root, pcb_review_only=True, with_dashboard=True)
            with redirect_stdout(StringIO()):
                build["export_report"](report, output)
            sheets = read_workbook(output)
            self.assertEqual(len(sheets), 2)
            self.assertEqual(len(sheets[1]["embedded_images"]), len(review["figures"]))
            self.assertFalse(sheets[1]["warnings"])
