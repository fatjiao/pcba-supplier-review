"""Geometry regressions for FB-15 and FB-16."""

import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pcb_surface_paths as paths
from pcb_geometry import Copper, Opening, evidence


def copper(layer, shape, index):
    return Copper(layer, str(index), None, None, "Pads6", index, 0, shape)


class PointPaths(unittest.TestCase):
    def setUp(self):
        self.outline = box(0, -12, 12, 12)
        self.slot = box(4, -3, 6, 3)
        self.surface = self.outline.difference(self.slot)

    def assertExact(self, result, expected, surface):
        self.assertTrue(result["is_exact_on_modeled_polygon"])
        for field in ("length_mm", "lower_bound_mm", "upper_bound_mm", "exact_shortest_mm"):
            self.assertAlmostEqual(result[field], expected, places=10)
        self.assertTrue(surface.covers(LineString(result["xy_path_mm"])))

    def test_rectangular_slot(self):
        result = paths.visible_surface_path(self.surface, Point(3, 0), Point(7, 0), 0.1)
        self.assertExact(result, 2 + 2 * math.sqrt(10), self.surface)

    def test_go_around_notch_end(self):
        surface = self.outline.difference(box(4, -13, 6, 3))
        result = paths.visible_surface_path(surface, Point(3, -1), Point(7, 1), 0.5)
        self.assertExact(result, math.sqrt(17) + 2 + math.sqrt(5), surface)
        self.assertIn((4.0, 3.0), result["xy_path_mm"])

    def test_full_graph_beyond_seed_budget(self):
        holes = [box(1.5 + i / 20, 0.03, 1.53 + i / 20, 0.04) for i in range(45)]
        surface = self.outline.difference(unary_union([self.slot, *holes]))
        start, end = Point(1, 0), Point(7, 0)
        seed = paths.path_vertices(surface, LineString([start, end]), 0.1)
        self.assertEqual(len(seed), 96)
        self.assertTrue(all(y < 0.1 for _, y in seed))
        route = paths.visible_surface_path(surface, start, end, 0.1)
        self.assertExact(route, math.sqrt(18) + 2 + math.sqrt(10), surface)

    def test_search_cap_keeps_witness_without_exact_claim(self):
        with patch.object(paths, "MAX_EXACT_VISIBILITY_VERTICES", 3):
            route = paths.visible_surface_path(self.surface, Point(3, 0), Point(7, 0), 10)
        self.assertFalse(route["is_exact_on_modeled_polygon"])
        self.assertNotIn("exact_shortest_mm", route)
        self.assertEqual(route["lower_bound_mm"], 4)
        self.assertTrue(self.surface.covers(LineString(route["xy_path_mm"])))

    def test_disconnected_and_off_board(self):
        surface = self.outline.difference(box(4, -13, 6, 13))
        result = paths.visible_surface_path(surface, Point(3, 0), Point(7, 0), 10, include_failure=True)
        self.assertEqual(result["status"], "no_path")
        self.assertIsNone(paths.visible_surface_path(surface, Point(3, 0), Point(7, 0), 10))
        self.assertIsNone(paths.visible_surface_path(self.surface, Point(5, 0), Point(7, 0), 10))

    def test_copper_pair_does_not_promote_anchor_proof(self):
        a = copper("top", box(2, -0.5, 3, 0.5), 1)
        b = copper("top", box(7, -0.5, 8, 0.5), 2)
        planar = {"mm": 4.0, "a": a.anchor(Point(3, 0.5)), "b": b.anchor(Point(7, 0.5))}
        route = paths.same_face_path(self.surface, [a], [b], planar, 10)
        self.assertTrue(route["endpoint_route"]["is_exact_on_modeled_polygon"])
        self.assertFalse(route["is_exact_on_modeled_polygon"])
        self.assertEqual(route["lower_bound_mm"], 4)
        self.assertGreater(route["upper_bound_mm"], route["lower_bound_mm"])


