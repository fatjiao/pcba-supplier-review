"""Round-trip the schematic review layout and its navigation."""

from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from feishu_workbook import read_workbook


BUILD = run_path(str(SCRIPTS / "build-review.py"))
SCHEMATIC = "原理图评审"
DASHBOARD = BUILD["DASHBOARD_SHEET"]
PCB = "PCB爬电距离检查"


def review_input():
    parts = [
        {"ref": "Q2", "module": "AC", "decision": "待确认"},
        {"ref": "R1", "module": "Filter", "decision": "不合适"},
        {"ref": "C1", "module": "ac", "decision": "合适"},
        {"ref": "TP2", "module": "Test", "decision": "合适", "testPointHazard": "核对高压防护"},
        {"ref": "Q1", "module": "AC", "decision": "不适用", "role": "DNP 预留"},
    ]
    for part in parts:
        part.setdefault("role", "审核用途")
        part.update(calculation="选型计算", evidence="图面依据", note="选型备注")
    return {
        "project": "布局回归",
        "scope": "审核范围",
        "sources": {
            key: {"name": key, "location": "样件", "evidence": "输入资料", "coverage": "complete"}
            for key in ("schematic", "pcb", "bom", "checklist")
        },
        "inventory": {
            "schematicRefs": [part["ref"] for part in parts], "checklistRows": [], "bomLines": [],
        },
        "schematic": parts,
        "checklist": [],
        "comparison": [
            {"ref": part["ref"], "status": "原理图独有", "note": "无 BOM 原行", "bomEvidence": "完整 BOM"}
            for part in parts
        ],
        "moduleNotes": {"AC": "交流模块位置"},
        "pcbSafety": {
            "scope": "PCB 范围", "sources": ["板卡"],
            "rows": [{"id": "PCB-01", "status": "NC", "boundary": "边界", "metric": "间隙",
                      "location": "位置", "note": "不适用", "rule": "条款"}],
        },
        "systemChecks": [{"id": "SYS-01", "category": "整机", "priority": "P1", "owner": "工程师",
                          "topic": "检查项", "basis": "依据", "action": "复核", "status": "待排查",
                          "relatedRefs": ["Q2"]}],
        "missingMaterials": [{"id": "DOC-01", "category": "资料", "priority": "P2", "provider": "工程师",
                              "document": "图档", "purpose": "补充依据", "status": "待提供", "relatedRefs": ["整板"]}],
        "circuitFindings": [{"id": "CIR-01", "module": "AC", "title": "检查项", "evidence": "依据",
                             "note": "结论备注", "status": "NG"}],
    }


class SchematicWorkbookTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.data = review_input()

    def build(self, *flags, name="review"):
        source = self.directory / "review.json"
        source.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        output = self.directory / f"{name}.xlsx"
        args = ["build-review.py", str(source), str(output), *flags]
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()):
            BUILD["main"]()
        return output

    def test_schematic_details_summary_and_dashboard_links(self):
        output = self.build("--dashboard")
        with closing(load_workbook(output)) as workbook, closing(load_workbook(output, data_only=True)) as values:
            sheet = workbook[SCHEMATIC]
            cached = values[SCHEMATIC]
            self.assertEqual(sheet.freeze_panes, "C7")
            self.assertEqual(sheet["B6"].value, "位号")
            self.assertEqual(sheet.tables["SchematicSelection"].ref, "A6:L11")
            self.assertEqual([sheet[f"B{row}"].value for row in range(7, 12)], ["Q2", "Q1", "R1", "C1", "TP2"])
            self.assertTrue(all(sheet[f"K{row}"].value is None for row in range(7, 12)))
            self.assertTrue(all(cell.value is None for cell in sheet[12]))
            self.assertEqual(sheet["A13"].value, "功能模块汇总")
            self.assertEqual(sheet["A14"].value, "功能模块")
            self.assertEqual(sheet["E15"].value, "交流模块位置")
            self.assertFalse(any(dim.hidden or dim.outlineLevel or dim.collapsed
                                 for dim in sheet.row_dimensions.values()))

            for fragment in ("COUNTA(A15:A18)", "SUM(B15:B18)", "SUM(C15:C18)", "SUM(D15:D18)"):
                self.assertIn(fragment, sheet["A5"].value)
            self.assertIn("4 个功能模块 · 5 个位号 · 不合适 1 · 待确认 1", cached["A5"].value)
            modules = (("AC", 2, 0, 1), ("Filter", 1, 1, 0), ("ac", 1, 0, 0), ("Test", 1, 0, 0))
            for row, expected in enumerate(modules, 15):
                exact = f"EXACT($A$7:$A$11,$A{row})"
                self.assertEqual(sheet[f"B{row}"].value, f"=SUMPRODUCT(--{exact})")
                for column, decision in (("C", "不合适"), ("D", "待确认")):
                    self.assertEqual(sheet[f"{column}{row}"].value,
                                     f'=SUMPRODUCT(--{exact},--($H$7:$H$11="{decision}"))')
                self.assertEqual(tuple(cached[f"{column}{row}"].value for column in "ABCD"), expected)
            for address, destination, label in (("E5", "A13", "↓ 模块汇总"), ("E13", "C7", "↑ 返回顶部")):
                self.assertEqual(sheet[address].value, f'=HYPERLINK("#\'{SCHEMATIC}\'!{destination}","{label}")')
                self.assertEqual(cached[address].value, label)
            self.assertEqual(sheet["L1"].value, f'=HYPERLINK("#\'{DASHBOARD}\'!A1","← 返回总览")')

            dashboard = workbook[DASHBOARD]
            self.assertIn(f"'{SCHEMATIC}'!H7:H11", dashboard["B5"].value)
            part_links = {row[2].value: row[6].value for row in dashboard.iter_rows()
                          if row[1].value == SCHEMATIC and row[2].value in {"Q2", "R1", "TP2"}}
            self.assertEqual(part_links, {
                ref: f'=HYPERLINK("#\'{SCHEMATIC}\'!A{row}","查看")'
                for ref, row in (("Q2", 7), ("R1", 9), ("TP2", 11))
            })
            test_point_row, = [row[0].row for row in sheet.iter_rows(min_row=19) if row[0].value == "TP2"]
            self.assertEqual(sheet[f"B{test_point_row}"].value, f'=HYPERLINK("#\'{SCHEMATIC}\'!B11","查看")')
            self.assertTrue(any(row[0].value == "CIR-01" for row in sheet.iter_rows(min_row=test_point_row + 1)))

        payload = read_workbook(output)
        self.assertEqual(len(payload), 7)
        self.assertEqual({item["name"]: item["warnings"] for item in payload},
                         {item["name"]: [] for item in payload})
        schematic = next(item for item in payload if item["name"] == SCHEMATIC)
        self.assertEqual(schematic["styles"]["freeze"], {"rows": 6, "cols": 2})
        self.assertEqual(schematic["filter_range"], "A6:L11")

    def test_cli_modes_keep_the_expected_sheets(self):
        full = [SCHEMATIC, "原理图Checklist", "原理图与BOM", PCB, BUILD["SYSTEM_SHEET"], BUILD["MATERIALS_SHEET"]]
        for flags, expected, name in (
            ((), full, "full"),
            (("--pcb-only",), [PCB], "pcb"),
            (("--pcb-only", "--dashboard"), [DASHBOARD, PCB], "pcb-dashboard"),
        ):
            with self.subTest(flags=flags), closing(load_workbook(self.build(*flags, name=name))) as workbook:
                self.assertEqual(workbook.sheetnames, expected)
                if SCHEMATIC in expected:
                    self.assertEqual(workbook[SCHEMATIC].freeze_panes, "C7")
                    self.assertIsNone(workbook[SCHEMATIC]["L1"].value)

    def test_no_schematic_details_keep_the_header_and_empty_state(self):
        self.data["inventory"]["schematicRefs"] = []
        for key in ("schematic", "comparison", "systemChecks", "circuitFindings"):
            self.data[key] = []
        output = self.build("--dashboard")
        with closing(load_workbook(output)) as workbook:
            sheet = workbook[SCHEMATIC]
            self.assertEqual(sheet.freeze_panes, "C7")
            self.assertEqual(sheet["B6"].value, "位号")
            self.assertIn("没有可列的原理图位号", sheet["A7"].value)
            self.assertNotIn("SchematicSelection", sheet.tables)
            self.assertEqual(sheet["A9"].value, "功能模块汇总")
            self.assertIn(f"#'{SCHEMATIC}'!A9", sheet["E5"].value)
            self.assertEqual(workbook[DASHBOARD]["B5"].value, 0)


if __name__ == "__main__":
    unittest.main()
