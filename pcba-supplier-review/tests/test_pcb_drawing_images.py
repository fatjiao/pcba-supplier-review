"""Synthetic CAD witnesses for the PCB drawing chapter."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageColor, ImageDraw
from shapely.geometry import LineString, Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pcb_drawing_images as render
from pcb_geometry import Copper, Opening


def colors(image):
    return {color for _, color in image.getcolors(image.width * image.height)}


class DrawingImages(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name)
        self.outline = box(10, 20, 100, 70)
        self.a = Copper("top", "N1", "U1", "1", "Pads6", 1, 34, box(21, 26, 22, 28))
        self.b = Copper("top", "N2", "U1", "2", "Pads6", 2, 67, box(22.125, 26, 23, 28))
        other = Copper("bottom", "N3", "D1", "2", "Pads6", 9, 128, box(32, 40, 34, 42))
        self.inner = Copper("mid1", "N2", None, None, "Tracks6", 5, 108, box(22, 26, 23, 27))
        plane = Copper("top", "REF", None, None, "Regions6", 1, 16, box(42, 24, 95, 60))
        slot = Opening("slot-1", box(58, 37, 66, 41), "Regions6", 2, 64)
        self.kwargs = dict(outline=self.outline, copper=[plane, self.a, self.b, self.inner, other],
                           openings=[slot], placements=[dict(ref="U1", layer="TOP", xy_mm=[22, 27]),
                                                        dict(ref="R2", layer="Top Layer", xy_mm=[23, 29]),
                                                        dict(ref="D1", layer="Bottom", xy_mm=[33, 41])],
                           texts=[dict(layer_code=33, xy_mm=[22, 26], text="TEST TOP"),
                                  dict(layer_code=34, xy_mm=[32, 40], text="TEST BACK")],
                           cuts=[("Axis A", LineString([(70, 15), (70, 65)]), "synthetic drawing")])
        self.pair = dict(a=self.a.anchor(Point(22, 27)), b=self.b.anchor(Point(22.125, 27)), measurement_mm=0.125)

    def render(self, decisions, witnesses, overview=False):
        rows = [dict(id=f"PCBR-{i:02d}", decision=value, item="焊盘间距") for i, value in enumerate(decisions, 1)]
        keyed = {row["id"]: witness for row, witness in zip(rows, witnesses)}
        with patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=ImageDraw.ImageDraw.text) as text:
            figures = render.build_figures(self.path, rows, keyed, overview=overview, **self.kwargs)
        return figures, [call.args[2] for call in text.call_args_list if len(call.args) >= 3]

    def test_both_faces_native_orientation_separate_copper_slots_cuts_and_labels(self):
        figures, labels = self.render([], [], overview=True)
        self.assertEqual([Path(f["path"]).name for f in figures], ["overview_top.png", "overview_bottom.png"])
        self.assertTrue(all(f["appendix"] and "rowId" not in f for f in figures))
        for word in ("TEST TOP", "TEST BACK", "R2", "D1", "Pad 1", "V-cut"):
            self.assertEqual(labels.count(word), 1 if word not in {"Pad 1", "V-cut"} else 2)
        self.assertTrue(any("unmirrored" in value for value in labels))
        self.assertTrue(any(value.endswith(" mm") for value in labels))
        for i, figure in enumerate(figures):
            with Image.open(figure["path"]) as image:
                self.assertEqual((image.format, max(image.size)), ("PNG", 4096))
                pixels, _ = render.ev.pixel_transform(self.outline.bounds, (160, 205, image.width - 160, image.height - 225))

                def pixel(x, y):
                    return image.getpixel(tuple(map(round, pixels((x, y)))))

                self.assertEqual(pixel(62, 39), (255, 255, 255))
                self.assertEqual(pixel(70, 31), ImageColor.getrgb(render.ev.PATH_COLOR))
                self.assertEqual(pixel(55, 39), ImageColor.getrgb(render.POUR if i == 0 else render.SUBSTRATE))
                # The exact glyph extent varies across installed fonts.
                top = colors(image.crop((*pixels((21, 28)), *pixels((22, 26)))))
                bottom = colors(image.crop((*pixels((32, 42)), *pixels((34, 40)))))
                self.assertEqual(ImageColor.getrgb(render.PIN1) in top, i == 0)
                self.assertEqual(ImageColor.getrgb(render.PAD) in bottom, i == 1)

    def test_each_actionable_geometry_has_one_inline_image_with_trace_and_minimap(self):
        inner = dict(a=self.pair["a"], b=self.inner.anchor(Point(22, 27)), measurement_mm=0)
        outside = dict(a=dict(stream="Components6", index=7, ref="J1", xy_mm=[145, 94], layer="Bottom Layer"))
        figures, labels = self.render(["NG", "关注", "待确认", "OK", "NC", "待确认"],
                                      [self.pair, inner, outside, self.pair, self.pair])
        self.assertEqual([f["rowId"] for f in figures], ["PCBR-01", "PCBR-02", "PCBR-03"])
        self.assertTrue(all(Path(f["path"]).is_absolute() and "\n" not in f["inlineLabel"] for f in figures))
        self.assertIn("Pads6 #1 → Pads6 #2", figures[0]["source"])
        self.assertIn("top→mid1", figures[1]["inlineLabel"])
        self.assertIn("J1 (145.00, 94.00) [bottom]", figures[2]["inlineLabel"])
        self.assertIn("MID1", labels)
        self.assertIn("R2", labels)
        self.assertTrue(any("0.125 mm" in label and "22.000" in label for label in labels))
        for i, figure in enumerate(figures):
            with Image.open(figure["path"]) as image:
                self.assertEqual((image.format, image.size), ("PNG", (960, 500)))
                self.assertIn(ImageColor.getrgb(render.ev.PATH_COLOR), colors(image.crop((785, 213, 936, 302))))
                if i < 2:
                    fill = colors(image.crop(render.PANEL))
                    self.assertIn(ImageColor.getrgb(render.ev.A_COLOR), fill)
                    self.assertIn(ImageColor.getrgb(render.ev.B_COLOR), fill)

    def test_nonfinite_point_and_output_reuse_rejected(self):
        with self.assertRaisesRegex(ValueError, "PCBR-01"):
            self.render(["关注"], [dict(a=dict(xy_mm=[1, float("nan")]))])
        figures, _ = self.render(["关注"], [self.pair])
        path = Path(figures[0]["path"])
        saved = path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.render(["NG"], [dict(a=self.pair["b"])])
        self.assertEqual(path.read_bytes(), saved)

    def test_edge_vcut_unnamed_copper_and_via_keep_meaningful_labels(self):
        def endpoint(stream, index=0, **fields):
            return dict(stream=stream, index=index, layer="top", **fields)

        pad = self.pair["a"]
        for stream, label in (("BoardRegions", "板边"), ("plan.v_cuts", "V-Cut"), ("Fills6", "Fills6 #0")):
            self.assertEqual(render.target_labels([pad, endpoint(stream)])[0], f"U1-1 → {label}")
        via = endpoint("Vias6", 104, net="PWR")
        self.assertEqual(render.target_labels([via, dict(via, layer="bottom")]),
                         ("Vias6 #104", ["TOP", "BOTTOM"]))
        trace = endpoint("Tracks6", 7, net="PWR")
        self.assertEqual(render.target_labels([trace, dict(trace, index=11)]),
                         ("PWR", ["Tracks6 #7", "Tracks6 #11"]))

    def test_micro_gap_arrows_preserve_the_measured_segment_and_coincident_markers(self):
        image = Image.new("RGB", (70, 40), "white")
        draw = ImageDraw.Draw(image)
        render.gap_markers(draw, [(30, 20), (38, 20)], True)
        self.assertTrue(all(image.getpixel((x, 20)) == ImageColor.getrgb(render.ev.PATH_COLOR)
                            for x in range(30, 39)))
        self.assertEqual(image.getpixel((34, 15)), (255, 255, 255))
        overlap = Image.new("RGB", image.size, "white")
        render.gap_markers(ImageDraw.Draw(overlap), [(34, 20), (34, 20)], False)
        for _, color in render.HIGHLIGHTS:
            self.assertIn(ImageColor.getrgb(color), colors(overlap))

    def test_label_box_avoids_endpoint_ring(self):
        image = Image.new("RGB", (300, 160), "white")
        draw = ImageDraw.Draw(image)
        with patch.object(draw, "rounded_rectangle", wraps=draw.rounded_rectangle) as capture:
            render.ev.draw_component_labels(draw, [("TP1", (140, 80))], lambda p: p, (0, 0, 299, 159),
                                            [(140, 80), (170, 80)], [(140, 80), (170, 80)], 2,
                                            marker_radius=18)
        self.assertEqual(capture.call_count, 1)
        self.assertGreater(box(*capture.call_args.args[0]).distance(Point(140, 80)), 18)

    def test_detail_legend_and_track_widths_survive_long_record_numbers(self):
        narrow = Copper("top", "PWR", None, None, "Tracks6", 12345, 0, box(22, 27, 24, 27.25))
        wide = Copper("top", "PWR", None, None, "Tracks6", 23456, 0, box(19, 26.5, 22.5, 27.5))
        self.kwargs["copper"].extend((narrow, wide))
        hit = dict(a=narrow.anchor(Point(22, 27)), b=wide.anchor(Point(22, 27)), measurement_mm=.25, from_mm=1)
        figures, labels = self.render(["关注"], [hit])
        self.assertTrue({"线 #12345", "线 #23456"}.issubset(labels))
        self.assertTrue(any("1.0000 → 0.250 mm" in t for t in labels))
        with Image.open(figures[0]["path"]) as image:
            fill = colors(image.crop(render.PANEL))
            self.assertTrue(all(ImageColor.getrgb(color) in fill for color, _ in render.HIGHLIGHTS))

    def test_explicit_positive_sample_and_terminal_axis(self):
        hit = dict(self.pair, terminal_axis_mm=[[21.5, 27], [22.5625, 27]], label="0°")
        rows = [dict(id="PCBR-01", item="方向", decision="OK")]
        with patch.object(render, "one_line", wraps=render.one_line) as text:
            figures = render.build_figures(self.path, rows, {"PCBR-01": hit}, include_ids={"PCBR-01"},
                                           **self.kwargs)
        self.assertEqual(len(figures), 1)
        self.assertTrue(any("端子轴 0°" in call.args[2] for call in text.call_args_list))
        self.assertEqual(rows[0]["decision"], "OK")


if __name__ == "__main__":
    unittest.main()
