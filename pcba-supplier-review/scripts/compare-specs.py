#!/usr/bin/env python3
"""Extract explicit engineering specifications and compare them without guessing from MPNs."""

from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import json
import re

from altium_io import write_json


NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
START = r"(?<![A-Za-z0-9_.+\-])"
END = r"(?![A-Za-z0-9_.])"
PREFIX = {"": "1", "p": "1e-12", "n": "1e-9", "u": "1e-6", "m": "1e-3",
          "k": "1e3", "K": "1e3", "M": "1e6", "R": "1"}
FIELDS = ("nominal", "tolerance", "voltage", "current", "power", "dielectric", "recovery",
          "recovery_time", "package", "safety_class", "certification_mentions")
RESISTANCE = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[mMkK]?)\s*(?:[ΩΩ]|[Oo][Hh][Mm][Ss]?){END}")
CAPACITANCE = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[pPnNuUµμmM]?)\s*[Ff]{END}")
INDUCTANCE = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[nNuUµμmM]?)\s*[Hh]{END}")
RESISTANCE_EMBEDDED = re.compile(rf"{START}(?P<whole>[0-9]+)(?P<p>[rRkKM])(?P<f>[0-9]+)(?![A-Za-z0-9_.%％])")
RESISTANCE_MARK = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[rRkKM])(?={END}|{NUMBER}\s*[%％])")
PERCENT = re.compile(rf"(?<![0-9.])(?:±\s*)?(?P<n>{NUMBER})\s*[%％]")
VOLTAGE = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[mMkK]?)\s*[Vv](?:\s*(?P<basis>RMS|PEAK|PK|AC|DC))?{END}", re.I)
CURRENT = re.compile(rf"{START}(?P<n>{NUMBER})\s*(?P<p>[µμuUmM]?)\s*[Aa](?:\s*(?P<basis>RMS|PEAK|PK|AC|DC))?{END}", re.I)
POWER = re.compile(rf"{START}(?P<n>{NUMBER})(?:\s*/\s*(?P<den>[1-9][0-9]*))?\s*(?P<p>[mMkK]?)\s*[Ww]{END}")
TRR = re.compile(rf"{START}[Tt][Rr][Rr]\s*[:=：]?\s*(?P<n>{NUMBER})\s*(?P<p>[nNuUµμmM])\s*[Ss]{END}")
CONDITIONAL_PREFIX = re.compile(
    rf"(?:[<>≤≥~～≈±@]|\b(?:at|test|typ)\b|工作(?:电压|电流|功率)?|实测|测试|压降|典型|约|{NUMBER}\s*[-–—至])\s*[:=：]?\s*$",
    re.I,
)
DIELECTRIC = re.compile(r"(?<![A-Za-z0-9_])(X7R|X5R|C0G|NP0|Y5V|Z5U)(?![A-Za-z0-9_])", re.I)
RECOVERY = re.compile(
    r"超快(?:速)?恢复|标准(?:速度)?恢复|普通(?:速度)?恢复|快(?:速)?恢复"
    r"|\b(?:ultra[- ]?fast|standard|fast)\s+recovery\b",
    re.I,
)
LABELLED_PACKAGE = re.compile(r"(?i)(?:封装|package\b|pkg\b)\s*[:：=]?\s*([A-Z0-9][A-Z0-9_.-]*(?:\([0-9]+\))?)")
COMMON_DIODE_PACKAGE = re.compile(r"(?<![A-Za-z0-9_.-])(SMA|SMB|SMC|SOD-?[0-9]+[A-Z]?|DO-?[0-9]+[A-Z]*)(?![A-Za-z0-9_.-])", re.I)
SAFETY_CLASS = re.compile(r"(?<![A-Za-z0-9_.-])(X[12]|Y[12])(?![A-Za-z0-9_.-])", re.I)
CERTIFICATION = re.compile(r"(?<![A-Za-z0-9_.-])(UL|VDE|CQC|ENEC|TUV|TÜV)(?![A-Za-z0-9_.-])", re.I)
NEGATED = re.compile(r"(?:\bnot\b|\bno\b|非|无|未取得|未通过|待)\s*$", re.I)


def normalized_decimal(number: str, prefix: str = "", denominator: str = "1") -> str:
    prefix = {"µ": "u", "μ": "u", "U": "u", "P": "p", "N": "n", "r": "R"}.get(prefix, prefix)
    value = Decimal(number) * Decimal(PREFIX[prefix]) / Decimal(denominator)
    return format(value.normalize(), "f")


