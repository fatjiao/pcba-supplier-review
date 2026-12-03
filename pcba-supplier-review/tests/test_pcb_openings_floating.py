"""FB-17 floating conductor and board opening regressions."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pcb_geometry import (ComponentProjection, Copper, FloatingConductor, Opening,
                          classify_openings, evaluate_floating_bridge, measure_scopes, run)
from shapely.geometry import Point, box


def copper(index, polygon, net=None, ref=None, pad=None):
    return Copper("top", net, ref, pad, "Pads6", index, index * 10, polygon)


def opening(name, polygon, ref=None, pad_outer_diameter=None):
    return Opening(name, polygon, "Pads6", 1, 10, ref, pad_outer_diameter=pad_outer_diameter)


class FloatingBridgeTest(unittest.TestCase):
    def test_short_segments_count_as_zero(self):
        a, b = box(-1, 0, 0, 1), box(4, 0, 5, 1)
        floats = [FloatingConductor("island", box(0.8, 0, 3.2, 1), "synthetic isolated metal")]
        result = evaluate_floating_bridge(a, b, floats)
        self.assertEqual(result["direct_mm"], 4.0)
        self.assertEqual(result["effective_mm"], 0.0)
        self.assertEqual(result["reduction_mm"], 4.0)
        self.assertEqual(result["bridged_via"], ["island"])
        for segment in result["segments"]:
            self.assertAlmostEqual(segment["gap_mm"], 0.8)
            self.assertEqual(segment["effective_mm"], 0.0)

    def test_long_segments_and_exact_threshold_count_in_full(self):
        a, b = box(-1, 0, 0, 1), box(5, 0, 6, 1)
        floats = [FloatingConductor("island", box(1.5, 0, 3.5, 1), "synthetic isolated metal")]
        result = evaluate_floating_bridge(a, b, floats, min_segment_mm=1.5)
        self.assertEqual((result["direct_mm"], result["effective_mm"], result["reduction_mm"]), (5.0, 3.0, 2.0))
        self.assertEqual([segment["effective_mm"] for segment in result["segments"]], [1.5, 1.5])
        self.assertEqual(evaluate_floating_bridge(a, b, floats, min_segment_mm=1.6)["effective_mm"], 0.0)

    def test_uses_multiple_islands_when_it_reduces_distance(self):
        a, b = box(-1, 0, 0, 1), box(6, 0, 7, 1)
        floats = [FloatingConductor("far", box(0.2, 20, 5.8, 21), "synthetic isolated metal"),
                  FloatingConductor("second", box(3, 0, 5.5, 1), "synthetic isolated metal"),
                  FloatingConductor("first", box(0.5, 0, 2.5, 1), "synthetic isolated metal")]
        result = evaluate_floating_bridge(a, b, floats)
        self.assertEqual(result["effective_mm"], 0)
        self.assertEqual(result["bridged_via"], ["first", "second"])
        self.assertEqual(evaluate_floating_bridge(a, b, floats[:1])["bridged_via"], [])
        self.assertEqual(evaluate_floating_bridge(a, b, [])["effective_mm"], 6.0)

    def test_scope_requires_confirmation_and_no_named_copper(self):
        a = copper(1, box(-1, 0, 0, 1), "A")
        b = copper(2, box(4, 0, 5, 1), "B")
        island = copper(3, box(0.8, 0, 3.2, 1))
        entry = {"id": "island", "selector": {"objects": [{"stream": "Pads6", "index": 3}]}}
        scope = {"id": "fixture", "a": {"nets": ["A"]}, "b": {"nets": ["B"]},
                 "floating_bridge": {"conductors": [entry]}}
        with self.assertRaisesRegex(ValueError, "confirmation evidence"):
            measure_scopes([a, b, island], [scope], None, [], [], None)
        entry["evidence"] = "synthetic isolated metal"
        result = measure_scopes([a, b, island], [scope], None, [], [], None)[0]
        self.assertEqual(result["floating_bridge"]["top"]["effective_mm"], 0.0)
        self.assertIsNone(result["floating_bridge"]["bottom"])
        with self.assertRaisesRegex(ValueError, "touches named"):
            measure_scopes([a, b, island, copper(4, box(2, 0, 3, 1), "C")], [scope], None, [], [], None)
        with self.assertRaisesRegex(ValueError, "touches unselected copper"):
            measure_scopes([a, b, island, copper(4, box(2, 0, 3, 1))], [scope], None, [], [], None)
        entry["selector"]["objects"][0]["index"] = 2
        with self.assertRaisesRegex(ValueError, "must select only unassigned no-net"):
            measure_scopes([a, b, island], [scope], None, [], [], None)

    def test_confirmed_assembly_metal_projection(self):
        a = copper(1, box(-1, 0, 0, 1), "A")
        b = copper(2, box(4, 0, 5, 1), "B")
        entry = {"id": "bracket", "evidence": "synthetic assembly drawing", "layer": "top",
                 "outline_xy_mm": [[0.8, 0], [3.2, 0], [3.2, 1], [0.8, 1]]}
        scope = {"id": "fixture", "a": {"nets": ["A"]}, "b": {"nets": ["B"]},
                 "floating_bridge": {"conductors": [entry]}}
        result = measure_scopes([a, b], [scope], None, [], [], None)[0]["floating_bridge"]["top"]
        self.assertEqual(result["bridged_via"], ["bracket"])
        self.assertEqual(result["effective_mm"], 0.0)


class OpeningClassificationTest(unittest.TestCase):
    def test_native_projection_and_pad_fallback(self):
        outline = box(0, 0, 50, 50)
        projections = [ComponentProjection("EC1", Point(10, 10).buffer(3), "ComponentBodies6", 21, 3345)]
        pads = [copper(1, box(18.5, 19, 19.5, 21), "A", "RY1", "1"),
                copper(2, box(20.5, 19, 21.5, 21), "B", "RY1", "2")]
        openings = [opening("vent1", Point(10, 10).buffer(0.4)),
                    opening("vent2", Point(20, 20).buffer(0.4), "RY1"),
                    opening("outside", Point(13, 10).buffer(0.4)),
                    opening("mount", Point(36, 35).buffer(1.6)),
                    opening("corner", Point(3, 3).buffer(1.1)),
                    opening("annulus", Point(30, 30).buffer(1.1), pad_outer_diameter=2.8),
                    opening("mount_ref", Point(10, 10).buffer(0.4), "MH3"),
                    opening("long", box(24, 10, 24.9, 18)),
                    opening("band", box(40, 15, 41.4, 16.5)),
                    opening("offboard", box(54, 15, 55, 20))]
        rows = {row["id"]: row for row in classify_openings(openings, outline, pads, component_projections=projections,
                                                             isolation_bands=[box(39, 10, 42, 20)])}
        for name, stream in (("vent1", "ComponentBodies6"), ("vent2", "pad_bounding_box")):
            self.assertEqual(rows[name]["classification"], "component_vent_hole")
            self.assertEqual(rows[name]["component_projection"]["stream"], stream)
        for name in ("outside", "offboard"):
            self.assertEqual(rows[name]["classification"], "unclassified_opening")
        for name in ("mount", "corner", "annulus", "mount_ref"):
            self.assertEqual(rows[name]["classification"], "mounting_hole")
        self.assertEqual({key for key, row in rows.items() if row["safety_slot_candidate"]}, {"long", "band"})


class GeometryReportTest(unittest.TestCase):
    board_bytes = b"synthetic board source for geometry report tests"

    def setUp(self):
        self.scope = {"id": "connector-pad-gap", "a": {"pads": [{"ref": "J1", "pad": "1"}]},
                      "b": {"pads": [{"ref": "J1", "pad": "2"}]}, "threshold_mm": 4.0}

    def decode_fixture(self, _path, *, component_projections):
        if component_projections is not None:
            component_projections.append(ComponentProjection("EC10", box(9, 9, 12, 12),
                                                             "ComponentBodies6", 0, 0))
        copper_rows = []
        for layer in ("top", "bottom"):
            copper_rows.extend([
                Copper(layer, "A", "J1", "1", "Pads6", 0, 0, box(1, 2, 2, 3)),
                Copper(layer, "B", "J1", "2", "Pads6", 1, 10, box(7, 2, 8, 3)),
                Copper(layer, None, None, None, "Pads6", 2, 20, box(2.75, 2, 4.5, 3)),
                Copper(layer, None, None, None, "Regions6", 0, 0, box(4.25, 2, 6.25, 3)),
            ])
        openings = [
            Opening("vent", Point(10, 10).buffer(0.35, quad_segs=64), "Regions6", 1, 10),
            Opening("mount", Point(19, 11).buffer(1.75, quad_segs=64), "Regions6", 2, 20),
            Opening("slot", box(12, 2, 13, 8), "Regions6", 3, 30),
            Opening("drill", Point(17, 5).buffer(0.5), "Pads6", 3, 30),
        ]
        return copper_rows, box(0, 0, 24, 16), openings, [], 0, ["top", "bottom"]

    def run_pcb(self, scope, *, include_review_candidates=False):
        with TemporaryDirectory() as tmp:
            pcb = Path(tmp) / "synthetic-board.PcbDoc"
            pcb.write_bytes(self.board_bytes)
            scope_file, output = Path(tmp) / "scope.json", Path(tmp) / "geometry.json"
            scope_file.write_text(json.dumps({"include_review_candidates": include_review_candidates,
                                              "scopes": [scope]}), encoding="utf-8")
            with patch("pcb_geometry.read_native", side_effect=self.decode_fixture):
                run(SimpleNamespace(pcb=pcb, gm1=None, scopes=scope_file, out=output, outer_clearance_only=False))
            return json.loads(output.read_text(encoding="utf-8"))

    def test_opening_inventory_and_connected_bridge_on_both_faces(self):
        self.scope["floating_bridge"] = {"conductors": [{
            "id": "fixture-island",
            "selector": {"objects": [{"stream": "Pads6", "index": 2}, {"stream": "Regions6", "index": 0}]},
            "evidence": "The synthetic pad overlaps a synthetic copper region on each face",
        }]}
        result = self.run_pcb(self.scope, include_review_candidates=True)
        self.assertEqual(result["pcb"]["sha256"], sha256(self.board_bytes).hexdigest())
        opening_rows = {entry["id"]: entry for entry in result["review_candidates"]["openings"]}
        vent, mount = opening_rows["vent"], opening_rows["mount"]
        self.assertEqual(vent["classification"], "component_vent_hole")
        self.assertEqual(vent["component_projection"]["ref"], "EC10")
        self.assertEqual(vent["component_projection"]["stream"], "ComponentBodies6")
        self.assertAlmostEqual(vent["width_mm"], 0.7, places=3)
        self.assertEqual(mount["classification"], "mounting_hole")
        self.assertAlmostEqual(mount["width_mm"], 3.5, places=3)
        self.assertEqual({key for key, row in opening_rows.items() if row["safety_slot_candidate"]}, {"slot"})
        self.assertEqual(opening_rows["drill"]["classification"], "unclassified_opening")
        self.assertCountEqual(
            [(row["layer"], row["stream"], row["index"]) for row in result["review_candidates"]["unnetted_copper"]],
            [(layer, stream, index) for layer in ("top", "bottom") for stream, index in (("Pads6", 2), ("Regions6", 0))],
        )
        for layer in ("top", "bottom"):
            with self.subTest(layer=layer):
                bridge = result["measurements"][0]["floating_bridge"][layer]
                self.assertEqual(bridge["direct_mm"], 5.0)
                self.assertEqual(bridge["effective_mm"], 0.0)
                self.assertEqual(bridge["bridged_via"], ["fixture-island"])
                self.assertEqual([segment["gap_mm"] for segment in bridge["segments"]], [0.75, 0.75])

    def test_process_and_mount_openings_excluded_from_automatic_wall_search(self):
        walls = {"wall_thickness_upper_mm": 1.6, "thickness_evidence": "synthetic negative test only"}
        self.scope["path_witnesses"] = {"cross_face": walls}
        for boundary in ("vent", "mount"):
            walls["allowed_boundaries"] = [boundary]
            with self.subTest(boundary=boundary), self.assertRaisesRegex(ValueError, f"{boundary} is not an eligible"):
                self.run_pcb(self.scope)


if __name__ == "__main__":
    unittest.main()
