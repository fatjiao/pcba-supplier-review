"""Synthetic Components6 visibility and Texts6 owner/role combinations."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pcb_drawing_review import drawing, find, pad, text, write_pcb
from test_pcb_process_evidence import PcbStreams, region
from pcb_drawing_native import BoardData


def label(value, owner, roles):
    record = text(33, 5, 5, value, owner)
    record[1][0][40:42] = bytes(roles)
    return record


class OverlayVisibility(unittest.TestCase):
    def board(self, texts):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        pcb = PcbStreams((1, 32))
        pcb.add("BoardRegions", [region(56, [(0, 0), (12, 0), (12, 12), (0, 12)])])
        pcb.add("Components6", [(b"", [pcb.properties(dict(
            SOURCEDESIGNATOR=ref, X="5mm", Y="5mm", LAYER="TOP", **fields))])
            for ref, fields in [("R1", dict(NAMEON="false", COMMENTON="TRUE")),
                                ("R2", dict(NAMEON="TRUE", COMMENTON="FALSE")),
                                ("R3", {})]])
        pcb.add("Pads6", [pad(0, "1", 5, 5)])
        pcb.add("Texts6", texts)
        return write_pcb(Path(root.name) / "visibility.PcbDoc", pcb.streams)

    def test_hidden_labels_still_establish_identity_and_value(self):
        path = self.board([label("R9", 0, (0, 1)), label("10K", 1, (1, 0))])
        board = BoardData(path, None, None)
        self.assertEqual(board.parts[0]["ref"], "R9")
        self.assertEqual(board.parts[1]["comment"], "10K")
        self.assertEqual(board.texts, [])
        (row, data, _), = find(drawing.scan(path), "silk_on_pad")
        self.assertEqual(data["comparable_texts"], 0)
        self.assertEqual(row["decision"], "待确认")

    def test_owner_and_role_control_silk_hits_independently(self):
        path = self.board([label("R1", 0, (0, 1)), label("4K7", 0, (1, 0)),
                           label("R2", 1, (0, 1)), label("10K", 1, (1, 0)),
                           label("R3", 2, (0, 1)), label("+", 0, (0, 0)),
                           text(33, 5, 5, "FREE"), label("ORPHAN", 98, (1, 0))])
        rows = find(drawing.scan(path), "silk_on_pad")
        self.assertEqual([(hit["a"]["index"], data["text"]) for _, data, hit in rows],
                         [(1, "4K7"), (2, "R2"), (4, "R3"), (5, "+"), (6, "FREE"), (7, "ORPHAN")])
