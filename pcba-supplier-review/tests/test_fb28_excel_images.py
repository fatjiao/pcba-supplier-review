"""Verify PCB evidence pictures and their traceability in the Excel report."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import load_workbook
from openpyxl.styles import Font
from openpyxl.utils.units import EMU_to_pixels
from PIL import Image


BUILD = run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "build-review.py"))
PCB = BUILD["PCB_SHEET"]
LOCATION = "DEMO_PRIMARY_COPPER_BOTTOM 至 DEMO_SECONDARY_RETURN\nJ4-1 / Pads6 #7 → Tracks6 #11"
NG_LABEL = "J4-1 → DEMO_RET (4.0, 7.5) [bottom]"
AMBER_LABEL = "K1-2 → C2-1 (8.0, 3.5) [top]"


def pcb_data():
    shared = {"boundary": "一次侧到二次侧", "metric": "间隙", "location": LOCATION,
              "note": "设计复核备注。", "rule": "公司检查表第 7 行"}
    return {"project": "嵌图合成样例", "pcbSafety": {"scope": "板卡范围", "sources": ["合成量测"], "rows": [
        dict(shared, id="PCB-01", status="NG", measured=7.625, limit=9, target=10),
        dict(shared, id="PCB-02", status="OK", measured=14.125, limit=12, target=16, amber=True),
        dict(shared, id="PCB-03", status="OK", measured=14.125, limit=12, target=14),
    ]}}


class PCBExcelImageTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        for filename in ("first.png", "second.png", "appendix.png"):
            Image.new("RGB", (960, 500), "white").save(self.directory / filename)
        self.data = pcb_data()
        self.pcb = self.data["pcbSafety"]

    def export(self, name="report"):
        report = BUILD["workbook_report"](self.data, self.directory, pcb_only=True)
        output = self.directory / f"{name}.xlsx"
        BUILD["export_report"](report, output)
        return output, report

    def ng_figure(self):
        return {"path": "first.png", "rowId": "PCB-01", "inlineLabel": NG_LABEL,
                "title": "局部证据", "source": "示例底面 / Pads6 #7 → Tracks6 #11"}

    def test_ng_and_amber_embed_in_position_cells_with_compact_evidence(self):
        self.pcb["figures"] = [self.ng_figure()]
        self.pcb["rows"][1]["inlineImage"] = {"file": "second.png", "inlineLabel": AMBER_LABEL}
        output, report = self.export()
        BUILD["verify_report"](output, report)
        with closing(load_workbook(output)) as workbook, closing(load_workbook(output, data_only=True)) as cached:
            sheet = workbook[PCB]
            ng, amber, ok = (row for row, *_ in report.details[PCB])
            self.assertEqual([sheet[f"D{row}"].value for row in (ng, amber, ok)],
                             [NG_LABEL, AMBER_LABEL, LOCATION])
            self.assertEqual(sheet[f"K{ng}"].value, f"设计复核备注。\n溯源：{self.ng_figure()['source']}")
            self.assertEqual(sheet[f"K{amber}"].value, f"设计复核备注。\n溯源：{' '.join(LOCATION.splitlines())}")
            self.assertEqual(sheet[f"J{amber}"].value, "OK")
            self.assertEqual(sheet[f"I{ng}"].value, f'=IF(COUNT(G{ng}:H{ng})=2,H{ng}-G{ng},"")')
            self.assertAlmostEqual(cached[PCB][f"I{ng}"].value, -2.375)
            self.assertAlmostEqual(cached[PCB][f"I{amber}"].value, -1.875)
            self.assertGreaterEqual(sheet.column_dimensions["D"].width, 42)
            self.assertEqual(len(sheet._images), 2)
            for row, image in zip((ng, amber), sheet._images):
                self.assertEqual((image.anchor._from.row + 1, image.anchor._from.col + 1), (row, 4))
                self.assertEqual(EMU_to_pixels(image.anchor._from.rowOff), 24)
                self.assertGreaterEqual(sheet.row_dimensions[row].height, 130)
                self.assertEqual((EMU_to_pixels(image.anchor.ext.cx), EMU_to_pixels(image.anchor.ext.cy)),
                                 (273, 142))
                self.assertEqual(sheet[f"D{row}"].font.name, "Microsoft YaHei")
                self.assertEqual(sheet[f"D{row}"].alignment.vertical, "top")
                self.assertFalse(sheet[f"D{row}"].alignment.wrap_text)
            self.assertLess(sheet.row_dimensions[ok].height, 130)

    def test_legacy_traces_with_duplicate_original_records_are_condensed(self):
        row = self.pcb["rows"][0]
        location = ("原量测路径\nbottom J4-1 DEMO_PRI Pads6 #7 @160 (4.000, 7.500) mm"
                    " → bottom DEMO_RET Tracks6 #11 @220 (10.000, 7.500) mm")
        source = ("demo.PcbDoc / bottom J4-1 DEMO_PRI Pads6 #7 @160 (4.0, 7.5) mm"
                  " → top DEMO_RET Tracks6 #13 @260 (11.0, 7.5) mm / 跨面桥接 board-edge-1 (6.0, 5.0) mm")
        method = "PCB 名义几何，板面爬电，范围 demo-isolation / all-surfaces。"
        row.update(location=location, evidence=method,
                   note=f"距离低于安规底线 J。 {method}\n原位点与记录：{location}"
                        f"\n原定位与端点 {location}\n局部图依据 {source}\n复核开槽后重新量测。")
        digest = sha256(b"synthetic board fixture").hexdigest()
        self.pcb["sources"].append(f"demo.PcbDoc SHA-256 {digest}")
        self.pcb["figures"] = [dict(self.ng_figure(), source=source)]
        output, report = self.export()
        with closing(load_workbook(output)) as workbook:
            sheet = workbook[PCB]
            ng = report.details[PCB][0][0]
            self.assertEqual(sheet[f"D{ng}"].value, NG_LABEL)
            self.assertEqual(sheet[f"K{ng}"].value,
                             "距离低于安规底线 J。 复核开槽后重新量测。\n"
                             "溯源：bottom J4-1 DEMO_PRI Pads6 #7 → top DEMO_RET Tracks6 #13 / 跨面桥接 board-edge-1 (6.0, 5.0) mm"
                             " / 原始记录 Tracks6 #11")

    def test_direct_reference_merges_metadata_and_keeps_appendix_figures(self):
        self.pcb["rows"][0]["inlineImage"] = "first.png"
        related = self.ng_figure()
        self.pcb["figures"] = [
            related,
            dict(related, path="appendix.png", title="显式附图", appendix=True),
            dict(related, path="appendix.png", title="未关联附图", rowId="UNKNOWN"),
            dict(related, path="appendix.png", title="普通 OK 附图", rowId="PCB-03"),
            {"path": "second.png", "title": "旧版附图", "source": "旧版图档", "rowId": "PCB-02"},
        ]
        output, report = self.export()
        with closing(load_workbook(output)) as workbook:
            sheet = workbook[PCB]
            ng, amber, ok = (row for row, *_ in report.details[PCB])
            self.assertEqual(sheet[f"D{ng}"].value, NG_LABEL)
            self.assertIn(related["source"], sheet[f"K{ng}"].value)
            self.assertEqual(sheet[f"D{amber}"].value, "PCB-02 · 局部定位")
            self.assertIn("旧版图档", sheet[f"K{amber}"].value)
            self.assertEqual(len(sheet._images), 5)
            anchors = [image.anchor._from for image in sheet._images]
            self.assertEqual((anchors[0].row + 1, anchors[0].col + 1), (ng, 4))
            self.assertEqual((anchors[1].row + 1, anchors[1].col + 1), (amber, 4))
            for anchor in anchors[2:]:
                self.assertEqual(anchor.col, 0)
                self.assertGreater(anchor.row + 1, ok)

    def test_without_images_retains_original_position_and_row_format(self):
        output, report = self.export()
        with closing(load_workbook(output)) as workbook:
            sheet = workbook[PCB]
            self.assertEqual(sheet._images, [])
            self.assertEqual(sheet.column_dimensions["D"].width, 46)
            for row, *_ in report.details[PCB]:
                self.assertEqual(sheet[f"D{row}"].value, LOCATION)
                self.assertEqual(sheet[f"K{row}"].value, "设计复核备注。")
                self.assertTrue(sheet[f"D{row}"].alignment.wrap_text)
                self.assertLess(sheet.row_dimensions[row].height, 130)

    def test_verify_report_detects_changed_anchor_row_height_and_font(self):
        self.pcb["figures"] = [self.ng_figure()]
        output, report = self.export()
        row = report.details[PCB][0][0]
        for change, message in (("anchor", "锚点"), ("height", "行高"), ("font", "格式")):
            with self.subTest(change=change), closing(load_workbook(output)) as workbook:
                sheet = workbook[PCB]
                if change == "anchor":
                    sheet._images[0].anchor._from.rowOff = 0
                elif change == "height":
                    sheet.row_dimensions[row].height = 34
                else:
                    sheet[f"D{row}"].font = Font(name="Calibri", size=10)
                raw, candidate = self.directory / f"raw-{change}.xlsx", self.directory / f"{change}.xlsx"
                workbook.save(raw)
                BUILD["cache_workbook"](raw, candidate, report)
                with self.assertRaisesRegex(ValueError, message):
                    BUILD["verify_report"](candidate, report)


if __name__ == "__main__":
    unittest.main()
