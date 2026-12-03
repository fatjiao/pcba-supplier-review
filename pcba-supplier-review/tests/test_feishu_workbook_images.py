"""XLSX drawing extraction and offline Feishu publishing regressions."""

from contextlib import closing
import hashlib
from io import BytesIO
import json
import os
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
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import feishu_workbook
from feishu_workbook import read_workbook


PUBLISH = run_path(str(SCRIPTS / "publish-feishu.py"))
PCB = "PCB爬电距离检查"
LABEL = "J4-1 → DEMO_RET (4.0, 7.5) [bottom]"
DISTANCE_MM = 7.625
TARGET = ("--spreadsheet-token", "test-book", "--sheet-id", "test-sheet")
STEP = f"{PCB}:embed-image:E12"


def image_readback(cell, value):
    column = cell.rstrip("0123456789")
    return {"ranges": [{"row_indices": [int(cell[len(column):])], "col_indices": [column], "cells": [[value]]}]}


class FeishuWorkbookImagesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.source = self.directory / "report.xlsx"
        self.state = self.directory / "report.feishu-state.json"
        with BytesIO() as png:
            Image.new("RGB", (520, 270), "#136F63").save(png, format="PNG")
            self.png = png.getvalue()
        with closing(Workbook()) as book:
            sheet = book.active
            sheet.title = PCB
            sheet["A1"] = "距离检查"
            sheet["B12"] = DISTANCE_MM
            sheet["E12"] = LABEL
            image = ExcelImage(BytesIO(self.png))
            image.anchor = OneCellAnchor(_from=AnchorMarker(col=4, row=11, rowOff=pixels_to_EMU(24)),
                                         ext=XDRPositiveSize2D(pixels_to_EMU(260), pixels_to_EMU(135)))
            sheet.add_image(image)
            # A legacy appendix image with an empty cell anchor is also safe.
            sheet.add_image(ExcelImage(BytesIO(self.png)), "A15")
            book.create_sheet("其他资料")["A1"] = "清单"
            book.save(self.source)

    def test_extracts_image_bytes_coordinates_digest_and_extent(self):
        pcb, other = read_workbook(self.source)
        self.assertEqual(pcb["warnings"], [])
        self.assertEqual(pcb["range"], "A1:E15")
        self.assertEqual(pcb["image_count"], 2)
        inline, appendix = pcb["embedded_images"]
        self.assertEqual((inline["cell"], inline["row"], inline["col"]), ("E12", 12, 5))
        self.assertEqual((inline["width"], inline["height"]), (260, 135))
        self.assertEqual((inline["pixel_width"], inline["pixel_height"]), (520, 270))
        self.assertEqual(inline["png"], self.png)
        self.assertEqual(inline["sha256"], hashlib.sha256(self.png).hexdigest())
        self.assertEqual(inline["label"], LABEL)
        self.assertTrue(inline["publish"] and appendix["publish"])
        self.assertEqual(appendix["cell"], "A15")
        self.assertEqual(other["embedded_images"], [])

    def test_dry_run_counts_image_anchors_without_creating_a_state(self):
        result = subprocess.run([sys.executable, str(SCRIPTS / "publish-feishu.py"), str(self.source),
                                 "--dry-run", "--cli", str(self.directory / "missing.exe"), "--state", str(self.state)],
                                capture_output=True, encoding="utf-8", check=True,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        data = json.loads(result.stdout)
        self.assertEqual((data["status"], data["identity"]), ("dry-run", "bot"))
        self.assertEqual([(sheet["name"], sheet["images"], sheet["warnings"]) for sheet in data["sheets"]],
                         [(PCB, 2, []), ("其他资料", 0, [])])
        self.assertFalse(self.state.exists())

    def test_protects_values_at_incompatible_image_anchors(self):
        with closing(Workbook()) as book:
            sheet = book.active
            sheet.merge_cells("A1:D1")
            sheet["A1"] = "原合并值"
            sheet["B2"] = "=1+1"
            for cell in ("A1", "B2", "B3", "B3"):
                sheet.add_image(ExcelImage(BytesIO(self.png)), cell)
            book.save(self.source)
        sheet, = read_workbook(self.source)
        self.assertEqual(sheet["image_count"], 4)
        self.assertEqual(len(sheet["warnings"]), 3)
        self.assertEqual([image["publish"] for image in sheet["embedded_images"]], [False, False, True, False])
        self.assertEqual(sheet["cells"][0][0]["value"], "原合并值")
        self.assertEqual(sheet["cells"][1][1]["formula"], "=1+1")

    def test_reports_missing_pillow_only_for_image_workbooks(self):
        plain = self.directory / "plain.xlsx"
        with closing(Workbook()) as book:
            book.save(plain)
        with patch.object(feishu_workbook, "PILImage", None):
            self.assertEqual(read_workbook(plain)[0]["embedded_images"], [])
            with self.assertRaisesRegex(ValueError, "Pillow"):
                read_workbook(self.source)

    def test_image_cli_uses_application_identity_and_temporary_png(self):
        image = read_workbook(self.source)[0]["embedded_images"][0]
        paths = []

        def run(args, *, cwd, **kwargs):
            self.assertEqual(args[:3], ["mock-lark-cli", "sheets", "+cells-set-image"])
            self.assertEqual(args[3:9], [*TARGET, "--range", "E12"])
            self.assertEqual(args[9], "--image")
            path = Path(cwd) / args[10]
            self.assertEqual(path.read_bytes(), self.png)
            self.assertEqual(args[11:], ["--as", "bot", "--format", "json"])
            paths.append(path)
            return SimpleNamespace(stdout='{"identity":"bot","ok":true,"data":{"file_token":"image-1"}}',
                                   stderr="", returncode=0)

        with patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(PUBLISH["Feishu"]("mock-lark-cli").image(TARGET, image), {"file_token": "image-1"})
        self.assertFalse(paths[0].exists())

    def test_retries_incomplete_legacy_receipt_through_image_command_only(self):
        sheet = read_workbook(self.source)[0]
        image = sheet["embedded_images"][0]
        receipt = PUBLISH["Receipt"](self.state, "test-fingerprint")
        legacy_step = f"{PCB}:image:E12"
        receipt.data.update(finished=[legacy_step], image_tokens={legacy_step: "legacy-upload"})
        receipt.save()
        failed = PUBLISH["CliError"]("+cells-set-image", {}, "断网")
        api = SimpleNamespace(image=Mock(side_effect=[failed, {"file_token": "image-1"}]))

        with self.assertRaises(PUBLISH["CliError"]):
            PUBLISH["publish_image"](api, receipt, TARGET, PCB, image)
        receipt = PUBLISH["Receipt"](self.state, "test-fingerprint")
        self.assertEqual(receipt.data["finished"], [legacy_step])
        PUBLISH["publish_image"](api, receipt, TARGET, PCB, image)
        receipt = PUBLISH["Receipt"](self.state, "test-fingerprint")
        PUBLISH["publish_image"](api, receipt, TARGET, PCB, image)
        self.assertEqual(api.image.call_count, 2)
        api.image.assert_called_with(TARGET, image)
        self.assertEqual(receipt.data["finished"], [legacy_step, STEP])

    def test_image_readback_rejects_plain_text_and_missing_image_tokens(self):
        image = read_workbook(self.source)[0]["embedded_images"][0]
        for value in ({"value": LABEL + "\n"},
                      {"rich_text": [{"type": "text", "image_token": "image-1"}]},
                      {"rich_text": [{"type": "embed-image"}]},
                      {"rich_text": [{"type": "embed-image", "image_token": ""}]}):
            with self.subTest(value=value):
                api = SimpleNamespace(call=Mock(return_value=image_readback("E12", value)))
                with self.assertRaisesRegex(ValueError, "E12.*缺少预期的单元格图片"):
                    PUBLISH["verify_image"](api, TARGET, PCB, image)

    def test_image_readback_rejects_a_different_cell(self):
        image = read_workbook(self.source)[0]["embedded_images"][0]
        value = {"rich_text": [{"type": "embed-image", "image_token": "image-1"}]}
        api = SimpleNamespace(call=Mock(return_value=image_readback("E13", value)))
        with self.assertRaisesRegex(ValueError, "E12.*回读范围不符"):
            PUBLISH["verify_image"](api, TARGET, PCB, image)

    def test_no_image_fingerprint_stays_compatible_and_includes_image_sha(self):
        pcb, plain = read_workbook(self.source)
        before = {k: v for k, v in plain.items() if k != "embedded_images"}
        legacy = hashlib.sha256(PUBLISH["json_text"]([1, "audit", None, [before]]).encode("utf-8")).hexdigest()
        self.assertEqual(PUBLISH["report_fingerprint"]("audit", None, [plain]), legacy)
        before = PUBLISH["report_fingerprint"]("audit", None, [pcb])
        pcb["embedded_images"][0]["sha256"] = "changed-image"
        self.assertNotEqual(PUBLISH["report_fingerprint"]("audit", None, [pcb]), before)

    def test_publish_writes_image_only_after_values_and_styles_and_reads_embed_image(self):
        sheet = read_workbook(self.source)[0]
        sheet["styles"]["row_sizes"] = [{"range": "12:12", "size": 180}]
        events = []
        rich = {}

        def call(operation, *args, payload=None):
            if operation == "+cells-get":
                cell = args[5]
                events.append(f"{operation}:{cell}")
                self.assertEqual(args, (*TARGET, "--range", cell, "--include", "value"))
                return image_readback(cell, rich[cell])
            events.append(operation)
            if operation == "+workbook-info":
                return {"sheets": [{"sheet_name": PCB, "sheet_id": "test-sheet"}]}
            if operation == "+cells-set":
                self.assertEqual(payload, [{"sheet_id": "test-sheet", "range": "A1:E15", "cells": sheet["cells"]}])
            self.assertIn(operation, {"+styles-put", "+cells-set"})
            return {"total": 1, "failed": 0, "succeeded": 1}

        def image(target, item):
            events.append(f"+cells-set-image:{item['cell']}")
            self.assertEqual(target, TARGET)
            cell = item["cell"]
            rich[cell] = {"rich_text": [{"type": "embed-image", "image_token": f"native-{cell}"}]}
            return {"file_token": f"uploaded-{cell}"}

        def values(spreadsheet, sheet_id, area):
            events.append(f"read:{area}")
            matrix = [[cell.get("value") for cell in row] for row in sheet["cells"]]
            matrix[11][4] = None
            return {"range": "test-sheet!A1:E15", "values": matrix}

        receipt = PUBLISH["Receipt"](self.state, "test-fingerprint")
        receipt.data.update(spreadsheet_token="test-book", url="https://example.invalid/report")
        PUBLISH["publish"](SimpleNamespace(call=call, image=image, values=values), receipt, "audit", None, [sheet])
        self.assertEqual(events, ["+workbook-info", "+cells-set", "+styles-put", "+cells-set-image:E12",
                                  "+cells-set-image:A15", "+workbook-info", "read:A1:E15",
                                  "+cells-get:E12", "+cells-get:A15"])
        self.assertTrue(receipt.data["complete"])
        self.assertIn(STEP, receipt.data["finished"])

    def test_verify_sheet_remains_strict_for_nonimage_values(self):
        sheet = read_workbook(self.source)[0]
        matrix = [[cell.get("value") for cell in row] for row in sheet["cells"]]
        matrix[11][1] = str(DISTANCE_MM)
        api = SimpleNamespace(values=Mock(return_value={"values": matrix}), call=Mock())
        with self.assertRaisesRegex(ValueError, "第 12 行第 2 列内容不符"):
            PUBLISH["verify_sheet"](api, TARGET[:2], sheet, {"sheet_id": "test-sheet"})
        api.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
