#!/usr/bin/env python3
"""Normalize BOM designators without dropping or rewriting rows or cell values."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import json
import re
import unicodedata

from altium_io import write_json


DESIGNATOR = re.compile(r"[A-Z][A-Z_]*[0-9]+[A-Z]?")
SEPARATOR = re.compile(r"[\s,;、/]+")


def column_number(label: str) -> int:
    label = label.upper()
    if not re.fullmatch(r"[A-Z]{1,3}", label):
        raise argparse.ArgumentTypeError("请输入 Excel 列名，例如 H 或 AA")
    number = 0
    for letter in label:
        number = number * 26 + ord(letter) - ord("A") + 1
    if number > 16384:
        raise argparse.ArgumentTypeError("Excel 列名最大为 XFD")
    return number


def row_value(row: dict, index: int | None):
    if index is None or not 0 <= index < len(row["values"]):
        return None
    return row["values"][index]


def normalize(document: dict, name: str, header: int, designator: int, role: int | None) -> dict:
    if document.get("schema") != "pcba-bom-office-v1":
        raise ValueError("需要 read-bom-office.ps1 生成的 pcba-bom-office-v1 JSON")
    sheets = [sheet for sheet in document["worksheets"] if sheet["name"] == name]
    if len(sheets) != 1:
        raise ValueError(f"无法唯一定位工作表 {name!r}")
    sheet = sheets[0]
    rows = sheet["rows"]
    if header not in {row["row"] for row in rows}:
        raise ValueError(f"表头物理行 {header} 不在导出范围内")
    first = sheet["first_column"]
    for column in (designator, role):
        if column is not None and not first <= column < first + sheet["column_count"]:
            raise ValueError(f"Excel 物理列 {column} 不在导出范围内")

    counts: Counter[str] = Counter()
    without_designators = []
    with_unparsed_tokens = []
    for row in rows:
        row.pop("designator_evidence", None)
        if row["row"] <= header or not any(value not in (None, "") for value in row["values"]):
            continue
        raw = row_value(row, designator - first)
        normalized = unicodedata.normalize("NFKC", str(raw)).upper() if raw is not None else ""
        tokens = [token for token in SEPARATOR.split(normalized) if token]
        refs = [token for token in tokens if DESIGNATOR.fullmatch(token)]
        other = [token for token in tokens if not DESIGNATOR.fullmatch(token)]
        row["designator_evidence"] = {"raw": raw, "references": refs, "unparsed_tokens": other}
        if role is not None:
            row["designator_evidence"]["role_label"] = row_value(row, role - first)
        counts.update(refs)
        if not refs:
            without_designators.append(row["row"])
        if other:
            with_unparsed_tokens.append(row["row"])

    sheet["designator_summary"] = {
        "header_row": header,
        "designator_column": designator,
        "role_column": role,
        "physical_rows": len(rows),
        "reference_occurrences": sum(counts.values()),
        "unique_references": len(counts),
        "duplicate_references": {ref: count for ref, count in sorted(counts.items()) if count > 1},
        "rows_without_designators": without_designators,
        "rows_with_unparsed_tokens": with_unparsed_tokens,
    }
    return document


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--sheet", required=True)
    parser.add_argument("--header-row", required=True, type=int)
    parser.add_argument("--designator-column", required=True, type=column_number)
    parser.add_argument("--role-column", type=column_number)
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    try:
        payload = json.loads(options.evidence.read_text(encoding="utf-8-sig"))
        normalized = normalize(payload, options.sheet, options.header_row, options.designator_column,
                               options.role_column)
        write_json(options.out, normalized, [options.evidence])
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(1, f"无法归一化 BOM：{error}\n")


if __name__ == "__main__":
    main()
