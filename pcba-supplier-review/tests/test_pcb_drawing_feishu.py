"""Offline coverage for PCB drawing pictures, publication order and retries."""

from contextlib import closing, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openpyxl import Workbook
from openpyxl.drawing.image import Image as ExcelImage
from PIL import Image


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from feishu_workbook import PCB_REVIEW_SHEET, read_workbook


BASE = run_path(str(Path(__file__).with_name("test_review_workbook.py")))
BUILD = BASE["BUILD"]
PUBLISH = run_path(str(SCRIPTS / "publish-feishu.py"))


class DashboardFormulaTests(unittest.TestCase):
    def verify_b6(self, expected, actual):
        sheet = {"name": BASE["DASHBOARD"], "cells": [[], [], [], [], [], [{}, {"formula": expected}]]}
        api = Mock()
        api.call.return_value = {"ranges": [{"row_indices": [6], "col_indices": ["B"],
                                             "cells": [[{"formula": actual}]]}]}
        PUBLISH["verify_formulas"](api, (), sheet, "B6")

    def test_single_detail_dashboard_accepts_collapsed_range(self):
        self.verify_b6("=SUM(B5:B5)", "=SUM(B5)")
        self.verify_b6("=SUM(AA12:AA12)", "SUM(AA12)")

    def test_dashboard_rejects_other_formula_changes(self):
        for actual in ("=SUM(B5:B6)", "=SUM(B5:B50)", "=SUM(B6)", "=MAX(B5)"):
            with self.subTest(actual=actual), self.assertRaisesRegex(ValueError, "工程师整改总览 第 6 行第 2 列的公式不符"):
                self.verify_b6("=SUM(B5:B5)", actual)
        with self.assertRaisesRegex(ValueError, "公式不符"):
            self.verify_b6('=COUNTIF(A1:A2,"B5:B5")', '=COUNTIF(A1:A2,"B5")')


class DrawingFeishuTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.source = self.directory / "report.xlsx"
        self.state = self.directory / "state.json"
        self.images = {}
        for index, key in enumerate(("local1", "local2", "overview_top", "overview_bottom")):
            size = (800, 400) if index < 2 else (2400, 1600)
            path = self.directory / (key + ".png")
            Image.new("RGB", size, (24, 55, 92 + index)).save(path)
            self.images[key] = path.read_bytes()

    def test_real_report_preserves_inline_and_appendix_pngs(self):
        fields = dict(category="布局与热应力", priority="P1", item="板边", standard="样例",
                      target="C1", location="C1 (4, 5) mm", finding="1 mm", action="复核 Pads6 #1")
        data = BASE["review_input"]()
        data["pcbReview"] = {
            "scope": "测试", "sources": ["模拟板"], "rows": [
                dict(fields, id="PCBR-01", decision="关注", inlineImage="local1.png", inlineLabel="C1 局部"),
                dict(fields, id="PCBR-02", decision="待确认"),
            ], "figures": [
                {"rowId": "PCBR-02", "path": "local2.png", "inlineLabel": "C1 焊盘"},
                {"path": "overview_top.png", "title": "顶面", "source": "合成板"},
                {"path": "overview_bottom.png", "title": "底面", "source": "合成板", "appendix": True},
            ],
        }
        report = BUILD["workbook_report"](data, self.directory, with_dashboard=True)
        BUILD["export_report"](report, self.source)
        BUILD["verify_report"](self.source, report)
        sheets = read_workbook(self.source)
        self.assertEqual(len(sheets), 8)
        self.assertEqual([warning for s in sheets for warning in s["warnings"]], [])
        drawing = sheets[5]
        self.assertEqual(drawing["name"], PCB_REVIEW_SHEET)
        self.assertEqual(drawing["styles"]["freeze"], {"rows": 5, "cols": 2})
        self.assertEqual(drawing["filter_range"], "A5:K7")
        images = drawing["embedded_images"]
        self.assertEqual([i["cell"] for i in images[:2]], ["F6", "F7"])
        self.assertEqual([i["label"] for i in images[:2]], ["C1 局部", "C1 焊盘"])
        self.assertTrue(all(i["publish"] for i in images))
        self.assertTrue(all(i["col"] == 1 and i["row"] > 7 for i in images[2:]))
        self.assertEqual([i["png"] for i in images], list(self.images.values()))
        self.assertEqual(images[-1]["pixel_width"], 2400)
        self.assertLess(images[-1]["width"], images[-1]["pixel_width"])
        output = StringIO()
        args = ["publish-feishu.py", str(self.source), "--dry-run", "--state", str(self.state)]
        with patch.object(sys, "argv", args), redirect_stdout(output), patch.object(subprocess, "run") as launch:
            self.assertEqual(PUBLISH["main"](), 0)
            launch.assert_not_called()
        self.assertFalse(self.state.exists())
        result = json.loads(output.getvalue())
        self.assertEqual((result["status"], result["identity"]), ("dry-run", "bot"))
        first, summary = result["sheets"][0], result["sheets"][5]
        self.assertEqual((summary["images"], summary["inline_images"], summary["appendix_images"]), (4, 2, 2))
        self.assertNotIn("inline_images", first)

    def test_wrong_detail_column_cannot_replace_traceability_text(self):
        with closing(Workbook()) as workbook:
            sheet = workbook.active
            sheet.title = PCB_REVIEW_SHEET
            sheet.auto_filter.ref = "A5:K6"
            sheet["J6"] = "Pads6 #1"
            sheet.add_image(ExcelImage(BytesIO(self.images["local1"])), "J6")
            workbook.save(self.source)
        sheet, = read_workbook(self.source)
        self.assertIn("F 列", sheet["warnings"][0])
        self.assertFalse(sheet["embedded_images"][0]["publish"])
        self.assertEqual(sheet["cells"][5][9]["value"], "Pads6 #1")

    def test_all_values_and_styles_precede_pictures_and_resume_repairs_only_empty_token(self):
        with closing(Workbook()) as workbook:
            drawing = workbook.active
            drawing.title = PCB_REVIEW_SHEET
            drawing["F6"], drawing["F7"] = "局部一", "局部二"
            drawing.row_dimensions[6].height = 150
            for cell, png in zip(("F6", "F7", "A12", "A24"), self.images.values()):
                drawing.add_image(ExcelImage(BytesIO(png)), cell)
            extra = workbook.create_sheet("后续页")
            extra["A1"] = "协同事项"
            extra.column_dimensions["A"].width = 18
            workbook.save(self.source)
        sheets = read_workbook(self.source)
        self.assertFalse(any(sheet["warnings"] for sheet in sheets))
        expected = {i["cell"]: i["png"] for i in sheets[0]["embedded_images"]}
        writes, reads, tokens, matrices = [], [], {}, {}

        def run(command, *, input, cwd, **kwargs):
            self.assertEqual(command[0], "offline")
            self.assertEqual(command[-4:], ["--as", "bot", "--format", "json"])
            domain, op = command[1:3]
            data = {}
            if domain == "api":
                self.assertEqual(op, "GET")
                sheet_id, area = command[3].split("/")[-1].split("!")
                data = {"valueRange": {"range": area, "values": matrices[sheet_id]}}
            elif op == "+workbook-info":
                data = {"sheets": [{"sheet_name": s["name"], "sheet_id": str(k)}
                                   for k, s in enumerate(sheets)]}
            elif op in ("+cells-set", "+styles-put"):
                writes.append(op)
                if op == "+cells-set":
                    block, = json.loads(input)
                    matrices[block["sheet_id"]] = [[item.get("value") for item in row] for row in block["cells"]]
                data = {"total": 1, "succeeded": 1, "failed": 0}
            else:
                self.assertEqual(command[command.index("--sheet-id") + 1], "0")
                cell = command[command.index("--range") + 1]
                if op == "+cells-set-image":
                    self.assertEqual(input, "")
                    path = Path(cwd) / command[command.index("--image") + 1]
                    self.assertEqual(path.read_bytes(), expected[cell])
                    writes.append(cell)
                    tokens[cell] = "   " if cell == "F7" and cell not in tokens else "image-" + cell
                    matrices["0"][int(cell[1:]) - 1][ord(cell[0]) - ord("A")] = None
                else:
                    self.assertEqual(op, "+cells-get")
                    reads.append(cell)
                    value = {"rich_text": [{"type": "embed-image", "image_token": tokens[cell]}]}
                    data = {"ranges": [{"row_indices": [int(cell[1:])], "col_indices": [cell[0]],
                                        "cells": [[value]]}]}
            return SimpleNamespace(stdout=json.dumps({"identity": "bot", "ok": True, "data": data}),
                                   stderr="", returncode=0)

        client = PUBLISH["Feishu"]("offline")
        receipt = PUBLISH["Receipt"](self.state, "offline-test")
        receipt.data.update(spreadsheet_token="simulation", url="https://example.invalid/report")
        with patch.object(subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(ValueError, "F7.*缺少"):
                PUBLISH["publish"](client, receipt, "测试", None, sheets)
            self.assertEqual(writes, ["+cells-set", "+styles-put"] * 2 + list(expected))
            receipt = PUBLISH["Receipt"](self.state, "offline-test")
            self.assertNotIn("complete", receipt.data)
            self.assertNotIn(f"{PCB_REVIEW_SHEET}:embed-image:F7", receipt.data["finished"])
            self.assertIn(f"{PCB_REVIEW_SHEET}:embed-image:A24", receipt.data["finished"])
            writes.clear()
            reads.clear()
            PUBLISH["publish"](client, receipt, "测试", None, sheets)
            self.assertEqual(writes, ["F7"])
            self.assertEqual(reads, list(expected))
            self.assertTrue(receipt.data["complete"])


if __name__ == "__main__":
    unittest.main()