class CrossFacePaths(unittest.TestCase):
    def setUp(self):
        self.board = box(0, 0, 12, 10)
        self.slot = Opening("slot-1", box(4, 2, 6, 8), "Regions6", 1, 0)
        self.config = {"wall_thickness_upper_mm": 1.6, "thickness_evidence": "test stack section",
                       "allowed_boundaries": ["board_edge"]}

    def solve(self, a, b, *, openings=(), extra_copper=()):
        surface = self.board.difference(unary_union([opening.polygon for opening in openings]))
        wall = paths.wall_portal_candidates(self.config, surface, self.board.boundary,
                                            openings, [a, b, *extra_copper], 1e-6)
        result = paths.cross_face_paths(surface, [a], [b], wall, 10)
        for side in ("top_xy_path_mm", "bottom_xy_path_mm"):
            self.assertTrue(surface.covers(LineString(result["automatic_boundary_search"]["best"][side])))
        return result

    def test_offset_copper_around_outer_edge(self):
        a = copper("top", box(2, 2, 2.4, 2.4), 1)
        b = copper("bottom", box(7, 3, 7.4, 3.4), 2)
        result = self.solve(a, b)["automatic_boundary_search"]
        best = result["best"]
        self.assertEqual(best["boundary_id"], "board_edge")
        self.assertAlmostEqual(best["portal_xy_mm"][0], 4.24, places=5)
        self.assertAlmostEqual(best["portal_xy_mm"][1], 0)
        self.assertAlmostEqual(best["total_mm"], math.hypot(4.6, 5) + 1.6, places=9)
        self.assertLessEqual(result["modeled_objective_lower_bound_mm"], best["total_mm"])

    def test_through_slot_with_manual_portal_and_reverse_order(self):
        a = copper("top", box(2.8, 3, 3, 3.2), 1)
        b = copper("bottom", box(1.8, 6.8, 2, 7), 2)
        self.config.update(auto_boundary_search=True, allowed_boundaries=["slot-1"],
                           boundary_evidence={"slot-1": "confirmed bare dielectric"},
                           portals=[{"boundary_id": "slot-1", "xy_mm": [4, 5],
                                     "insulating_wall": True, "evidence": "manual section"}])
        result = self.solve(b, a, openings=[self.slot])
        best = result["automatic_boundary_search"]["best"]
        self.assertEqual(result["portals"][0]["requested_xy_mm"], [4, 5])
        self.assertEqual(best["boundary_id"], "slot-1")
        self.assertEqual(best["evidence"], "confirmed bare dielectric")
        self.assertAlmostEqual(best["portal_xy_mm"][0], 4)
        self.assertAlmostEqual(best["portal_xy_mm"][1], 4.4, places=5)
        self.assertAlmostEqual(best["total_mm"], math.hypot(3, 3.6) + 1.6, places=9)
        self.assertEqual(best["top_xy_path_mm"][0], (3.0, 3.2))
        self.assertEqual(best["bottom_xy_path_mm"][-1], (2.0, 6.8))

    def test_copper_at_wall_is_excluded(self):
        a = copper("top", Point(3, 2), 1)
        b = copper("bottom", Point(9, 2), 2)
        blockage = copper("bottom", box(5, -1, 7, 0.1), 3)
        best = self.solve(a, b, extra_copper=[blockage])["automatic_boundary_search"]["best"]
        self.assertFalse(blockage.polygon.covers(Point(best["portal_xy_mm"])))
        self.assertGreater(best["total_mm"], math.hypot(6, 4) + 1.6)

    def test_manufacturing_checks(self):
        surface = self.board.difference(self.slot.polygon)
        for config, error in (({**self.config, "thickness_evidence": ""}, "requires manufacturing"),
                              ({**self.config, "allowed_boundaries": []}, "requires allowed_boundaries"),
                              ({**self.config, "allowed_boundaries": ["unknown-slot"]}, "eligible modeled")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                paths.wall_portal_candidates(config, surface, self.board.boundary, [self.slot], [], 1e-6)
        with self.assertRaisesRegex(ValueError, "eligible modeled"):
            paths.wall_portal_candidates({**self.config, "allowed_boundaries": ["slot-1"]}, surface,
                                         self.board.boundary, [self.slot], [], 1e-6, automatic_openings=[])

    def test_slanted_board_edge(self):
        self.board = Polygon([(0, 0), (10, 3), (0, 10)])
        a = copper("top", Point(3, 2), 1)
        b = copper("bottom", Point(6, 3), 2)
        wall = paths.wall_portal_candidates(self.config, self.board, self.board.boundary, [], [a, b], 1e-6)
        best = paths.cross_face_paths(self.board, [a], [b], wall, 10)["automatic_boundary_search"]["best"]
        expected = math.sqrt((3.0**2 + 1.0**2) + 4 * (2 - 0.3 * 3) * (3 - 0.3 * 6) / 1.09) + 1.6
        self.assertAlmostEqual(best["total_mm"], expected, places=9)
        self.assertLess(Point(best["portal_xy_mm"]).distance(self.board.boundary), paths.PATH_EPS_MM)


class CopperCutoutPaths(unittest.TestCase):
    def test_cutout_bounds_for_copper_polygons_on_both_faces(self):
        outline = box(0, -6, 11, 6)
        slot = Opening("fixture-slot", box(5, -3, 6, 3), "Regions6", 0, 0)
        surface = outline.difference(slot.polygon)
        left_pad = Polygon([(2, -1), (3, 0), (2, 1)])
        right_pad = Polygon([(9, -1), (8, 0), (9, 1)])
        expected_witness_length = 1 + 2 * math.sqrt(13)
        for face in ("top", "bottom"):
            with self.subTest(face=face):
                a, b = copper(face, left_pad, 1), copper(face, right_pad, 2)
                planar = evidence(a, b, surface, [slot])
                self.assertEqual(planar["crosses_voids"], ["fixture-slot"])
                self.assertFalse(planar["continuous_surface"])
                route = paths.same_face_path(surface, [a], [b], planar, 9)
                self.assertTrue(route["endpoint_route"]["is_exact_on_modeled_polygon"])
                self.assertFalse(route["is_exact_on_modeled_polygon"])
                self.assertEqual(route["lower_bound_mm"], 5.0)
                self.assertAlmostEqual(route["upper_bound_mm"], expected_witness_length)
                self.assertEqual((route["a"]["layer"], route["b"]["layer"]), (face, face))
                self.assertTrue(surface.covers(LineString(route["xy_path_mm"])))


if __name__ == "__main__":
    unittest.main()