def observations_from(raw: str, kind: str, package: str | None) -> dict:
    observations = defaultdict(list)

    def add(field, token, offset, value, unit=None, basis=None, source="description"):
        observations[field].append(
            {"value": value, "unit": unit, "basis": basis, "source": source,
             "span": [offset, offset + len(token)], "text": token}
        )

    def numbers(field, regex, unit):
        for match in regex.finditer(raw):
            before = raw[:match.start()]
            if CONDITIONAL_PREFIX.search(before) or NEGATED.search(before):
                continue
            data = match.groupdict()
            prefix = data.get("p") or ""
            basis = data.get("basis")
            value = normalized_decimal(data["n"], prefix, data.get("den") or "1")
            add(field, match[0], match.start(), value, unit, basis.upper().replace("PEAK", "PK") if basis else None)

    if kind in ("resistor", "generic"):
        numbers("nominal", RESISTANCE, "Ω")
    if kind in ("capacitor", "generic"):
        numbers("nominal", CAPACITANCE, "F")
    if kind in ("inductor", "generic"):
        numbers("nominal", INDUCTANCE, "H")
    if kind == "resistor":
        for match in RESISTANCE_EMBEDDED.finditer(raw):
            if not CONDITIONAL_PREFIX.search(raw[:match.start()]):
                value = normalized_decimal(f"{match['whole']}.{match['f']}", match["p"])
                add("nominal", match[0], match.start(), value, "Ω")
        numbers("nominal", RESISTANCE_MARK, "Ω")
    if kind in ("resistor", "capacitor", "inductor"):
        nominal_ends = {item["span"][1] for item in observations["nominal"]}
        for match in PERCENT.finditer(raw):
            start = match.start()
            if start not in nominal_ends and (start and raw[start - 1].isascii() and raw[start - 1].isalnum()):
                continue
            if not CONDITIONAL_PREFIX.search(raw[:start]):
                add("tolerance", match[0], start, normalized_decimal(match["n"]), "%")
    for field, regex, unit in (("voltage", VOLTAGE, "V"), ("current", CURRENT, "A"), ("power", POWER, "W")):
        numbers(field, regex, unit)
    if kind in ("capacitor", "generic"):
        for match in DIELECTRIC.finditer(raw):
            if not NEGATED.search(raw[:match.start()]):
                dielectric = match[0].upper().replace("NP0", "C0G")
                add("dielectric", match[0], match.start(), dielectric)
        for match in SAFETY_CLASS.finditer(raw):
            if not NEGATED.search(raw[:match.start()]):
                add("safety_class", match[0], match.start(), match[0].upper())
    if kind in ("diode", "generic"):
        for match in RECOVERY.finditer(raw):
            if NEGATED.search(raw[:match.start()]):
                continue
            token = match[0].lower()
            recovery = "ultrafast" if token.startswith(("ultra", "超")) else (
                "standard" if token.startswith(("standard", "标准", "普通")) else "fast"
            )
            add("recovery", match[0], match.start(), recovery)
        numbers("recovery_time", TRR, "s")
    for match in LABELLED_PACKAGE.finditer(raw):
        add("package", match[1], match.start(1), match[1].upper())
    if kind == "diode":
        for match in COMMON_DIODE_PACKAGE.finditer(raw):
            add("package", match[0], match.start(), match[0].upper())
    if package and package.strip():
        add("package", package, 0, package.strip().upper(), source="package_column")
    for match in CERTIFICATION.finditer(raw):
        if not NEGATED.search(raw[:match.start()]):
            add("certification_mentions", match[0], match.start(), match[0].upper().replace("Ü", "U"))
    return observations


def extract(raw: str, kind: str, package: str | None, evidence: list[dict]) -> dict:
    observations = observations_from(raw, kind, package)
    for index, source in enumerate(evidence):
        for field, recorded in observations_from(source["description"], kind, None).items():
            observations[field].extend(
                {**item, "source": "additional_evidence", "evidence_index": index}
                for item in recorded
            )
    fields = {}
    for field in FIELDS:
        items = observations[field]
        values = list(dict.fromkeys((item["value"], item["unit"], item["basis"]) for item in items))
        if not values:
            fields[field] = {"status": "unknown", "evidence": []}
        elif field == "certification_mentions":
            fields[field] = {"status": "mentioned", "values": sorted(value[0] for value in values), "evidence": items}
        elif len(values) > 1:
            fields[field] = {"status": "ambiguous", "evidence": items}
        else:
            value, unit, basis = values[0]
            fields[field] = {"status": "explicit", "value": value, "unit": unit,
                             "basis": basis, "evidence": items}
    return {"raw": raw, "package_column": package, "additional_evidence": evidence, "fields": fields}


