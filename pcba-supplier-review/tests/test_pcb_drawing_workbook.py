"""Round-trip synthetic PCB drawing review rows, navigation and native Excel pictures."""

from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from openpyxl.utils.units import EMU_to_pixels
from PIL import Image


BASE = run_path(str(Path(__file__).with_name("test_review_workbook.py")))
BUILD, DASHBOARD = BASE["BUILD"], BASE["DASHBOARD"]
DRAWING = "PCB图纸评审"


def drawing_input():
    rows = []
    for index, decision in enumerate(("NG", "关注", "待确认", "OK", "NC"), 1):
        rows.append({"id": f"PCBR-{index:02}", "category": "布局与热应力", "priority": "P1",
                     "item": "热距", "target": f"Q{index} / EC{index}", "location": f"顶层 ({index}, 2) mm",
                     "standard": "合成判据", "finding": "合成测量与图面复核",
                     "decision": decision, "action": f"复核散热条件，Pads6 #{index}"})
    return {"scope": "合成双面板", "sources": ["example.PcbDoc"], "rows": rows,
            "boardSummary": {"铜层": 2, "视图": ["顶层", "底层"]}}


class DrawingWorkbookTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.review = drawing_input()

    def picture(self, name="crop.png", size=(960, 500)):
        Image.new("RGB", size, "teal").save(self.directory / name)
        return name

    def cli(self, data, *flags, name="drawing"):
        source = self.directory / "review.json"
        source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        target = self.directory / f"{name}.xlsx"
        with patch.object(sys, "argv", ["build-review.py", str(source), str(target), *flags]), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            BUILD["main"]()
        return target

    def test_full_report_sheet_order_metrics_filter_and_navigation(self):
        data = BASE["review_input"]()
        data["pcbReview"] = self.review
        output = self.cli(data, "--dashboard")
        with closing(load_workbook(output)) as book, closing(load_workbook(output, data_only=True)) as cached:
            self.assertEqual(book.sheetnames, [DASHBOARD, "原理图评审", "原理图Checklist", "原理图与BOM",
                                               "PCB爬电距离检查", DRAWING, "整机协同排查", "待补充资料清单"])
            sheet = book[DRAWING]
            self.assertEqual(sheet.freeze_panes, "C6")
            self.assertEqual(sheet.sheet_view.zoomScale, 90)
            self.assertEqual(sheet.page_setup.orientation, "landscape")
            self.assertEqual(str(sheet.page_setup.paperSize), str(sheet.PAPERSIZE_A4))
            self.assertEqual(sheet.page_setup.fitToWidth, 1)
            self.assertIn("铜层 2", sheet["A3"].value)
            self.assertEqual(sheet.tables["PcbDrawingReview"].autoFilter.ref, "A5:K10")
            self.assertEqual([cell.value for cell in sheet[5]],
                             ["编号", "评审维度", "优先级", "检查项", "涉及位号／网络", "图面定位与附图",
                              "规范／判据", "实测几何与视觉复核结果", "结论", "整改建议与证据溯源", "工程师复核结论"])
            self.assertEqual([cached[DRAWING][column + "4"].value for column in "BDFHJ"], [5, 1, 2, 1, 1])
            self.assertEqual(sheet["B4"].value, "=COUNTA(A6:A10)")
            self.assertEqual(sheet["F4"].value, '=COUNTIF(I6:I10,"关注")+COUNTIF(I6:I10,"待确认")')
            for cells in sheet.iter_rows(min_row=6, max_row=10):
                self.assertIsNone(cells[-1].value)
                self.assertEqual(cells[-1].fill.fgColor.rgb[-6:], BUILD["EDIT"])
                for cell in cells:
                    self.assertEqual((cell.font.name, cell.font.sz), ("Microsoft YaHei", 10))
                    self.assertEqual(cell.border.right.style, "thin")
            self.assertEqual(sheet["K1"].value, f'=HYPERLINK("#\'{DASHBOARD}\'!A1","← 返回总览")')
            self.assertEqual(book[DASHBOARD]["A9"].value, DRAWING)
            self.assertEqual(cached[DASHBOARD]["B9"].value, 3)
            self.assertEqual(book[DASHBOARD]["B9"].value, "=" + "+".join(
                f'COUNTIF(\'{DRAWING}\'!I6:I10,"{code}")' for code in ("NG", "关注", "待确认")))
            links = {cells[2].value: cells[6].value for cells in book[DASHBOARD].iter_rows()
                     if cells[1].value == DRAWING}
            self.assertEqual(links, {f"PCBR-{index:02}": f'=HYPERLINK("#\'{DRAWING}\'!A{index+5}","查看")'
                                     for index in (1, 2, 3)})

    def test_standalone_cli_and_safety_only_do_not_fetch_other_chapters(self):
        data = {"pcbReview": self.review, "pcbSafety": {}, "systemChecks": "ignore"}
        self.review["boardSummary"] = "合成板框"
        self.review["rows"][0].update(finding="文本\n" * 40, target="=1+1")
        for flags, names in (((), [DRAWING]), (("--dashboard",), [DASHBOARD, DRAWING])):
            with self.subTest(flags=flags):
                output = self.cli(data, "--pcb-review-only", *flags, name=f"solo{len(names)}")
                with closing(load_workbook(output)) as book:
                    self.assertEqual(book.sheetnames, names)
                    self.assertEqual(book[DRAWING]["A3"].value, "合成板框")
                    self.assertEqual(book[DRAWING]["E6"].data_type, "s")
                    self.assertEqual(book[DRAWING].row_dimensions[6].height, 409)
                    if flags:
                        self.assertEqual(book[DASHBOARD]["A2"].value, self.review["scope"])
                        self.assertEqual(book[DASHBOARD]["A5"].value, DRAWING)
        data = BASE["review_input"]()
        data["pcbReview"] = self.review
        with closing(load_workbook(self.cli(data, "--pcb-only"))) as book:
            self.assertEqual(book.sheetnames, ["PCB爬电距离检查"])
        with self.assertRaises(SystemExit):
            self.cli(data, "--pcb-only", "--pcb-review-only")

    def test_omitted_null_and_empty_have_unchanged_legacy_layouts(self):
        for extra, dashboard, count in ((False, False, 4), (False, True, 5), (True, False, 6), (True, True, 7)):
            data = BASE["review_input"]()
            if not extra:
                data.pop("systemChecks")
                data.pop("missingMaterials")
            baseline = BUILD["workbook_report"](data, self.directory, with_dashboard=dashboard)
            self.assertEqual(len(baseline.book.sheetnames), count)
            for blank in (None, []):
                with self.subTest(count=count, blank=blank):
                    report = BUILD["workbook_report"](dict(data, pcbReview=blank), self.directory,
                                                      with_dashboard=dashboard)
                    self.assertEqual(report.book.sheetnames, baseline.book.sheetnames)
                    self.assertEqual(report.formulas, baseline.formulas)
                    self.assertEqual(report.details, baseline.details)
                    self.assertEqual(report.problems, baseline.problems)
                    for original, actual in zip(baseline.book, report.book):
                        self.assertEqual(list(original.values), list(actual.values))

    def test_inline_labels_anchors_original_resolution_and_appendix(self):
        rows = self.review["rows"]
        rows[0].update(inlineImage=self.picture(), inlineLabel="顶层\n Q1 / EC1")
        rows[1]["inlineImage"] = {"file": "crop.png", "inlineLabel": "底层 EC2"}
        self.review["figures"] = [
            {"rowId": rows[0]["id"], "path": "crop.png", "source": "Tracks6 #2"},
            {"rowId": rows[2]["id"], "path": "crop.png"},
            {"rowId": rows[2]["id"], "path": "crop.png", "appendix": True},
            {"path": self.picture("overview.png", (3000, 1500)), "title": "整板复核"},
        ]
        report = BUILD["workbook_report"]({"pcbReview": self.review}, self.directory, pcb_review_only=True)
        output = self.directory / "pictures.xlsx"
        BUILD["export_report"](report, output)
        BUILD["verify_report"](output, report)
        with closing(load_workbook(output)) as book:
            sheet = book[DRAWING]
            self.assertEqual([sheet[f"F{row}"].value for row in (6, 7, 8)],
                             ["顶层 Q1 / EC1", "底层 EC2", rows[2]["location"]])
            self.assertIn("Tracks6 #2", sheet["J6"].value)
            self.assertIn(rows[0]["location"], sheet["J6"].value)
            self.assertEqual(len(sheet._images), 5)
            for row, picture in enumerate(sheet._images[:3], 6):
                anchor = picture.anchor
                self.assertEqual((anchor._from.row, anchor._from.col), (row - 1, 5))
                self.assertEqual(EMU_to_pixels(anchor._from.rowOff), 24)
                self.assertEqual(EMU_to_pixels(anchor.ext.cy), 142)
                self.assertGreaterEqual(sheet.row_dimensions[row].height, 130)
                self.assertTrue(sheet[f"F{row}"].alignment.shrink_to_fit)
                self.assertFalse(sheet[f"F{row}"].alignment.wrap_text)
            for picture in sheet._images[3:]:
                self.assertEqual(picture.anchor._from.col, 0)
                self.assertGreater(picture.anchor._from.row, 10)
            self.assertEqual(sheet._images[-1].width, 3000)
            self.assertLess(sheet.row_dimensions[9].height, 130)

    def test_verify_detects_displaced_images_and_lost_findings(self):
        self.review["rows"][0]["inlineImage"] = self.picture()
        self.review["figures"] = [{"path": "crop.png"}]
        report = BUILD["workbook_report"]({"pcbReview": self.review}, self.directory, pcb_review_only=True)
        output = self.directory / "original.xlsx"
        BUILD["export_report"](report, output)
        for change in ("inline", "appendix", "finding"):
            with self.subTest(change=change), closing(load_workbook(output)) as book:
                sheet = book[DRAWING]
                if change == "finding":
                    sheet["H6"] = "替换"
                else:
                    sheet._images[int(change == "appendix")].anchor._from.row += 1
                raw, candidate = self.directory / "raw.xlsx", self.directory / "altered.xlsx"
                book.save(raw)
                BUILD["cache_workbook"](raw, candidate, report)
                with self.assertRaisesRegex(ValueError, "锚点|内容"):
                    BUILD["verify_report"](candidate, report)

    def test_invalid_review_fragment_and_fields_rejected(self):
        bad_reviews = [None, [], False, [self.review], {}, dict(self.review, rows=[]),
                       dict(self.review, scope="  "), dict(self.review, sources=[]),
                       dict(self.review, sources=[42]), dict(self.review, boardSummary=42),
                       dict(self.review, figures="one.png"), dict(self.review, figures=[{}]),
                       dict(self.review, figures=[{"path": "test.png", "rowId": "PCBR-99"}])]
        for field in BUILD["PCB_REVIEW_FIELDS"]:
            bad = deepcopy(self.review)
            del bad["rows"][1][field]
            bad_reviews.append(bad)
        for field, value in (("id", "PCBR-01"), ("id", "PCBR-00"), ("id", "PCBR-2"), ("id", "PCB-02"),
                             ("priority", "P3"), ("decision", "通过"), ("action", "  "), ("item", "\x01"),
                             ("finding", "x" * 32768), ("inlineImage", []), ("inlineLabel", 22)):
            bad = deepcopy(self.review)
            bad["rows"][1][field] = value
            bad_reviews.append(bad)
        for case, data in enumerate(bad_reviews):
            with self.subTest(case=case), self.assertRaises(ValueError):
                BUILD["workbook_report"]({"pcbReview": data}, self.directory, pcb_review_only=True)


if __name__ == "__main__":
    unittest.main()
