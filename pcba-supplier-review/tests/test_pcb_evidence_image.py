"""Local finding images for Sheet 4 (FB-28)."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageColor, ImageDraw
from shapely.geometry import Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pcb_evidence_image as renderer
from pcb_geometry import Copper, Opening


class EvidenceImages(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.pcb = Path(work.name) / "example.PcbDoc"
        self.directory = Path(work.name) / "figures"
        self.pcb.write_bytes(b"synthetic geometry fixture")
        self.board = box(10, 20, 110, 80)
        self.slot = Opening("slot-1", box(44, 38, 50, 46), "Regions6", 5, 100)
        self.a = Copper("top", "DEMO_PRIMARY_COPPER", "J4", "1", "Pads6", 7, 1000, box(40, 41, 43, 43))
        self.b = Copper("top", "DEMO_RET", None, None, "Tracks6", 17, 1600, box(51, 41, 54, 43))
        self.back = Copper("bottom", "SECOND", "K1", "2", "Pads6", 20, 1900, box(51, 41, 54, 43))
        self.placements = [dict(source_ref=ref, component_designator=None, layer=layer, xy_mm=xy)
                           for ref, layer, xy in (("J4", "TOP", [42, 42]), ("D1", "Top Layer", [46, 44]),
                                                 ("C2", "TopLayer", [49, 44]), ("K1", "BottomLayer", [52, 42]),
                                                 ("R999", "TopLayer", [10, 20]))]
        self.geometry = {"pcb": renderer.source(self.pcb), "geometry": {}}

    def build(self, rows, witnesses):
        with (
            patch.object(renderer, "read_native",
                         return_value=([self.a, self.b, self.back], self.board, [self.slot], [], 0, [])),
            patch.object(renderer, "read_placements", return_value=(self.placements, None)),
            patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=ImageDraw.ImageDraw.text) as text,
        ):
            figures = renderer.build_figures(self.pcb, self.geometry, rows, witnesses, self.directory)
        return figures, [call.args[2] for call in text.call_args_list if len(call.args) >= 3]

    def anchors(self, target=None):
        return {"a": self.a.anchor(Point(43, 42)), "b": (target or self.b).anchor(Point(51, 42))}

    def test_same_face_bends_labels_scale_and_board_minimap(self):
        path = [[43, 42], [44, 46], [50, 46], [51, 42]]
        rows = [{"id": "around", "status": "NG", "measured": 10.325, "lowerBound": True},
                {"id": "air", "status": "OK", "amber": True, "measured": 8},
                {"id": "normal", "status": "OK", "amber": False},
                {"id": "missing", "status": "NG"}]
        figures, labels = self.build(rows, {
            "around": ("creepage", {**self.anchors(), "continuous_surface": False,
                                   "xy_path_mm": path, "upper_bound_mm": 14.246, "supplemental": True}),
            "air": ("clearance", {**self.anchors(), "mm": 8}),
            "normal": ("clearance", self.anchors()),
            "missing": ("clearance", {**self.anchors(), "a": {"layer": "top", "xy_mm": [float("nan"), 42]}}),
        })
        self.assertEqual([figure["rowId"] for figure in figures], ["around", "air"])
        for figure in figures:
            self.assertEqual(figure["inlineLabel"], "J4-1 → DEMO_RET (33.0, 22.0) [top]")
            self.assertIn("DEMO_PRIMARY_COPPER", figure["source"])
            self.assertIn("Pads6 #7 @1000", figure["source"])
            self.assertIn("Tracks6 #17 @1600", figure["source"])
        self.assertIn("≥10.325 mm  |  Path ≤14.246 mm", labels)
        self.assertIn("8.000 mm", labels)
        self.assertIn("J4", labels)
        self.assertIn("D1", labels)
        self.assertIn("C2", labels)
        self.assertNotIn("R999", labels)
        self.assertIn("Board", labels)
        red = ImageColor.getrgb(renderer.PATH_COLOR)
        panel = (24, 120, 759, 448)
        viewport = renderer.viewport_for([*path, [42, 42], [46, 44], [49, 44]], panel)
        to_pixel, _ = renderer.pixel_transform(viewport.bounds, panel)
        with Image.open(figures[0]["path"]) as png:
            self.assertEqual(png.format, "PNG")
            self.assertEqual(png.size, (960, 500))
            self.assertEqual(png.getpixel(tuple(map(round, to_pixel((47, 46))))), red)
            self.assertNotEqual(png.getpixel(tuple(map(round, to_pixel((47, 42))))), red)
            crop = png.crop(panel)
            colors = {color for _, color in crop.getcolors(crop.width * crop.height)}
            self.assertIn(ImageColor.getrgb(renderer.A_COLOR), colors)
            self.assertIn(ImageColor.getrgb(renderer.B_COLOR), colors)
            mini_map = png.crop((785, 213, 936, 302))
            self.assertIn(red, {color for _, color in mini_map.getcolors(mini_map.width * mini_map.height)})

    def test_cross_face_routes_and_endpoint_only_witness(self):
        anchors = self.anchors(self.back)
        crossed = {
            "a": {"anchor": anchors["a"], "xy_path_mm": [[43, 42], [45, 47]]},
            "b": {"anchor": anchors["b"], "xy_path_mm": [[51, 42], [45, 47]]},
            "top_xy_path_mm": [[43, 42], [44, 46], [45, 47]],
            "bottom_xy_path_mm": [[45, 47], [51, 42]],
            "boundary_id": "board-cutout-3",
            "upper_bound_mm": 15.125,
        }
        figures, labels = self.build(
            [{"id": "across", "status": "NG"}, {"id": "lower-only", "status": "NG", "lower_bound_mm": 8.125}],
            {"across": ("creepage", crossed), "lower-only": ("creepage", {**anchors, "location_only": True})},
        )
        self.assertEqual(len(figures), 2)
        self.assertEqual(figures[0]["inlineLabel"], "J4-1 → K1-2 (33.0, 22.0) [top→bottom]")
        self.assertIn("board-cutout-3", figures[0]["source"])
        self.assertIn("TOP", labels)
        self.assertIn("BOTTOM", labels)
        self.assertIn("K1", labels)
        self.assertIn("Path ≤15.125 mm", labels)
        self.assertIn("≥8.125 mm  |  Endpoint locations", labels)

    def test_outline_and_slot_side_endpoints(self):
        a = self.anchors()["a"]
        slot_a = {"xy_mm": [44, 42], "stream": "Regions6", "index": 5}
        slot_b = {"xy_mm": [50, 42], "stream": "Regions6", "index": 5}
        figures, labels = self.build(
            [{"id": "edge", "status": "NG", "measured": 22},
             {"id": "width", "status": "OK", "amber": True, "measured": 6}],
            {"edge": ("outline", {"a": a, "xy_mm": [43, 20], "mm": 22}),
             "width": ("route-width", {"a": slot_a, "b": slot_b, "path_xy_mm": [[44, 42], [50, 42]]})},
        )
        self.assertEqual([figure["rowId"] for figure in figures], ["edge", "width"])
        self.assertIn("→ Edge", figures[0]["inlineLabel"])
        self.assertIn("Slot A → Slot B", figures[1]["inlineLabel"])
        self.assertIn("Regions6 #5", figures[1]["source"])
        self.assertIn("6.000 mm", labels)

    def test_single_coordinate_mechanical_route_is_a_round_opening(self):
        openings = renderer.rendered_openings({"mechanical_routes": [{"centerline_mm": [[44, 42]], "width_mm": 2}]}, [])
        self.assertEqual(openings[0].bounds, (43, 41, 45, 43))

    def test_outer_clearance_without_supported_outline_uses_native_coordinates(self):
        self.board = None
        self.geometry["geometry"]["coverage"] = "outer_clearance_only"
        figures, labels = self.build(
            [{"id": "outer-air", "status": "NG", "measured": 8}],
            {"outer-air": ("clearance", self.anchors())},
        )
        self.assertEqual(figures[0]["inlineLabel"], "J4-1 → DEMO_RET (43.0, 42.0) [top]")
        self.assertNotIn("Board", labels)


if __name__ == "__main__":
    unittest.main()