def compare(schematic: dict, bom: dict) -> dict:
    result = {}
    for field in FIELDS:
        left = schematic["fields"][field]
        right = bom["fields"][field]
        if left["status"] != "explicit" or right["status"] != "explicit":
            result[field] = {"status": "unresolved", "reason": "missing, ambiguous, or unverified evidence"}
        elif (left["unit"], left["basis"]) != (right["unit"], right["basis"]):
            result[field] = {"status": "unresolved", "reason": "different units or rating bases"}
        else:
            result[field] = {"status": "same" if left["value"] == right["value"] else "different"}
    return result


def passive_change(kind, original, candidate, comparison, application_evidence):
    """Classify ordinary passive changes using explicitly comparable fields and reviewed use constraints."""
    result = {"application_evidence": application_evidence, "assess_sheet": "Sheet3"}
    if comparison["nominal"]["status"] == "different":
        return {**result, "priority": "P1", "state": "nominal_change_requires_calculation"}
    if kind not in {"resistor", "capacitor"} or any(comparison[field]["status"] != "same" for field in ("nominal", "package")):
        return {**result, "state": "unresolved_nominal_or_package"}
    if any(original["fields"][field]["evidence"] or candidate["fields"][field]["evidence"]
           for field in ("certification_mentions", "safety_class")):
        return {**result, "state": "verify_safety_rated_application"}
    if kind == "capacitor" and comparison["dielectric"]["status"] == "different":
        return {**result, "priority": "P1", "state": "changed_dielectric"}
    adjustments = {"tolerance": -1, "voltage": 1, "power": 1, "current": 1}
    improvements = []
    for field, direction in adjustments.items():
        left, right = original["fields"][field], candidate["fields"][field]
        if left["status"] == right["status"] == "unknown":
            continue
        flag = comparison[field]["status"]
        if flag == "unresolved" or (flag == "different" and field == "voltage" and not left.get("basis")):
            return {**result, "state": "unresolved_rating", "field": field}
        delta = (Decimal(right["value"]) - Decimal(left["value"])) * direction
        if delta < 0:
            return {**result, "priority": "P1", "state": "reduced_rating_or_tolerance", "field": field}
        if delta > 0:
            improvements.append(field)
    if improvements:
        return {**result, "priority": "Info", "state": "verified_application_upgrade", "improvements": improvements}
    return {**result, "state": "no_upgrade_detected"}


def read_evidence(path: Path | None) -> list[dict]:
    if path is None:
        return []
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list):
        raise ValueError(f"{path} should contain a list of evidence records")
    for item in payload:
        if not isinstance(item, dict) or any(
            not isinstance(item.get(field), str) or not item[field].strip()
            for field in ("source", "description")
        ):
            raise ValueError(f"{path} requires nonempty source and description for each evidence record")
    return [{"source": item["source"], "description": item["description"]} for item in payload]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("resistor", "capacitor", "inductor", "diode", "generic"), default="generic")
    parser.add_argument("--schematic", required=True)
    parser.add_argument("--bom", required=True)
    parser.add_argument("--schematic-package")
    parser.add_argument("--bom-package")
    parser.add_argument("--schematic-evidence", type=Path, help="Optional JSON list of verified source/description pairs")
    parser.add_argument("--bom-evidence", type=Path, help="Optional JSON list of verified source/description pairs")
    parser.add_argument("--application-evidence", help="已复核用途、温漂、封装和应用所需限制的可追溯证据")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    try:
        schematic = extract(options.schematic, options.kind, options.schematic_package, read_evidence(options.schematic_evidence))
        bom = extract(options.bom, options.kind, options.bom_package, read_evidence(options.bom_evidence))
        comparison = compare(schematic, bom)
        document = {"schema": "pcba-spec-evidence-v1", "kind": options.kind, "schematic": schematic, "bom": bom,
                    "comparison": comparison}
        if options.application_evidence and options.application_evidence.strip():
            document["passive_change"] = passive_change(
                options.kind, schematic, bom, comparison, options.application_evidence.strip(),
            )
        if options.out:
            sources = [path for path in (options.schematic_evidence, options.bom_evidence) if path is not None]
            write_json(options.out, document, sources)
        else:
            print(json.dumps(document, ensure_ascii=False, indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f"无法处理规格证据：{error}\n")


if __name__ == "__main__":
    main()
