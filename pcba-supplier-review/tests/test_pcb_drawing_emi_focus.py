"""Isolation projection grouping with synthetic copper primitives."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pcb_drawing_emi import isolation
from pcb_drawing_review import Report
from pcb_geometry import Copper


def copper(index, net, bounds, layer="top", stream="Tracks6"):
    return Copper(layer, net, None, None, stream, index, index * 10, box(*bounds))


def scan(copper_items, windows=("window",)):
    board = SimpleNamespace(copper=copper_items, parts=[], nets={"A", "B", "OWN"}, outline=box(0, 0, 10, 10))
    zones = [{"id": name, "xy_mm": [[1, 1], [9, 1], [9, 9], [1, 9]],
              "allowed_nets": ["OWN"], "evidence": "synthetic"} for name in windows]
    report = Report(board, {"isolation_bands": zones}, [])
    isolation(report)
    return [(report.details[row["id"]], report.witnesses[row["id"]]) for row in report.rows]


class IsolationEvidence(unittest.TestCase):
    def test_fragment_union_and_largest_witness(self):
        (data, hit), = scan([copper(0, "A", (0, 3, 3, 4)),
                             copper(1, "A", (2, 3, 6, 4), stream="Fills6"),
                             copper(2, "A", (8, 3, 10, 4)),
                             copper(3, "OWN", (5, 4, 9, 8))])
        self.assertEqual(data["overlap_mm2"], 6)  # Crop to window, count the common square once.
        records = data["records"]
        self.assertEqual([r["overlap_mm2"] for r in records], [2, 4, 1])
        self.assertEqual([r["a"]["index"] for r in records], [0, 1, 2])
        self.assertEqual(hit["a"], records[1]["a"])
        self.assertEqual(hit["b"], records[1]["b"])
        self.assertEqual(hit["a"]["stream"], "Fills6")
        self.assertIn("4.00000", hit["label"])
        self.assertTrue(hit["projection_edges_mm"])

    def test_distinct_layers_nets_and_windows(self):
        rows = scan([copper(0, "A", (3, 3, 4, 5)),
                     copper(1, "B", (6, 3, 7, 5)),
                     copper(2, "A", (3, 3, 4, 5), layer="bottom")], ("left", "right"))
        self.assertEqual(len(rows), 6)
        for i in range(2):
            self.assertEqual({(d["net"], h["a"]["layer"]) for d, h in rows if h["b"]["index"] == i},
                             {("A", "top"), ("B", "top"), ("A", "bottom")})

    def test_unassigned_fragments_keep_individual_contact_evidence(self):
        rows = scan([copper(0, None, (1, 3, 2, 5)),
                     copper(1, None, (4, 3, 5, 5)),
                     copper(2, "OWN", (5, 3, 7, 5))])
        self.assertEqual([(d["floating_candidate"], d["touching_nets"]) for d, _ in rows],
                         [(True, []), (False, ["OWN"])])
