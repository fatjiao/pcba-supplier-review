#!/usr/bin/env python3
"""Build and verify a PCBA review workbook from review.json using openpyxl."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from copy import copy
from itertools import groupby
import json
import math
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from unicodedata import east_asian_width
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.utils.indexed_list import IndexedList
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo


NAVY, INK, PALE, SCOPE_BG = "183A59", "223346", "EAF2F8", "EEF4FA"
EDIT, RED, GREEN, GRAY, AMBER, WARN = "FFF2CF", "FCE8E3", "E6F4EA", "F1F4F7", "FFE994", "FDEBD0"
WHITE, STRIPE = "FFFFFF", "F8FAFC"
STATUS_INK = {GREEN: "1E5E35", RED: "9E2A2B", WARN: "7A4100", AMBER: "533B00",
              GRAY: "4A6074", PALE: NAVY}
GRID_SIDE = Side(style="thin", color="D5DFE9")
BAND_SIDE = Side(style="thin", color="9FB3C8")
HEADER_SIDE = Side(style="medium", color=NAVY)
GRID = Border(left=GRID_SIDE, right=GRID_SIDE, top=GRID_SIDE, bottom=GRID_SIDE)
BAND_BORDER = Border(left=BAND_SIDE, right=BAND_SIDE, top=BAND_SIDE, bottom=BAND_SIDE)
HEADER_BORDER = Border(left=GRID_SIDE, right=GRID_SIDE, top=BAND_SIDE, bottom=HEADER_SIDE)
FONT = "Microsoft YaHei"
BODY_LINE_HEIGHT = 16.5
MAX_ROW_HEIGHT = 409
MAX_CELL_TEXT_LENGTH = 32_767
SOURCE_LABELS = {"schematic": "SCH", "pcb": "PCB", "bom": "BOM", "checklist": "Checklist"}
COVERAGE = {"complete": "已枚举", "partial": "部分读取", "unavailable": "未取得"}
REASONS = {
    "verified": ("OK", ""), "mismatch": ("NG", "已见差异。"),
    "recommendation": ("NG", "建议项差异。"), "missing": ("NG", "本次通过依据不足。"),
    "not-applicable": ("NC", "不适用。"),
}
SELECTION = {"合适": GREEN, "不合适": RED, "待确认": WARN, "不适用": GRAY}
CHECK_CODES = {"OK": GREEN, "NG": RED, "NC": GRAY}
PRIORITIES = ("P0", "P1", "P2", "Info")
SYSTEM_SHEET = "整机协同排查"
MATERIALS_SHEET = "待补充资料清单"
DASHBOARD_SHEET = "工程师整改总览"
RISK_CODES = {"P0": RED, "P1": WARN, "P2": PALE, "Info": GRAY, "未分级": GRAY}
SYSTEM_STATUSES = {"待排查": WARN, "已确认": GREEN, "不适用": GRAY}
SYSTEM_ID_PATTERN = r"SYS-[0-9]{2,}"
MATERIAL_STATUSES = {"待提供": WARN, "已提供": GREEN, "不适用": GRAY}
MATERIAL_ID_PATTERN = r"DOC-[0-9]{2,}"
INVALID_XML_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
COMPARISON_STATUSES = (
    "图表差异", "BOM独有", "原理图独有", "规格待核", "装配预留", "无位号料件",
    "可比字段相符", "图示NC", "测试点", "编译遮罩",
)
COMPARISON_COLORS = dict(zip(COMPARISON_STATUSES, (RED, WARN, WARN, WARN, GRAY, GRAY,
                                                 GREEN, GRAY, GRAY, GRAY)))
SHEET_XML = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_XML = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def require_text(value, name):
    require(isinstance(value, str) and value.strip(), f"缺少 {name}。")


def unique_strings(values, label):
    require(isinstance(values, list), f"{label}必须是列表。")
    entries = set()
    for value in values:
        require_text(value, label)
        require(value not in entries, f"{label}有重复项 {value}。")
        entries.add(value)
    return entries


def require_same(expected, actual, label):
    if expected != actual:
        missing = ", ".join(sorted(map(str, expected - actual))[:6]) or "0"
        extra = ", ".join(sorted(map(str, actual - expected))[:6]) or "0"
        raise ValueError(f"{label}与源清单不符。缺 {missing}，多 {extra}。")


def object_rows(container, key, label):
    rows = container.get(key)
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
            f"{label}必须是明细列表。")
    return rows


def validated_system_checks(data):
    if "systemChecks" not in data:
        return []
    rows = object_rows(data, "systemChecks", f"systemChecks（{SYSTEM_SHEET}）")
    ids = set()
    for index, row in enumerate(rows):
        label = f"systemChecks[{index}]"
        for field in ("id", "category", "priority", "owner", "topic", "basis", "action", "status"):
            require_text(row.get(field), f"{label}.{field}")
        check_id = row["id"]
        require(re.fullmatch(SYSTEM_ID_PATTERN, check_id),
                f"{label}.id 必须为 SYS- 加至少两位数字。")
        require(check_id not in ids, f"{label}.id 重复：{check_id}。")
        ids.add(check_id)
        require(row["priority"] in PRIORITIES, f"{label}.priority 必须为 P0、P1、P2 或 Info。")
        require(row["status"] in SYSTEM_STATUSES,
                f"{label}.status 必须为待排查、已确认或不适用。")
        refs_label = f"{label}.relatedRefs"
        refs = unique_strings(row.get("relatedRefs"), refs_label)
        require(refs, f"{refs_label} 至少须包含一个关联位号。")
        require(all(ref == ref.strip() for ref in refs), f"{refs_label} 的位号首尾不能包含空白。")
    return rows


def require_material_text(value, label):
    require(not INVALID_XML_CHARACTERS.search(value), f"{label} 含 Excel 不支持的字符。")
    require(len(value.encode("utf-16-le")) // 2 <= MAX_CELL_TEXT_LENGTH,
            f"{label} 超出 Excel 单元格容量，请拆分资料条目或核对范围。")


def validated_missing_materials(data):
    if "missingMaterials" not in data:
        return []
    rows = object_rows(data, "missingMaterials", f"missingMaterials（{MATERIALS_SHEET}）")
    ids = set()
    for index, row in enumerate(rows):
        label = f"missingMaterials[{index}]"
        for field in ("id", "category", "priority", "provider", "document", "purpose", "status"):
            value = row.get(field)
            field_label = f"{label}.{field}"
            require_text(value, field_label)
            require_material_text(value, field_label)
        doc_id = row["id"]
        require(re.fullmatch(MATERIAL_ID_PATTERN, doc_id),
                f"{label}.id 必须为 DOC- 加至少两位数字。")
        require(doc_id not in ids, f"{label}.id 重复：{doc_id}。")
        ids.add(doc_id)
        require(row["priority"] in PRIORITIES, f"{label}.priority 必须为 P0、P1、P2 或 Info。")
        require(row["status"] in MATERIAL_STATUSES,
                f"{label}.status 必须为待提供、已提供或不适用。")
        require(row["provider"] == row["provider"].strip(), f"{label}.provider 首尾不能包含空白。")
        refs_label = f"{label}.relatedRefs"
        refs = row.get("relatedRefs")
        unique_strings(refs, refs_label)
        require(refs, f"{refs_label} 至少须包含一个关联位号或范围。")
        require(all(ref == ref.strip() for ref in refs), f"{refs_label} 的关联项首尾不能包含空白。")
        require_material_text("、".join(refs), refs_label)
    return rows


def validate_complete(input_data):
    require_text(input_data.get("scope"), "核对范围与版次关系")
    sources = input_data.get("sources")
    require(isinstance(sources, dict), "缺少来源记录。")
    for key, label in SOURCE_LABELS.items():
        source = sources.get(key)
        require(isinstance(source, dict), f"缺少 {label} 来源记录。")
        for field in ("name", "location", "evidence"):
            require_text(source.get(field), f"{label} {field}")
        require(source.get("coverage") in COVERAGE, f"{label} 覆盖状态不合法。")
        digest = source.get("sha256")
        if digest is not None:
            require(isinstance(digest, str) and re.fullmatch("[0-9a-fA-F]{64}", digest),
                    f"{label} SHA-256 不合法。")

    inventory = input_data.get("inventory")
    require(isinstance(inventory, dict), "缺少独立来源清单。")
    schematic_refs = unique_strings(inventory.get("schematicRefs"), "原理图位号清单")
    checklist_keys = unique_strings(inventory.get("checklistRows"), "Checklist 原行清单")
    lines = object_rows(inventory, "bomLines", "BOM 原行清单")
    unique_strings([row.get("line") for row in lines], "BOM 原行键")
    for key, count in (("schematic", len(schematic_refs)), ("checklist", len(checklist_keys)),
                       ("bom", len(lines))):
        require(sources[key]["coverage"] != "unavailable" or count == 0,
                f"{SOURCE_LABELS[key]} 标为未取得但清单非空。")

    schematic = object_rows(input_data, "schematic", "原理图选型")
    require_same(schematic_refs, unique_strings([row.get("ref") for row in schematic],
                                                "原理图评审位号"), "原理图评审")
    for row in schematic:
        for key in ("module", "role", "calculation", "evidence"):
            require_text(row.get(key), f"{row['ref']} {key}")
        require(row.get("decision") in SELECTION, f"{row['ref']} 的选型结论不合法。")
        if row["decision"] != "合适":
            require_text(row.get("note"), f"{row['ref']} 选型备注")

    checklist = object_rows(input_data, "checklist", "原理图 Checklist")
    require_same(checklist_keys, unique_strings([row.get("location") for row in checklist],
                                                "Checklist 输出原行"), "Checklist")
    for row in checklist:
        for key in ("id", "requirement", "evidence", "note"):
            require_text(row.get(key), f"{row['location']} {key}")
        require(row.get("reason") in REASONS and REASONS[row["reason"]][0] == row.get("decision"),
                f"{row['location']} 的 AI 结论与原因类型不匹配。")

    expected_pairs, bom_refs = set(), set()
    for line in lines:
        refs = unique_strings(line.get("refs"), f"BOM {line['line']} 位号")
        bom_refs.update(refs)
        expected_pairs.update((line["line"], ref) for ref in (refs or {None}))
    observed_pairs, seen_schematic, schematic_only = set(), set(), set()
    for row in object_rows(input_data, "comparison", "图表核对"):
        ref, line = row.get("ref"), row.get("bomLine")
        require_text(ref if ref is not None else row.get("item"), "核对位号或无位号料件名称")
        caption = ref or row["item"]
        in_schematic = ref in schematic_refs
        require_text(row.get("note"), f"{caption} 对比说明")
        require_text(row.get("bomEvidence"), f"{caption} BOM 位置或检索范围")
        if not in_schematic:
            require_text(row.get("schematicEvidence"), f"{caption} 原图检索范围或证据缺口")
        status = row.get("status")
        require(status in COMPARISON_STATUSES, f"{caption} 的对比状态不合法。")
        if line is not None:
            require_text(line, "BOM 原行键")
            require_text(row.get("role"), f"{caption} 料件角色")
            require((line, ref) not in observed_pairs, f"重复 BOM 原行与位号 {line} / {caption}。")
            observed_pairs.add((line, ref))
        else:
            require(in_schematic and ref not in bom_refs and ref not in schematic_only,
                    f"{caption} 缺少 BOM 原行或与其他核对行重复。")
            schematic_only.add(ref)
        if in_schematic:
            seen_schematic.add(ref)
        if status == "BOM独有":
            require(sources["schematic"]["coverage"] == "complete" and
                    line is not None and ref is not None and not in_schematic,
                    f"{caption} 无法按现有覆盖判为 BOM 独有。")
        if status == "原理图独有":
            require(sources["bom"]["coverage"] == "complete" and line is None and in_schematic,
                    f"{caption} 无法按现有覆盖判为原理图独有。")
        if status == "可比字段相符":
            require(line is not None and in_schematic, f"{caption} 缺少两侧可比记录。")
    require_same(expected_pairs, observed_pairs, "BOM 原行与位号")
    require_same(schematic_refs, seen_schematic, "对照表中的原理图位号")
    return len(lines), bom_refs


def is_nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def is_distance_scenario(value):
    if value is None or is_nonnegative(value):
        return True
    if not isinstance(value, str):
        return False
    number = r"[0-9]+(?:\.[0-9]+)?"
    if re.fullmatch(r"[≥≤]\s*" + number + r"\s*mm", value):
        return True
    interval = re.fullmatch(f"({number})\\s*[–-]\\s*({number})\\s*mm", value)
    return bool(interval and float(interval[1]) <= float(interval[2]))


def validated_pcb_rows(pcb):
    require(isinstance(pcb, dict), "缺少 PCB 安规审核数据 pcbSafety。")
    require_text(pcb.get("scope"), "PCB 安规检查范围")
    sources = pcb.get("sources")
    require(isinstance(sources, list) and sources, "缺少 PCB 安规资料出处。")
    for source in sources:
        require_text(source, "PCB 安规资料出处")
    rows = object_rows(pcb, "rows", "PCB 安规检查")
    require(rows, "缺少 PCB 安规检查明细。")
    unique_strings([row.get("id") for row in rows], "PCB 安规检查编号")
    validated = []
    for row in rows:
        label, status = row["id"], row.get("status")
        for key in ("boundary", "metric", "location", "note", "rule"):
            require_text(row.get(key), f"{label} {key}")
        require(status in CHECK_CODES, f"{label} 的 PCB 安规结论不合法。")
        for key in ("vrms", "limit", "target", "measured"):
            value = row.get(key)
            require(value is None or is_nonnegative(value), f"{label} {key} 必须是非负数值。")
        for key in ("nativeMeasured", "confirmedSlotMeasured"):
            require(is_distance_scenario(row.get(key)),
                    f"{label} {key} 须为非负毫米数值、毫米区间或带方向的毫米界。")
        for key in ("comparable", "lowerBound", "upperBound", "marginAllowed", "amber"):
            require(row.get(key) is None or type(row[key]) is bool, f"{label} {key} 必须是布尔值。")
        if row.get("confirmedSlotMeasured") is not None:
            require_text(row.get("slotEvidence"), f"{label} 同版制造槽依据")
        limit, target, measured = (row.get(key) for key in ("limit", "target", "measured"))
        require(limit is None or target is None or target >= limit, f"{label} 推荐值低于安规底线。")
        require(not (row.get("lowerBound") and row.get("upperBound")), f"{label} 同时标为上下界。")
        require(not (row.get("lowerBound") or row.get("upperBound")) or measured is not None,
                f"{label} 缺少已标明方向的距离界。")
        comparable = row.get("comparable") is not False and measured is not None and limit is not None
        passes = comparable and not row.get("upperBound") and measured >= limit
        require(status != "OK" or passes, f"{label} 缺少达到安规底线的证据。")
        require(not comparable or status in ("OK", "NC") or not passes,
                f"{label} 的安规结论与距离证据不一致。")
        below_target = passes and target is not None and measured < target
        amber = row.get("amber") is True or (not row.get("lowerBound") and below_target and status == "OK")
        require(not amber or (status == "OK" and below_target), f"{label} 标黄条件与证据不符。")
        margin = status != "NC" and comparable and target is not None and row.get("marginAllowed") is not False
        validated.append(dict(row, amber=amber, margin=margin))
    return validated


def natural_key(value):
    return tuple((0, int(part)) if part.isascii() and part.isdigit() else (1, part.casefold())
                 for part in re.split(r"([0-9]+)", value or ""))


def solid(color):
    return PatternFill("solid", fgColor=color, bgColor=color)


def text_cell(cell, value):
    if value is None or value == "":
        return
    require(isinstance(value, (str, int, float, bool)), f"{cell.coordinate} 不是可写入 Excel 的值。")
    if isinstance(value, str):
        require(len(value.encode("utf-16-le")) // 2 <= MAX_CELL_TEXT_LENGTH,
                f"{cell.coordinate} 超出 Excel 单元格容量，请保留来源并拆分核对范围。")
    cell.value = value
    if isinstance(value, str):
        # Source values that look like formulas or errors are literal evidence.
        cell.data_type = "s"
        cell.number_format = "@"


class Report:
    def __init__(self, source_dir, *, with_dashboard=False):
        self.book = Workbook()
        default_font = Font(name=FONT, size=10, color=INK)
        # Replace font ID 0 and rebuild the lookup used when assigning cell fonts.
        self.book._fonts = IndexedList([default_font, *self.book._fonts[1:]])
        self.book._named_styles["Normal"].font = default_font
        self.book.remove(self.book.active)
        self.source_dir = source_dir
        self.with_dashboard = with_dashboard
        self.formulas = defaultdict(dict)
        self.details = defaultdict(list)
        self.problems = []

    def sheet(self, name, widths):
        sheet = self.book.create_sheet(name)
        sheet.sheet_view.showGridLines = False
        sheet.sheet_view.zoomScale = 90
        sheet.sheet_properties.tabColor = NAVY
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        for column, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(column)].width = width
        return sheet

    def title(self, sheet, value):
        reserved = int(self.with_dashboard and sheet.title != DASHBOARD_SHEET)
        band(sheet, 1, value, title=True, right_cols_reserved=reserved)
        if reserved:
            column = len(sheet.column_dimensions)
            cell = link(self, sheet, f"{get_column_letter(column)}1", DASHBOARD_SHEET, "A1",
                        label="← 返回总览", color=WHITE)
            cell.fill = solid(NAVY)
            cell.border = HEADER_BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def formula(self, sheet, address, formula, cached):
        cell = sheet[address]
        if cell.number_format == "@":
            cell.number_format = "General"
        cell.value = formula
        self.formulas[sheet.title][address] = (formula, cached)
        return cell

    def detail(self, sheet, row, key_column, key, engineer_column=None):
        self.details[sheet.title].append((row, key_column, key, engineer_column))

    def problem(self, sheet, row, key, description, result, record):
        self.problems.append((record.get("priority"), sheet.title, row, key,
                              description, result, record.get("action") or record.get("note")))

    def figures(self, sheet, start, figures, label):
        if not figures:
            return
        from openpyxl.drawing.image import Image

        for figure in figures:
            require(isinstance(figure, dict), f"{label}信息不是对象。")
            figure = {
                "file": figure.get("file") or figure.get("path"),
                "caption": figure.get("caption") or figure.get("title"),
                "evidence": figure.get("evidence") or figure.get("source"),
                "widthPx": figure.get("widthPx"), "heightPx": figure.get("heightPx"),
                "rowId": figure.get("rowId"),
            }
            for key in ("file", "caption", "evidence"):
                require_text(figure.get(key), f"{label} {key}")
            file = self.source_dir / figure["file"]
            require(file.suffix.lower() in (".png", ".jpg", ".jpeg"), f"{label}须为 PNG 或 JPEG。")
            image = Image(file)
            if any(figure[key] is not None for key in ("widthPx", "heightPx")):
                require((image.width, image.height) == (figure["widthPx"], figure["heightPx"]),
                        f"{label}声明尺寸与图档不符。")
            scale = min(1, 1200 / image.width, 850 / image.height)
            image.width, image.height = round(image.width * scale), round(image.height * scale)
            caption = "　".join(filter(None, (figure["rowId"], figure["caption"], figure["evidence"])))
            band(sheet, start, f"{label}  {caption}", bold=True)
            sheet.add_image(image, f"A{start + 1}")
            start += math.ceil(image.height / 20) + 3


def band(sheet, row, value, *, title=False, bold=False, fill=PALE, right_cols_reserved=0):
    width = len(sheet.column_dimensions) - right_cols_reserved
    if not title and fill == SCOPE_BG:
        # Keep source/scope text in the left-hand viewport on wide reports.
        target_width = min(150, 0.6 * sum(dim.width for dim in sheet.column_dimensions.values()))
        visible_width = 0
        for column in range(1, width + 1):
            visible_width += sheet.column_dimensions[get_column_letter(column)].width
            if visible_width >= target_width:
                width = column
                break
    cell = sheet.cell(row, 1)
    text_cell(cell, value)
    cell.fill = solid(NAVY if title else fill)
    cell.font = Font(name=FONT, size=10, bold=title or bold,
                     color=WHITE if title else NAVY if bold else INK)
    cell.border = BAND_BORDER
    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
    if width > 1:
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=width)
    if not title and width < len(sheet.column_dimensions):
        tail = sheet.cell(row, width + 1)
        tail.fill = solid(fill)
        tail.border = BAND_BORDER
        if width + 1 < len(sheet.column_dimensions):
            sheet.merge_cells(start_row=row, start_column=width + 1, end_row=row,
                              end_column=len(sheet.column_dimensions))
    capacity = sum(sheet.column_dimensions[get_column_letter(col)].width for col in range(1, width + 1))
    lines = wrapped_lines(value, capacity, padding=3)
    sheet.row_dimensions[row].height = row_height(lines, 36 if title else 26)


def display_width(text):
    """Estimate YaHei 10 glyph advances in units of the Normal style digit width."""
    width = 0
    for char in text:
        if east_asian_width(char) in ("W", "F"):
            width += 1.9
        elif char in " ilI.,:;!|'\x60":
            width += 0.55
        elif char in "MW@%—":
            width += 1.75
        elif char in "mw≥≤":
            width += 1.4
        elif char in "DHNOQU":
            width += 1.3
        elif "A" <= char <= "Z":
            width += 1.15
        else:
            width += 1
    return width


def wrapped_lines(value, width, *, padding=2.3):
    capacity = max(5, width - padding)
    lines = 0
    for paragraph in str(value if value is not None else "").replace("\r\n", "\n").split("\n"):
        lines += 1
        used = 0
        # Words wrap as a unit. CJK characters and separators in paths can break individually.
        for token in re.findall(r"[A-Za-z0-9_]+|.", paragraph):
            size = display_width(token)
            if used and used + size > capacity:
                lines += 1
                used = 0
                if token.isspace():
                    continue
            extra = max(0, math.ceil(size / capacity) - 1)
            lines += extra
            used += size - extra * capacity
    return lines


def row_height(lines, minimum):
    return min(MAX_ROW_HEIGHT, max(minimum, lines * BODY_LINE_HEIGHT + 6))


def heading(sheet, row, labels, *, filter_buttons=False):
    lines = 1
    padding = 5 if filter_buttons else 1.5
    for column, label in enumerate(labels, 1):
        dimension = sheet.column_dimensions[get_column_letter(column)]
        if filter_buttons:
            dimension.width = max(dimension.width,
                                  math.ceil(max(map(display_width, label.split("\n"))) + padding))
        lines = max(lines, wrapped_lines(label, dimension.width, padding=padding))
        cell = sheet.cell(row, column, label)
        cell.fill = solid(NAVY)
        cell.font = Font(name=FONT, size=10, bold=True, color=WHITE)
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
    sheet.row_dimensions[row].height = max(34, lines * 17 + 12)


def entry(sheet, row, values, *, first, engineer_column=None, minimum=29,
          centered=(), right=(), vertical="top"):
    lines = 1
    background = STRIPE if (row - first) % 2 else WHITE
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column)
        text_cell(cell, value)
        cell.font = Font(name=FONT, size=10, color=INK)
        horizontal = "center" if column in centered else "right" if column in right else "left"
        cell.alignment = Alignment(horizontal=horizontal, vertical=vertical, wrap_text=True)
        cell.fill = solid(EDIT if column == engineer_column else background)
        cell.border = GRID
        width = sheet.column_dimensions[get_column_letter(column)].width
        lines = max(lines, wrapped_lines(value, width))
    sheet.row_dimensions[row].height = row_height(lines, minimum)


def table(sheet, header, count, name, labels):
    heading(sheet, header, labels, filter_buttons=bool(count))
    if count:
        last = get_column_letter(len(labels))
        sheet_table = Table(displayName=name, ref=f"A{header}:{last}{header + count}")
        sheet_table.tableStyleInfo = TableStyleInfo(showRowStripes=False, showColumnStripes=False,
                                                    showFirstColumn=False, showLastColumn=False)
        sheet.add_table(sheet_table)


def status_rule(sheet, area, expression, color):
    sheet.conditional_formatting.add(area, FormulaRule(formula=[expression], fill=solid(color),
                                     font=Font(color=STATUS_INK[color], bold=True if color in (RED, AMBER) else None)))


def color_codes(sheet, column, first, last, codes, *, prefix=False):
    reference = "$" + column + str(first)
    for code, color in codes.items():
        operand = f"LEFT({reference},{len(code) + 1})" if prefix else reference
        label = code + "。" if prefix else code
        status_rule(sheet, f"{column}{first}:{column}{last}", f'{operand}="{label}"', color)


def metric(cell, color):
    cell.fill = solid(color)
    cell.font = Font(name=FONT, size=10, bold=True, color=STATUS_INK[color])


def validate_codes(sheet, column, first, last, label):
    rule = DataValidation(type="list", formula1='"NC,NG,OK"', allow_blank=True, showErrorMessage=True,
                          errorStyle="stop", errorTitle=label, error="请选择 NC、NG 或 OK。")
    sheet.add_data_validation(rule)
    rule.add(f"{column}{first}:{column}{last}")


def source_text(data, key):
    source = data["sources"][key]
    location = "　".join(str(part) for part in
                         (f"{SOURCE_LABELS[key]}  {source['name']}", source.get("revision"), source["location"]) if part)
    return f"{location}\n{COVERAGE[source['coverage']]}　{source['evidence']}"


def is_test_point(row):
    return bool(re.match(r"TP[0-9]+", row["ref"], re.IGNORECASE) or
                re.search(r"测试点|测试焊盘|\btest\s+(?:point|pad)\b", row["role"], re.IGNORECASE))


def test_point_note(row, *, infer=True):
    if not is_test_point(row):
        return None
    reported = row.get("testPointHazard")
    if isinstance(reported, str) and reported.strip():
        return reported
    if not infer:
        return None
    note = row.get("note") or ""
    if re.search(r"高压|市电|初级带电|一次侧带电|危险带电|触电", note + row["role"]):
        return note or row["role"]
    return None


def fold_optional(row, system_ids=()):
    if system_ids or row["decision"] != "不适用" or row.get("priority") in ("P0", "P1"):
        return False
    if is_test_point(row):
        return not test_point_note(row)
    description = " ".join((row["role"], row.get("state") or "", row.get("note") or ""))
    return bool(re.search(r"\b(?:NC|DNP|DNI)\b|预留|不装|空贴", description, re.IGNORECASE))


def schematic_location(row):
    location = row.get("schematicLocation")
    anchor = row.get("schematicAnchor")
    raw_evidence = row["evidence"]
    if not location:
        match = re.search(r"(?:图面位置[（(]|@\()\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)",
                          str(row.get("schEvidence") or "") + "\n" + raw_evidence)
        if match:
            location = f"图面坐标 ({match[1]}, {match[2]})"
    if not location and not anchor:
        return raw_evidence
    return "\n".join(part for part in (location, f"图面锚点 {anchor}" if anchor else None,
                                      raw_evidence) if part)


def schematic_sheet(report, data, system_rows=()):
    sheet = report.sheet("原理图评审", (24, 11, 16, 35, 21, 24, 59, 16, 52, 46, 22, 26))
    report.title(sheet, f"{data['project']} · 原理图评审")
    band(sheet, 2, source_text(data, "schematic"), fill=SCOPE_BG)
    band(sheet, 3, source_text(data, "pcb"), fill=SCOPE_BG)
    band(sheet, 4, data["scope"], fill=SCOPE_BG)
    modules = defaultdict(list)
    for row in data["schematic"]:
        modules[row["module"]].append(row)
    system_refs = defaultdict(list)
    for check in system_rows:
        for ref in check["relatedRefs"]:
            system_refs[ref].append(check["id"])
    details = [row for group in modules.values() for row in sorted(group,
               key=lambda row: (natural_key(row.get("circuit")), fold_optional(row, system_refs.get(row["ref"])),
                                natural_key(row["ref"])))]
    counts = Counter(row["decision"] for row in details)
    hint = "。按行号旁的 + 展开折叠组。浅黄色列供工程师填写。"
    summary = (f"{len(modules)} 个功能模块 · {len(details)} 个位号 · "
               f"不合适 {counts['不合适']} · 待确认 {counts['待确认']}{hint}")
    band(sheet, 5, summary, bold=True)
    if modules:
        last_module = 6 + len(modules)
        report.formula(sheet, "A5", (f'=COUNTA(A7:A{last_module})&" 个功能模块 · "&SUM(B7:B{last_module})'
                                    f'&" 个位号 · 不合适 "&SUM(C7:C{last_module})'
                                    f'&" · 待确认 "&SUM(D7:D{last_module})&"{hint}"'), summary)
    heading(sheet, 6, ("功能模块", "位号总数", "不合适", "待确认", "模块位置与选型关注点"))
    sheet.merge_cells("E6:L6")
    sheet.row_dimensions[6].height = 34
    detail_header = 10 + len(modules)
    first, last = detail_header + 1, detail_header + len(details)
    module_range = "$A$" + str(first) + ":$A$" + str(last)
    code_range = "$H$" + str(first) + ":$H$" + str(last)
    for index, (name, rows) in enumerate(modules.items(), 7):
        notes = (data.get("moduleNotes") or {}).get(name)
        entry(sheet, index, (name, None, None, None, None), first=7, centered=(2, 3, 4), vertical="center")
        note_cell = sheet[f"E{index}"]
        text_cell(note_cell, notes)
        sheet.merge_cells(f"E{index}:L{index}")
        note_width = sum(sheet.column_dimensions[col].width for col in "EFGHIJKL")
        dimension = sheet.row_dimensions[index]
        dimension.height = row_height(wrapped_lines(notes, note_width), dimension.height)
        counts = Counter(row["decision"] for row in rows)
        exact = f"EXACT({module_range},$A{index})"
        report.formula(sheet, f"B{index}", f"=SUMPRODUCT(--{exact})", len(rows))
        metric(report.formula(sheet, f"C{index}", f'=SUMPRODUCT(--{exact},--({code_range}="不合适"))',
                              counts["不合适"]), RED)
        metric(report.formula(sheet, f"D{index}", f'=SUMPRODUCT(--{exact},--({code_range}="待确认"))',
                              counts["待确认"]), WARN)

    group_modules = len(modules) > 3
    if group_modules:
        # Keep individual dimensions so expanded rows retain their calculated heights.
        for index in range(7, 7 + len(modules)):
            sheet.row_dimensions[index].hidden = True
            sheet.row_dimensions[index].outlineLevel = 1
        sheet.row_dimensions[6].collapsed = True

    for index in range(7 + len(modules), detail_header - 1):
        sheet.row_dimensions[index].height = 8

    labels = ("功能模块", "位号", "计算／复核状态", "原理图器件参数", "原理图封装", "器件用途",
              "计算条件与算式", "AI选型结论", "原因／备注", "原图定位／依据", "工程师审核结论", "功能子电路")
    band(sheet, detail_header - 1, "逐器件选型评审", bold=True)
    table(sheet, detail_header, len(details), "SchematicSelection", labels)
    folded = set()
    test_points = []
    for index, row in enumerate(details, first):
        system_ids = system_refs.get(row["ref"])
        default_state = "优先复核" if row["decision"] == "待确认" else "图示工况"
        state, note = row.get("state") or default_state, row.get("note")
        if system_ids:
            existing = set(re.findall(SYSTEM_ID_PATTERN, f"{state}\n{note or ''}"))
            missing = [check_id for check_id in system_ids if check_id not in existing]
            if missing:
                cross_reference = f"整机前提见 {'、'.join(missing)}。"
                note = f"{note}\n{cross_reference}" if note else cross_reference
        values = (row["module"], row["ref"], state, row.get("value"),
                  row.get("package"), row["role"], row["calculation"], row["decision"], note,
                  schematic_location(row), None, row.get("circuit"))
        entry(sheet, index, values, first=first, engineer_column=11, minimum=35, centered=(2, 5, 8, 11))
        report.detail(sheet, index, 2, row["ref"], 11)
        if row["decision"] in ("待确认", "不合适"):
            report.problem(sheet, index, row["ref"], row["module"], row["decision"], row)
        if fold_optional(row, system_ids):
            folded.add(index)
        exposure = test_point_note(row, infer=not system_ids)
        if exposure:
            test_points.append((index, row, exposure))
    if details:
        color_codes(sheet, "H", first, last, SELECTION)
    else:
        band(sheet, first, "本次没有可列的原理图位号。读取状态和补件见上方来源记录。")
    sheet.sheet_properties.outlinePr.summaryBelow = False
    if folded or group_modules:
        sheet.sheet_format.outlineLevelRow = 1
    # Consecutive qualifying rows share an outline group while their detail and table keys stay intact.
    for start in folded:
        if start - 1 not in folded:
            sheet.row_dimensions[start - 1].collapsed = True
        sheet.row_dimensions[start].hidden = True
        sheet.row_dimensions[start].outlineLevel = 1

    end = max(first, last) + 2
    if test_points:
        band(sheet, end, "高压／带电测试点回查（按审核明细已有依据列示）", bold=True)
        heading(sheet, end + 1, ("位号", "明细链接", "功能模块／支路", "待核实事项", "图面依据"))
        for display_row, (detail_row, part, note) in enumerate(test_points, end + 2):
            entry(sheet, display_row, (part["ref"], None, part.get("circuit") or part["module"],
                                       note, schematic_location(part)), first=end + 2, centered=(1, 2))
            link(report, sheet, f"B{display_row}", sheet.title, f"B{detail_row}")
            if part["decision"] not in ("待确认", "不合适"):
                report.problem(sheet, detail_row, part["ref"], "高压／带电测试点回查", "复核", part)
        end += len(test_points) + 3

    if data.get("circuitFindings") is not None:
        findings = object_rows(data, "circuitFindings", "子电路审查")
        unique_strings([row.get("id") for row in findings], "子电路检查编号")
        if findings:
            band(sheet, end, "子电路拓扑与单故障审查", bold=True)
            heading(sheet, end + 1, ("编号", "风险级别", "功能模块", "检查项", "结论", "原因／整改", "证据"))
        for index, row in enumerate(findings, end + 2):
            for key in ("module", "title", "evidence", "note"):
                require_text(row.get(key), f"{row['id']} {key}")
            require(row.get("status") in CHECK_CODES, f"{row['id']} 的子电路结论不合法。")
            entry(sheet, index, (row["id"], row.get("priority"), row["module"], row["title"],
                                  row["status"], row["note"], row["evidence"]), first=end + 2, centered=(1, 2, 5))
            if row["status"] == "NG":
                report.problem(sheet, index, row["id"], row["title"], "子电路 NG", row)
        if findings:
            color_codes(sheet, "B", end + 2, end + 1 + len(findings), RISK_CODES)
            color_codes(sheet, "E", end + 2, end + 1 + len(findings), CHECK_CODES)
    sheet.freeze_panes = f"C{detail_header + 1}"


def checklist_sheet(report, data):
    sheet = report.sheet("原理图Checklist", (14, 10, 80, 10, 10, 35, 12, 80))
    report.title(sheet, f"{data['project']} · 原理图 Checklist")
    band(sheet, 2, source_text(data, "checklist"), fill=SCOPE_BG)
    band(sheet, 3, "NC 仅用于明确不适用，适用项判 OK 或 NG。NG 的差异或证据缺口见 AI备注。"
         "HW、评审和 Remarks 为源表历史字段。")
    labels = ("No.", "标准", "Description", "HW", "评审", "Remarks", "AI结论", "AI备注")
    entry(sheet, 4, ("条款统计\n总条款", None, "OK", None, "NG", None, "NC", None),
          first=4, centered=range(1, 9), vertical="center")
    for column, color in zip(range(1, 9, 2), (PALE, GREEN, RED, GRAY)):
        metric(sheet.cell(4, column), color)
        metric(sheet.cell(4, column + 1), color)
    index = 5
    current = None
    groups = []
    for row in data["checklist"]:
        section = row.get("section") or "通用"
        if section != current:
            current = section
            groups.append((section, []))
        groups[-1][1].append(row)
    for group, (section, rows) in enumerate(groups):
        if group:
            band(sheet, index, None, fill=STRIPE)
            sheet.row_dimensions[index].height = 9
            index += 1
        band(sheet, index, section, bold=True)
        heading(sheet, index + 1, labels)
        first = index + 2
        for index, row in enumerate(rows, first):
            prefix = REASONS[row["reason"]][1]
            context = f"{prefix}{row['note']}\n{row['location']}\n{row['evidence']}"
            values = (row["id"], row.get("level"), row["requirement"], row.get("originalHw"),
                      row.get("originalReview"), row.get("originalRemarks"), row["decision"], context)
            entry(sheet, index, values, first=first, centered=(1, 2, 4, 5, 7))
            for column in range(4, 7):
                cell = sheet.cell(index, column)
                cell.fill = solid(GRAY)
                cell.font = Font(name=FONT, size=10, color=STATUS_INK[GRAY])
            report.detail(sheet, index, 1, row["id"])
            if row["decision"] == "NG":
                report.problem(sheet, index, row["location"], row["requirement"], row["decision"], row)
        color_codes(sheet, "G", first, index, CHECK_CODES)
        validate_codes(sheet, "G", first, index, "AI结论")
        index += 1
    codes = f"G7:G{max(7, index - 1)}"
    report.formula(sheet, "B4", f'=COUNTA({codes})-COUNTIF({codes},"AI结论")', len(data["checklist"]))
    counts = Counter(row["decision"] for row in data["checklist"])
    for column, code in zip("DFH", ("OK", "NG", "NC")):
        report.formula(sheet, f"{column}4", f'=COUNTIF({codes},"{code}")', counts[code])
    if not groups:
        band(sheet, index, "Checklist 覆盖缺口", bold=True)
        heading(sheet, index + 1, labels)
        band(sheet, index + 2, "本次没有可列的 Checklist 条款。资料预检未形成条款结论，覆盖率不可计算。")
        index += 3
    report.figures(sheet, index + 1, data.get("checklistFigures"), "原表例图")
    sheet.freeze_panes = "A7"


def comparison_sheet(report, data, inventory):
    sheet = report.sheet("原理图与BOM", (13, 30, 20, 30, 47, 31, 26, 22, 59, 22, 18, 19, 19, 22, 34))
    schematic = {row["ref"]: row for row in data["schematic"]}
    rows = sorted(data["comparison"], key=lambda row: (COMPARISON_STATUSES.index(row["status"]),
                  natural_key(row.get("ref") or row.get("item")), natural_key(row.get("bomLine"))))
    bom_lines, bom_refs = inventory
    matched = len(schematic.keys() & bom_refs)
    report.title(sheet, f"{data['project']} · 原理图与 BOM 逐位号核对")
    for index, kind in enumerate(("bom", "schematic", "pcb"), 2):
        band(sheet, index, source_text(data, kind), fill=SCOPE_BG)
    band(sheet, 5, data["scope"], fill=SCOPE_BG)
    band(sheet, 6, f"已列 {bom_lines} 个 BOM 原行、{len(bom_refs)} 个 BOM 位号、{len(schematic)} 个原理图位号。"
         f"两侧共有 {matched} 个位号，共 {len(rows)} 条明细。")
    band(sheet, 7, "主替料、预留、无位号与单侧位号分别列示。PCB 字段保留实物／逻辑位号、封装及三方结论。浅黄色列供工程师填写。")
    labels = ("位号", "原理图器件参数", "图示封装／外形", "原理图定位", "BOM器件描述",
              "BOM封装／原厂型号", "BOM原表位置", "料件角色／用量", "AI审核结论", "工程师审核结论",
              "PCB封装", "PCB物理／丝印位号", "PCB逻辑位号", "三方一致级别", "PCB定位／依据")
    table(sheet, 8, len(rows), "SchematicBomComparison", labels)
    for index, row in enumerate(rows, 9):
        part = schematic.get(row.get("ref"), {})
        key = row.get("ref") or row["item"]
        bom_package = "\n".join(part for part in (row.get("bomPackage"), row.get("mpn")) if part)
        values = (key, part.get("value"), part.get("package"), row.get("schematicEvidence") or part.get("evidence"),
                  row.get("bomDescription"), bom_package, row["bomEvidence"], row.get("role"),
                  f"{row['status']}。{row['note']}", None, row.get("pcbPackage"), row.get("pcbPhysicalRef"),
                  row.get("pcbLogicalRef"), row.get("threeWayStatus"), row.get("pcbEvidence"))
        entry(sheet, index, values, first=9, engineer_column=10, minimum=35,
              centered=(1, 3, 10, 11, 12, 13, 14))
        report.detail(sheet, index, 1, key, 10)
        if row["status"] in COMPARISON_STATUSES[:4]:
            report.problem(sheet, index, key, row.get("bomLine") or "原理图／BOM 核对", row["status"], row)
    if rows:
        color_codes(sheet, "I", 9, 8 + len(rows), COMPARISON_COLORS, prefix=True)
    else:
        band(sheet, 9, "本次没有可列的 BOM 或原理图明细。读取状态和补件见上方来源记录。")
    source_row = max(9, 8 + len(rows)) + 2
    for kind, label in SOURCE_LABELS.items():
        digest = data["sources"][kind].get("sha256")
        if digest:
            band(sheet, source_row, f"{label} 文件视图 SHA-256  {digest}")
            source_row += 1
    sheet.freeze_panes = "B9"


def pcb_sheet(report, data, rows):
    pcb = data["pcbSafety"]
    sheet = report.sheet("PCB爬电距离检查", (12, 24, 18, 46, 14, 13, 13, 14, 15, 12, 57, 24, 19,
                                        18, 19, 37))
    report.title(sheet, f"{data['project']} · PCB 爬电距离检查")
    labels = ("编号", "检查边界", "量测项目", "网络、端点与位置", "工作电压\nVrms (V)", "底线 J\n(mm)",
              "推荐值 K\n(mm)", "量测值\n(mm)", "距推荐余量\n(mm)", "AI结论", "AI备注与证据",
              "公司检查表定位", "工程师\n复核结论", "原生图档量测\n(mm)", "确认制造槽复算\n(mm)", "同版制造槽依据")
    descriptions = [pcb.get(key) for key in ("scope", "condition", "measurementNote", "summary")]
    descriptions.append("达到安规底线 J 判 OK。已证实低于公司推荐值 K 的 OK 标黄。"
                        "底线未达到或证据不足记 NG。明确不适用记 NC。浅黄色列供工程师填写。")
    header = 2
    for line in filter(None, descriptions):
        band(sheet, header, line, fill=SCOPE_BG)
        header += 1
    header += 1
    first, last = header + 1, header + len(rows)
    table(sheet, header, len(rows), "PcbSafetyReview", labels)
    number_columns = (5, 6, 7, 8, 9, 14, 15)
    for index, row in enumerate(rows, first):
        values = (row["id"], row["boundary"], row["metric"], row["location"], row.get("vrms"), row.get("limit"),
                  row.get("target"), row.get("measured"), None, row["status"], row["note"], row["rule"], None,
                  row.get("nativeMeasured"), row.get("confirmedSlotMeasured"), row.get("slotEvidence"))
        entry(sheet, index, values, first=first, engineer_column=13, minimum=34,
              centered=(1, 3, 10, 13), right=number_columns)
        report.detail(sheet, index, 1, row["id"], 13)
        if row["status"] == "NG" or row["amber"]:
            status = "低于公司推荐" if row["amber"] else row["status"]
            report.problem(sheet, index, row["id"], row["boundary"], status, row)
        for column in (6, 7, 8, 9, 14, 15):
            cell = sheet.cell(index, column)
            if cell.data_type in ("n", "f"):
                cell.number_format = "0.000###"
        if row["margin"]:
            report.formula(sheet, f"I{index}", f'=IF(COUNT(G{index}:H{index})=2,H{index}-G{index},"")',
                           row["measured"] - row["target"])
        if row.get("lowerBound") or row.get("upperBound"):
            sign = "≥" if row.get("lowerBound") else "≤"
            number_format = f'"{sign}"0.000###;"{sign}-"0.000###'
            sheet[f"H{index}"].number_format = number_format
            if row["margin"]:
                sheet[f"I{index}"].number_format = number_format
    # A lower bound below K alone cannot establish that the actual distance is below K.
    groups = groupby(enumerate(rows, first), key=lambda item: not item[1].get("lowerBound") or item[1]["amber"])
    for can_be_amber, group in groups:
        indices = [index for index, _ in group]
        start = indices[0]
        area = f"J{start}:J{indices[-1]}"
        ok = f'$J{start}="OK"'
        if can_be_amber:
            below_k = f"AND(COUNT($F{start}:$H{start})=3,$H{start}>=$F{start},$H{start}<$G{start})"
            status_rule(sheet, area, f"AND({ok},{below_k})", AMBER)
            status_rule(sheet, area, f"AND({ok},NOT({below_k}))", GREEN)
        else:
            status_rule(sheet, area, ok, GREEN)
    color_codes(sheet, "J", first, last, {"NG": RED, "NC": GRAY})
    validate_codes(sheet, "M", first, last, "工程师复核结论")
    band(sheet, last + 2, "取证文件与量测口径", bold=True)
    for index, source in enumerate(pcb["sources"], last + 3):
        band(sheet, index, source, fill=SCOPE_BG)
    report.figures(sheet, last + len(pcb["sources"]) + 4, pcb.get("figures"), "量测局部图")
    sheet.freeze_panes = f"A{first}"


def system_checks_sheet(report, data, rows):
    sheet = report.sheet(SYSTEM_SHEET, (13, 20, 13, 22, 34, 28, 58, 58, 13, 30))
    report.title(sheet, f"{data['project']} · {SYSTEM_SHEET}")
    entry(sheet, 2, ("总数", None, "待排查", None, "已确认", None, "不适用", None, None, None),
          first=2, centered=range(1, 9), vertical="center")
    for column, color in zip(range(1, 9, 2), (PALE, *SYSTEM_STATUSES.values())):
        metric(sheet.cell(2, column), color)
        metric(sheet.cell(2, column + 1), color)
    band(sheet, 3, "按类别或协同角色筛选。浅黄色列供工程师或整机协同人员填写。")
    labels = ("编号", "类别", "风险级别", "协同角色", "排查事项", "关联位号",
              "PCBA侧已核依据与边界缺口", "整机侧确认动作", "状态", "工程师／整机确认结论")
    table(sheet, 4, len(rows), "SystemChecks", labels)
    first, last = 5, 4 + len(rows)
    counts = Counter(row["status"] for row in rows)
    report.formula(sheet, "B2", f"=COUNTA(A{first}:A{last})", len(rows))
    for column, status in zip("DFH", SYSTEM_STATUSES):
        report.formula(sheet, f"{column}2", f'=COUNTIF(I{first}:I{last},"{status}")', counts[status])
    for index, row in enumerate(rows, first):
        values = (row["id"], row["category"], row["priority"], row["owner"], row["topic"],
                  "、".join(row["relatedRefs"]), row["basis"], row["action"], row["status"], None)
        entry(sheet, index, values, first=first, engineer_column=10, minimum=35, centered=(1, 3, 6, 9, 10))
        report.detail(sheet, index, 1, row["id"], 10)
        if row["status"] == "待排查":
            report.problem(sheet, index, row["id"], row["topic"], row["status"], row)
    color_codes(sheet, "I", first, last, SYSTEM_STATUSES)
    color_codes(sheet, "C", first, last, RISK_CODES)
    sheet.freeze_panes = "A5"


def missing_materials_sheet(report, data, rows):
    sheet = report.sheet(MATERIALS_SHEET, (13, 18, 13, 18, 38, 28, 62, 13, 28))
    report.title(sheet, f"{data['project']} · {MATERIALS_SHEET}")
    entry(sheet, 2, ("总数", None, "待提供", None, "已提供", None, "不适用", None, None),
          first=2, centered=range(1, 9), vertical="center")
    for column, color in zip(range(1, 9, 2), (PALE, *MATERIAL_STATUSES.values())):
        metric(sheet.cell(2, column), color)
        metric(sheet.cell(2, column + 1), color)
    band(sheet, 3, "按提供方或类别筛选，可直接发给供应商或协同方补件。浅黄色列供工程师登记收件与核对结果。")
    labels = ("编号", "类别", "优先级", "提供方", "需补充资料名称", "关联位号／范围",
              "补充目的与验收要点", "状态", "工程师收件核对")
    table(sheet, 4, len(rows), "MissingMaterials", labels)
    first, last = 5, 4 + len(rows)
    counts = Counter(row["status"] for row in rows)
    report.formula(sheet, "B2", f"=COUNTA(A{first}:A{last})", len(rows))
    for column, status in zip("DFH", MATERIAL_STATUSES):
        report.formula(sheet, f"{column}2", f'=COUNTIF(H{first}:H{last},"{status}")', counts[status])
    for index, row in enumerate(rows, first):
        values = (row["id"], row["category"], row["priority"], row["provider"], row["document"],
                  "、".join(row["relatedRefs"]), row["purpose"], row["status"], None)
        entry(sheet, index, values, first=first, engineer_column=9, minimum=35, centered=(1, 3, 4, 8, 9))
        report.detail(sheet, index, 1, row["id"], 9)
        if row["status"] == "待提供":
            report.problem(sheet, index, row["id"], row["document"], row["status"],
                           {"priority": row["priority"], "action": row["purpose"]})
    color_codes(sheet, "H", first, last, MATERIAL_STATUSES)
    color_codes(sheet, "C", first, last, RISK_CODES)
    sheet.freeze_panes = "A5"


def link(report, sheet, address, target_sheet, target_cell, *, label="查看", color="1763A6"):
    target = f"#{quote_sheetname(target_sheet)}!{target_cell}"
    cell = report.formula(sheet, address, f'=HYPERLINK("{target}","{label}")', label)
    cell.font = Font(name=FONT, size=10, color=color, underline="single")
    return cell


def dashboard(report, data):
    sheet = report.sheet(DASHBOARD_SHEET, (22, 24, 22, 78, 18, 83, 13))
    report.book.move_sheet(sheet, offset=-report.book.index(sheet))
    report.book.active = 0
    report.title(sheet, f"{data['project']} · 工程师整改总览")
    band(sheet, 2, data.get("scope") or data["pcbSafety"]["scope"], fill=SCOPE_BG)
    band(sheet, 3, "下列汇总计工作表明细行。整改列表按已给的风险级别排列，"
         "点「查看」跳到原明细。未提供风险级别的行列在已分级行之后。")
    heading(sheet, 4, ("来源工作表", "需关注行数", "统计条件", "跳转"))
    summaries = {
        "原理图评审": ("H", ("不合适", "待确认"), "不合适／待确认"),
        "原理图Checklist": ("G", ("NG",), "NG"),
        "原理图与BOM": ("I", tuple(status + "。" + "*" for status in COMPARISON_STATUSES[:4]),
                     "图表差异／单侧存在／规格待核"),
        "PCB爬电距离检查": ("J", ("NG",), "NG"),
        SYSTEM_SHEET: ("I", ("待排查",), "待排查"),
        MATERIALS_SHEET: ("H", ("待提供",), "待提供"),
    }
    index = 5
    total = 0
    for name, (column, codes, description) in summaries.items():
        if name not in report.book.sheetnames:
            continue
        entry(sheet, index, (name, None, description, None), first=5, centered=(2, 4), vertical="center")
        detail = report.details.get(name, [])
        if detail:
            first, last = detail[0][0], detail[-1][0]
            region = f"{quote_sheetname(name)}!{column}{first}:{column}{last}"
            expected = [report.book[name][f"{column}{row[0]}"].value for row in detail]
            count = sum(isinstance(value, str) and
                        any(value.startswith(code[:-1]) if code.endswith("*") else value == code
                            for code in codes) for value in expected)
            formulas = [f'COUNTIF({region},"{code}")' for code in codes]
            report.formula(sheet, f"B{index}", "=" + "+".join(formulas), count)
            total += count
        else:
            sheet[f"B{index}"] = 0
        link(report, sheet, f"D{index}", name, "A1")
        index += 1
    entry(sheet, index, ("合计", None, None, None), first=5, centered=(2,), vertical="center")
    report.formula(sheet, f"B{index}", f"=SUM(B5:B{index - 1})", total)
    for column in range(1, 5):
        metric(sheet.cell(index, column), PALE)
    header = index + 2
    labels = ("风险级别", "来源工作表", "位号／检查编号", "问题或边界", "结论", "整改动作／复核依据", "跳转")
    priority_order = {priority: index for index, priority in enumerate(PRIORITIES)}
    problems = sorted(report.problems, key=lambda item: priority_order.get(item[0], 4))
    table(sheet, header, len(problems), "ReviewDashboard", labels)
    for index, (priority, source, row, key, description, result, action) in enumerate(problems, header + 1):
        entry(sheet, index, (priority or "未分级", source, key, description, result, action, None),
              first=header + 1, centered=(1, 3, 5, 7))
        link(report, sheet, f"G{index}", source, f"A{row}")
    if problems:
        color_codes(sheet, "A", header + 1, header + len(problems), RISK_CODES)
    else:
        band(sheet, header + 1, "当前明细未列出需要关注的行。读取范围和判断依据见明细工作表。")
    sheet.freeze_panes = f"C{header + 1}"


def workbook_report(data, source_dir, *, pcb_only=False, with_dashboard=False):
    require(isinstance(data, dict), "审核 JSON 根节点须为对象。")
    require_text(data.get("project"), "项目名")
    system_rows = validated_system_checks(data)
    material_rows = [] if pcb_only else validated_missing_materials(data)
    inventory = None if pcb_only else validate_complete(data)
    rows = validated_pcb_rows(data.get("pcbSafety")) if pcb_only or data.get("pcbSafety") is not None else None
    report = Report(source_dir, with_dashboard=with_dashboard)
    if not pcb_only:
        schematic_sheet(report, data, system_rows)
        checklist_sheet(report, data)
        comparison_sheet(report, data, inventory)
    if rows is not None:
        pcb_sheet(report, data, rows)
    if system_rows and not pcb_only:
        system_checks_sheet(report, data, system_rows)
    if material_rows:
        missing_materials_sheet(report, data, material_rows)
    if with_dashboard:
        dashboard(report, data)
    return report


def cache_workbook(raw, output, report):
    """Retain recalculating Excel formulas and embed their initial audited values."""
    caches = {f"xl/worksheets/sheet{index}.xml": report.formulas[sheet]
              for index, sheet in enumerate(report.book.sheetnames, 1) if report.formulas.get(sheet)}
    ElementTree.register_namespace("", SHEET_XML)
    ElementTree.register_namespace("r", REL_XML)
    namespace = {"x": SHEET_XML}
    with ZipFile(raw) as source, ZipFile(output, "w") as target:
        for member in source.infolist():
            data = source.read(member)
            formulas = caches.get(member.filename)
            if formulas:
                root = ElementTree.fromstring(data)
                seen = set()
                for cell in root.findall(".//x:sheetData/x:row/x:c", namespace):
                    address = cell.get("r")
                    if address not in formulas:
                        continue
                    expression, cached = formulas[address]
                    formula = cell.find("x:f", namespace)
                    require(formula is not None and formula.text == expression[1:], f"{address} 公式写入异常。")
                    value = cell.find("x:v", namespace)
                    if value is None:
                        value = ElementTree.SubElement(cell, "{" + SHEET_XML + "}v")
                    if isinstance(cached, str):
                        cell.set("t", "str")
                    value.text = str(cached)
                    seen.add(address)
                require_same(formulas.keys(), seen, f"{member.filename} 缓存公式")
                data = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
            target.writestr(member, data)


def verify_system_sheet(sheet, reference):
    expected_range = reference.tables["SystemChecks"].ref
    detail_table = sheet.tables.get("SystemChecks")
    require(detail_table is not None and detail_table.ref == expected_range and
            detail_table.autoFilter is not None and detail_table.autoFilter.ref == expected_range,
            f"{SYSTEM_SHEET} 明细筛选范围回读不符。")
    require(sheet.max_row == reference.max_row and sheet.max_column == reference.max_column,
            f"{SYSTEM_SHEET} 行列范围回读不符。")
    for cells in sheet.iter_rows():
        for cell in cells:
            expected = reference[cell.coordinate]
            require(cell.value == expected.value, f"{SYSTEM_SHEET}!{cell.coordinate} 内容回读不符。")
            if cell.row >= 4:
                require(cell.alignment.wrap_text, f"{SYSTEM_SHEET}!{cell.coordinate} 未保留换行。")
        row = cells[0].row
        if row >= 5:
            require(sheet.row_dimensions[row].height == reference.row_dimensions[row].height,
                    f"{SYSTEM_SHEET} 第 {row} 行行高回读不符。")
            require(cells[-1].fill.patternType == "solid" and
                    cells[-1].fill.fgColor == reference.cell(row, 10).fill.fgColor,
                    f"{SYSTEM_SHEET} 第 {row} 行工程师确认栏底色回读不符。")


def verify_materials_sheet(sheet, reference):
    expected_range = reference.tables["MissingMaterials"].ref
    detail_table = sheet.tables.get("MissingMaterials")
    require(detail_table is not None and detail_table.ref == expected_range and
            detail_table.autoFilter is not None and detail_table.autoFilter.ref == expected_range,
            f"{MATERIALS_SHEET} 明细筛选范围回读不符。")
    require(sheet.max_row == reference.max_row and sheet.max_column == reference.max_column,
            f"{MATERIALS_SHEET} 行列范围回读不符。")
    require(sheet.merged_cells.ranges == reference.merged_cells.ranges,
            f"{MATERIALS_SHEET} 合并区域回读不符。")
    for column, dimension in reference.column_dimensions.items():
        require(column in sheet.column_dimensions and sheet.column_dimensions[column].width == dimension.width,
                f"{MATERIALS_SHEET} {column} 列列宽回读不符。")
    for cells in sheet.iter_rows():
        row = cells[0].row
        require(sheet.row_dimensions[row].height == reference.row_dimensions[row].height,
                f"{MATERIALS_SHEET} 第 {row} 行行高回读不符。")
        for cell in cells:
            expected = reference[cell.coordinate]
            label = f"{MATERIALS_SHEET}!{cell.coordinate}"
            require(cell.value == expected.value and cell.data_type == expected.data_type, f"{label} 内容回读不符。")
            require(cell.font == copy(expected.font) and cell.border == copy(expected.border) and
                    cell.alignment == copy(expected.alignment) and cell.fill == copy(expected.fill) and
                    cell.number_format == expected.number_format, f"{label} 样式回读不符。")


def verify_report(file, report):
    with closing(load_workbook(file)) as workbook, closing(load_workbook(file, data_only=True)) as values:
        require(workbook.sheetnames == report.book.sheetnames, "回读工作表名称或顺序不符。")
        for name, details in report.details.items():
            sheet = workbook[name]
            require(sheet.freeze_panes == report.book[name].freeze_panes, f"{name} 冻结位置回读不符。")
            for row, column, expected, engineer_column in details:
                require(sheet.cell(row, column).value == expected, f"{name} 第 {row} 行明细定位不符。")
                if engineer_column is not None:
                    require(sheet.cell(row, engineer_column).value is None,
                            f"{name} 第 {row} 行工程师复核栏应留空。")
        for name, formulas in report.formulas.items():
            for address, (expression, expected) in formulas.items():
                cell = workbook[name][address]
                require(cell.data_type == "f" and cell.number_format != "@" and
                        cell.value == expression and values[name][address].value == expected,
                        f"{name}!{address} 公式或缓存值回读不符。")
        for reference, readback in zip(report.book.worksheets, workbook.worksheets):
            require(len(reference.tables) == len(readback.tables) and
                    len(reference.data_validations.dataValidation) == len(readback.data_validations.dataValidation),
                    f"{readback.title} 筛选表或数据验证回读不符。")
            if readback.title == SYSTEM_SHEET:
                verify_system_sheet(readback, reference)
            elif readback.title == MATERIALS_SHEET:
                verify_materials_sheet(readback, reference)
        if SYSTEM_SHEET in workbook.sheetnames:
            name = "原理图评审"
            for row, *_ in report.details.get(name, ()):
                for column in ("C", "H", "I"):
                    address = f"{column}{row}"
                    require(workbook[name][address].value == report.book[name][address].value,
                            f"{name}!{address} 选型或整机索引回读不符。")


def export_report(report, target):
    require(target.suffix.lower() == ".xlsx", "输出文件必须使用 .xlsx 扩展名。")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="pcba-review-", dir=target.parent) as scratch:
        raw, candidate = Path(scratch) / "raw.xlsx", Path(scratch) / "verified.xlsx"
        report.book.save(raw)
        cache_workbook(raw, candidate, report)
        verify_report(candidate, report)
        # Use exclusive creation to preserve a concurrent or prior report at the requested path.
        created = False
        try:
            with candidate.open("rb") as source, target.open("xb") as output:
                created = True
                shutil.copyfileobj(source, output)
        except OSError:
            if created:
                target.unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_json", type=Path)
    parser.add_argument("output_xlsx", type=Path)
    parser.add_argument("--pcb-only", action="store_true", help="仅生成 PCB 爬电距离检查表。")
    parser.add_argument("--dashboard", action="store_true", help="附加首页工程师整改总览。")
    args = parser.parse_args()
    data = json.loads(args.review_json.read_text(encoding="utf-8-sig"))
    report = workbook_report(data, args.review_json.resolve().parent, pcb_only=args.pcb_only,
                             with_dashboard=args.dashboard)
    export_report(report, args.output_xlsx)
    if sys.stdout is not None:
        print(args.output_xlsx.resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, ImportError) as error:
        sys.exit(str(error))
