"""Verify that PCB figure witnesses preserve the adjudication and select in-scope geometry."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from pcb_distance_review import bind_plan, figure_witness


RULES = {"7": {"metric": "爬电距离"}, "8": {"metric": "铜边至板边"}, "9": {"metric": "开槽宽度"}}


def terminal(layer, stream, index, name, point):
    return {"layer": layer, "ref": name, "stream": stream, "index": index,
            "offset": index * 10, "net": f"NET_{name}", "xy_mm": point}


def planar_gap(layer, distance):
    return {"a": terminal(layer, "Pads6", 3, "U1", [0, 0]),
            "b": terminal(layer, "Tracks6", 5, "RY2", [distance, 0]),
            "mm": distance, "continuous_surface": False}


def same_face_candidate(layer, distance):
    witness = planar_gap(layer, distance - 2)
    return {"status": "candidate", "a": witness["a"], "b": witness["b"], "upper_bound_mm": distance,
            "xy_path_mm": [[0, 0], [(distance - 2) / 2, 1], [distance - 2, 0]]}


def cross_face_candidate(source, target, distance, boundary):
    return {"status": "candidate", "upper_bound_mm": distance, "boundary_id": boundary,
            "a": {"anchor": terminal(source, "Pads6", 3, "U1", [1, 0])},
            "b": {"anchor": terminal(target, "Tracks6", 5, "RY2", [4, 0])},
            f"{source}_xy_path_mm": [[1, 0], [2, 1]], f"{target}_xy_path_mm": [[2, 1], [4, 0]]}


class DistanceFigureBindingTests(unittest.TestCase):
    def test_measured_same_face_polyline_takes_priority_over_supplemental(self):
        selection = {"kind": "creepage", "scope": "primary-return", "layer": "top"}
        for field in ("path_xy_mm", "xy_path_mm"):
            with self.subTest(path_field=field):
                path = {**planar_gap("top", 4), field: [[0, 0], [2, 2], [4, 0]]}
                scope = {"path_witnesses": {"same_face": {"top": same_face_candidate("top", 4)}}}
                self.assertIs(figure_witness(selection, {"path": path}, {"primary-return": scope}), path)

    def test_supplemental_polyline_matches_the_requested_same_face(self):
        selection = {"kind": "creepage", "scope": "primary-return"}
        top = same_face_candidate("top", 7)
        bottom = same_face_candidate("bottom", 5)
        unrelated = same_face_candidate("top", 3)
        scopes = {"primary-return": {"path_witnesses": {"same_face": {"top": top, "bottom": bottom}}},
                  "other": {"path_witnesses": {"same_face": {"top": unrelated}}}}
        result = {"lower_mm": 4.0, "upper_mm": None, "path": None}
        witness = figure_witness(dict(selection, layer="top"), result, scopes)
        self.assertEqual(witness, {**top, "supplemental": True})
        self.assertEqual(figure_witness(selection, result, scopes), {**bottom, "supplemental": True})
        self.assertEqual(result, {"lower_mm": 4.0, "upper_mm": None, "path": None})

    def test_supplemental_cross_face_portal_uses_the_shortest_usable_witness(self):
        selection = {"kind": "creepage", "scope": "primary-return", "layer": "cross-face"}
        standard = cross_face_candidate("top", "bottom", 12.0, "portal")
        automated = cross_face_candidate("top", "bottom", 9.0, "board-edge")
        opposing = cross_face_candidate("bottom", "top", 11.0, "slot-edge")
        scopes = {"primary-return": {"path_witnesses": {"cross_face": {
            "top_to_bottom": {"portals": [{"status": "out_of_range", "upper_bound_mm": 5}, standard],
                              "automatic_boundary_search": {"best": automated}},
            "bottom_to_top": {"portals": [opposing]},
        }}}}
        result = {"path": {"a": standard["a"]["anchor"], "b": standard["b"]["anchor"]}, "lower_mm": 3.5}
        self.assertEqual(figure_witness(selection, result, scopes), {**automated, "supplemental": True})
        self.assertEqual(figure_witness(selection, {}, scopes), {**automated, "supplemental": True})

    def test_planar_endpoints_locate_unresolved_creepage_without_changing_bounds(self):
        top, bottom = planar_gap("top", 2), planar_gap("bottom", 3)
        geometry = {"measurements": [{"id": "primary-return", "layers": {
            "top": {"planar_clearance": top, "creepage": {"lower_mm": 5, "path": None}},
            "bottom": {"planar_clearance": bottom, "creepage": {"lower_mm": 6, "path": None}},
        }}]}
        plan = {"pcbSafety": {"rows": [{"id": "PCB-01", "rule_row": 7, "location": "原始位置",
                                       "geometry": {"kind": "creepage", "scope": "primary-return",
                                                    "layer": "bottom"}}]}}
        witnesses = {}
        with_image = bind_plan(deepcopy(plan), geometry, RULES, witnesses=witnesses)["pcbSafety"]["rows"][0]
        plain = bind_plan(plan, geometry, RULES)["pcbSafety"]["rows"][0]
        self.assertEqual(witnesses, {"PCB-01": ("creepage", {**bottom, "location_only": True})})
        self.assertEqual(with_image, plain)
        self.assertEqual(plain["location"], "原始位置")
        self.assertEqual(plain["lower_bound_mm"], 6)
        self.assertIsNone(plain["upper_bound_mm"])
        self.assertIsNone(figure_witness({"kind": "creepage", "scope": "primary-return", "layer": "cross-face"},
                                         {}, {"primary-return": geometry["measurements"][0]}))

    def test_board_edge_and_slot_width_witnesses_keep_measurement_and_sources(self):
        top = {"a": terminal("top", "Tracks6", 5, "RY2", [3, 4]), "xy_mm": [0, 4], "mm": 3}
        bottom = {"a": terminal("bottom", "Pads6", 3, "U1", [2, 4]), "xy_mm": [0, 4], "mm": 2}
        geometry = {"board_edge": {"top": top, "bottom": bottom}, "geometry": {"mechanical_routes": [
            {"native_index": 21, "native_stream": "Tracks6", "native_offset": 210,
             "width_mm": 1.5, "centerline_mm": [[6, 6], [10, 6]]},
        ]}}
        plan = {"pcbSafety": {"rows": [
            {"id": "PCB-01", "rule_row": 8, "geometry": {"kind": "outline"}},
            {"id": "PCB-02", "rule_row": 9, "geometry": {"kind": "route-width"}},
        ]}}
        witnesses = {}
        outline, slot = bind_plan(plan, geometry, RULES, witnesses=witnesses)["pcbSafety"]["rows"]
        self.assertEqual(outline["measurement_mm"], 2)
        self.assertIn("bottom U1 NET_U1 Pads6 #3 @30", outline["location"])
        self.assertIn("板外形 (0.000, 4.000) mm", outline["location"])
        self.assertEqual(witnesses["PCB-01"], ("outline", bottom))
        self.assertEqual(slot["measurement_mm"], 1.5)
        self.assertIn("PCB Tracks6 #21 @210", slot["location"])
        kind, path = witnesses["PCB-02"]
        self.assertEqual(kind, "route-width")
        self.assertEqual(path["path_xy_mm"], [[8, 5.25], [8, 6.75]])
        self.assertEqual([path[key]["layer"] for key in ("a", "b")], ["top", "top"])

    def test_existing_native_location_and_method_are_not_appended_again(self):
        location = "bottom U1 NET_U1 Pads6 #3 @30 (2.000, 4.000) mm → 板外形 (0.000, 4.000) mm"
        method = "PCB 各类铜边至板外形。"
        geometry = {"board_edge": {"bottom": {
            "a": terminal("bottom", "Pads6", 3, "U1", [2, 4]), "xy_mm": [0, 4], "mm": 2,
        }}}
        evidence = f"核对同版板框。 {method}"
        plan = {"pcbSafety": {"rows": [
            {"id": "PCB-01", "rule_row": 8, "geometry": {"kind": "outline", "layer": "bottom"},
             "location": f"原位点与记录：\n{location}", "evidence": evidence},
        ]}}
        row = bind_plan(plan, geometry, RULES)["pcbSafety"]["rows"][0]
        self.assertEqual(row["location"], f"原位点与记录：\n{location}")
        self.assertEqual(row["evidence"], evidence)
        self.assertEqual(row["measurement_mm"], 2)


if __name__ == "__main__":
    unittest.main()
