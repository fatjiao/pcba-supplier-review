"""Apply the company PCB checklist to exact CAD distances or proven bounds."""

import argparse
from decimal import Decimal
import json
import math
from pathlib import Path


DEFAULT_CATALOG = Path(__file__).resolve().parent.parent / 'references' / 'pcb-safety-rules.json'
BRANCH_KEYS = ('market', 'supply', 'pollution_degree')
POLLUTION_DEGREES = {'I': 1, 'II': 2, 'III': 3}
INSULATION_CLASSES = {'基本绝缘': 'basic', '辅助绝缘': 'basic', '加强绝缘': 'reinforced'}
COATING_TYPE_1 = 'IEC 60664-3:2016 Type 1'


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def load_rule_catalog(path=DEFAULT_CATALOG):
    catalog = read_json(path)
    if catalog.get('schema_version') != 1 or not isinstance(catalog.get('rules'), dict):
        raise ValueError('PCB 检查表规则文件的格式版本或 rules 字段无效。')
    if 'iec_references' in catalog and not isinstance(catalog['iec_references'], dict):
        raise ValueError('iec_references 必须为对象。')
    return catalog


def quantity(value, label):
    if value is None:
        return None
    if type(value) not in (int, float):
        raise ValueError(f'{label} 必须是非负数。')
    number = Decimal(str(value))
    if not number.is_finite() or number < 0 or not math.isfinite(float(number)):
        raise ValueError(f'{label} 必须是有限的非负数。')
    return number


def thresholds(rule, voltage):
    limit = rule['limit']
    if isinstance(limit, dict):
        if voltage is None:
            return None, None
        threshold = quantity(limit['threshold_vrms'], '限值基准电压')
        base = quantity(limit['base_mm'], '基准限值')
        rise = quantity(limit['rise_mm'], '限值增量')
        interval = quantity(limit['interval_vrms'], '限值电压间隔')
        if not interval:
            raise ValueError('限值电压间隔必须大于零。')
        limit_mm = base + max(Decimal(0), voltage - threshold) * rise / interval
    else:
        limit_mm = quantity(limit, '安规底线 J')
    target = rule['recommended']
    if isinstance(target, dict):
        target_mm = limit_mm + quantity(target['add_to_limit_mm'], '公司推荐余量')
    else:
        target_mm = quantity(target, '公司推荐值 K')
    if target_mm < limit_mm:
        raise ValueError('公司推荐值 K 低于安规底线 J，请复核规则文件。')
    return limit_mm, target_mm


def interval(measurement, row_id):
    exact = quantity(measurement.get('measurement_mm'), f'{row_id} 实测距离')
    lower = quantity(measurement.get('lower_bound_mm'), f'{row_id} 距离下界')
    upper = quantity(measurement.get('upper_bound_mm'), f'{row_id} 距离上界')
    if exact is not None:
        if lower is not None or upper is not None:
            raise ValueError(f'{row_id} 请提供实测值或区间其中一种。')
        return exact, exact, True
    if lower is not None and upper is not None and lower > upper:
        raise ValueError(f'{row_id} 距离下界大于上界。')
    return lower, upper, False


def number_or_blank(value):
    return float(value) if value is not None else None


def format_mm(value):
    return format(value, '.12g') + ' mm'


def compare_bounds(low, high, limit, target):
    if high is not None and high < limit:
        return 'NG', False, '距离低于安规底线 J。', high, 'upper'
    if low is None or low < limit:
        return 'NG', False, '缺少满足安规底线 J 的距离证据。', low if low is not None else high, 'lower' if low is not None else 'upper'
    if low >= target:
        return 'OK', False, '达到安规底线 J 和公司推荐值 K。', low, 'lower'
    if high is not None and high < target:
        return 'OK', True, '达到安规底线 J，低于公司推荐值 K。', low, 'lower'
    return 'OK', False, '距离下界达到安规底线 J。公司推荐值 K 尚待复核。', low, 'lower'


def operating_voltage_matches(rule, voltage):
    band = rule.get('working_vrms_band')
    if band is None:
        return True
    if voltage is None:
        return False
    lower = band.get('lower_inclusive', 0)
    upper = band.get('upper_exclusive')
    return lower <= voltage and (upper is None or voltage < upper)


def condition_evidence(conditions, field, label):
    reference = conditions.get(field)
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError(f'{label} 缺少原始取证位置 {field}。')
    return reference.strip()


def group_for_cti(cti):
    if cti is not None:
        for minimum, group in ((600, 'I'), (400, 'II'), (175, 'IIIa'), (100, 'IIIb')):
            if cti >= minimum:
                return group
    return None


def read_conditions(item, voltage):
    conditions = item.get('operating_conditions')
    if conditions is None:
        return None, ''
    if not isinstance(conditions, dict):
        raise ValueError('operating_conditions 必须为对象。')
    peak = quantity(conditions.get('working_vpeak'), '工作峰值电压 Vpeak')
    cti = quantity(conditions.get('material_cti'), '材料 CTI')
    descriptions = []
    for value, label, evidence in ((voltage, 'Vrms', 'voltage_evidence'), (peak, 'Vpeak', 'peak_evidence'),
                                   (cti, 'CTI', 'material_evidence')):
        if value is None:
            continue
        reference = condition_evidence(conditions, evidence, label)
        descriptions.append(f'{label} {value}（{reference}）')
    coating = conditions.get('coating')
    if coating is not None:
        if not isinstance(coating, str) or not coating.strip() or not str(conditions.get('coating_evidence') or '').strip():
            raise ValueError('涂层状态需要涂层证据。')
        descriptions.append(f"涂层 {coating}（{conditions['coating_evidence']}）")
    coated = conditions.get('conformal_coating')
    qualification = conditions.get('coating_qualification')
    if coated is not None and type(coated) is not bool:
        raise ValueError('conformal_coating 必须为布尔值。')
    if qualification is not None and (coated is not True or qualification != COATING_TYPE_1):
        raise ValueError(f'coating_qualification 须与 conformal_coating=true 及 {COATING_TYPE_1} 的路径级资格证据对应。')
    if coated:
        proof = condition_evidence(conditions, 'coating_evidence', '三防漆状态或 Type 1 资格')
        descriptions.append(f"三防漆 {qualification or '已记录'}（{proof}）")
    elif coated is False:
        descriptions.append('未使用三防漆评估')
    if not descriptions:
        raise ValueError('operating_conditions 需要至少一项可追溯工况或材料参数。')
    parsed = {
        **conditions,
        'working_vpeak': peak,
        'material_cti': cti,
        'cti_group': group_for_cti(cti),
    }
    return parsed, ' 工况与材料证据：' + '，'.join(descriptions) + '。J/K 使用已选公司的现行条款。'


def interpolate_anchors(voltage, anchors, column, use_bands=False):
    """Use the first anchor below the table and leave values above it unresolved."""
    points = [(quantity(row[0], '参考表电压'), quantity(row[column], '参考表距离')) for row in anchors]
    if voltage <= points[0][0]:
        return points[0][1]
    for (left_v, left_mm), (right_v, right_mm) in zip(points, points[1:]):
        if voltage <= right_v:
            if use_bands:
                return right_mm
            return left_mm + (right_mm - left_mm) * (voltage - left_v) / (right_v - left_v)
    return None


def insulation_distances(basic, reinforced):
    return {'basic': basic, 'reinforced': reinforced}


def creepage_reference(catalog, profile, voltage, group, degree):
    if voltage is None or group is None or degree is None:
        return insulation_distances(None, None)
    # Table F.5 does not recommend IIIb in PD3 above 630 V. Table 17 limits
    # IIIb in PD3 to 50 V. Both tables share one group III distance column.
    if degree == 3 and group == 'IIIb' and voltage > (50 if profile == 'iec_60335_1' else 630):
        return insulation_distances(None, None)
    column = 'pd1' if degree == 1 else f'pd{degree}_{group[:3]}'
    index = catalog['creepage_columns'].index(column)
    anchors = catalog['creepage_anchors_mm']
    use_bands = False
    if profile == 'iec_60335_1':
        appliance = catalog[profile]
        use_bands = voltage > appliance['ceiling_anchors_from_vrms']
        if use_bands:
            anchors = appliance['creepage_voltage_bands_mm']
        else:
            anchors = [row for row in anchors if row[0] in appliance['creepage_anchor_voltages']]
    basic = interpolate_anchors(voltage, anchors, index, use_bands)
    multiplier = quantity(catalog['reinforced_creepage_factor'], '加强绝缘爬电系数')
    return insulation_distances(basic, None if basic is None else basic * multiplier)


def clearance_reference(catalog, peak, degree):
    if peak is None or degree is None:
        return insulation_distances(None, None)
    minimum = quantity(catalog['clearance_pd_minimum_mm'][str(degree)], '污染等级间隙下限')
    factor = quantity(catalog['reinforced_peak_factor'], '加强绝缘峰值电压系数')
    clearances = []
    for withstand in (peak, peak * factor):
        estimate = interpolate_anchors(withstand, catalog['clearance_anchors_mm'], 1)
        clearances.append(None if estimate is None else max(estimate, minimum))
    return insulation_distances(*clearances)


def numeric_distances(distances):
    return {insulation: number_or_blank(value) for insulation, value in distances.items()}


def iec_scenario(catalog, profile, voltage, peak, group, degree):
    return {
        'pollution_degree': degree,
        'creepage_mm': numeric_distances(creepage_reference(catalog, profile, voltage, group, degree)),
        'clearance_mm': numeric_distances(clearance_reference(catalog, peak, degree)),
    }


def evaluate_iec(catalog, rule, conditions, voltage, limit, target, status, low, high):
    if catalog is None or conditions is None:
        return {}, ''
    profile = conditions.get('iec_profile', 'iec_60664_1')
    if not isinstance(profile, str) or profile not in catalog['creepage_sources']:
        raise ValueError('iec_profile 必须为 iec_60664_1 或 iec_60335_1。')
    rule_degree = POLLUTION_DEGREES.get(rule['pollution_degree']) if rule else None
    degree = conditions.get('pollution_degree')
    if degree is None:
        degree = rule_degree
        degree_source = '所选公司条款' if rule_degree else None
    else:
        if type(degree) is not int or degree not in (1, 2, 3):
            raise ValueError('operating_conditions.pollution_degree 必须为整数 1、2 或 3。')
        degree_source = (condition_evidence(conditions, 'pollution_evidence', '污染等级')
                         if degree != rule_degree or 'pollution_evidence' in conditions else '所选公司条款')
    peak, group = conditions['working_vpeak'], conditions['cti_group']
    creepage = creepage_reference(catalog, profile, voltage, group, degree)
    clearance = clearance_reference(catalog, peak, degree)
    insulation = INSULATION_CLASSES.get(rule.get('insulation')) if rule else None
    metric = rule['metric'] if rule else None
    reference = None
    if metric == '爬电距离':
        reference = creepage.get(insulation)
        if reference is not None and clearance[insulation] is not None:
            reference = max(reference, clearance[insulation])
    elif metric == '电气间隙':
        reference = clearance.get(insulation)

    effective = max(limit, reference) if limit is not None and reference is not None else limit
    effective_status = status
    if status == 'OK' and effective > limit:
        effective_status = compare_bounds(low, high, effective, max(target, effective))[0]
    details = {
        'profile': profile,
        'creepage_source': catalog['creepage_sources'][profile],
        'clearance_source': catalog['clearance_source'],
        'scope': catalog['scope'],
        'pollution_degree': degree,
        'pollution_evidence': degree_source,
        'insulation_class': insulation,
        'reference_status': 'available' if reference is not None else 'unavailable',
    }
    note = f' CTI 分组 {group}。' if group else ' '
    if reference is None:
        note += '所选条款无可用 IEC 工作电压参照。请核查绝缘类别、污染等级、取证与适用范围。'
    else:
        note += f'IEC 工作电压参照（{profile}，PD{degree}）{format_mm(reference)}。'
        if effective is not None:
            note += f'综合限值 {format_mm(effective)}，综合判定 {effective_status}。'
    if conditions.get('coating_qualification') == COATING_TYPE_1:
        details['coating_source'] = catalog['coating_source']
        details['coated_pd1_reference'] = iec_scenario(catalog, profile, voltage, peak, group, 1)
        details['uncoated_references'] = {
            f'PD{pd}': iec_scenario(catalog, profile, voltage, peak, group, pd) for pd in (2, 3)
        }
        note += '已列出 Type 1 涂层下 PD1 参考及未涂覆 PD2/PD3 对照。综合判定使用所选未涂覆基准。'
    return {
        'company_limit_mm': number_or_blank(limit),
        'company_recommended_mm': number_or_blank(target),
        'cti_group': group,
        'iec_creepage_mm': numeric_distances(creepage),
        'iec_clearance_mm': numeric_distances(clearance),
        'iec_reference_mm': number_or_blank(reference),
        'effective_limit_mm': number_or_blank(effective),
        'effective_limit_basis': ('max_company_j_iec' if reference is not None else 'company_j') if limit is not None else None,
        'effective_status': effective_status,
        'iec': details,
    }, note


def row_disposition(item, rule, branch, evidence, voltage, low, high, limit, target):
    applicable = item.get('applicable')
    if applicable is not None and type(applicable) is not bool:
        raise ValueError(f'{item["id"]} applicable 必须是 true、false 或 null。')
    if not rule:
        return 'NG', False, '未映射到公司检查表条目。', None, ''
    if any(branch.get(key) is not None and branch[key] != rule[key] for key in BRANCH_KEYS):
        return 'NG', False, '所选条目与报告的市场、电源方案或污染等级不符。', None, ''
    if applicable is False and evidence:
        return 'NC', False, '确认不适用。', None, ''
    if applicable is not True:
        return 'NG', False, '缺少条款适用性证据。', None, ''
    if not operating_voltage_matches(rule, voltage):
        return 'NG', False, '工作电压缺失或不在该条款的电压分段内。', None, ''
    if limit is None:
        return 'NG', False, '原表按工作电压计算限值，当前缺少工作电压 Vrms。', None, ''
    if not item.get('location'):
        return 'NG', False, '缺少量测对象及定位。', None, ''
    if rule.get('assembly_evidence') and item.get('measurement_basis') != 'assembly':
        return 'NG', False, '本条款需要可回查的整机或装配量测。', None, ''
    return compare_bounds(low, high, limit, target)


def evaluate_row(item, rules, branch=None, iec_catalog=None):
    row_id = item['id']
    if not isinstance(row_id, str) or not row_id.strip():
        raise ValueError('每个 PCB 检查项必须有非空的文本 id。')
    rule_row = item.get('rule_row')
    rule = rules.get(str(rule_row)) if rule_row is not None else None
    evidence = str(item.get('evidence') or item.get('note') or '').strip()
    voltage = quantity(item.get('working_vrms'), f'{row_id} 工作电压 Vrms')
    low, high, exact = interval(item, row_id)
    limit, target = thresholds(rule, voltage) if rule else (None, None)
    status, amber, reason, measured, bound = row_disposition(
        item, rule, branch or {}, evidence, voltage, low, high, limit, target
    )
    if low is not None and high is not None and not exact:
        reason += f'可复核区间为 {format_mm(low)} 至 {format_mm(high)}。'
    if rule and rule.get('source_note'):
        reason += rule['source_note']
    if evidence:
        reason += f' {evidence}'
    conditions, descriptions = read_conditions(item, voltage)
    dynamic, dynamic_note = evaluate_iec(iec_catalog, rule, conditions, voltage, limit, target, status, low, high)
    reason += descriptions + dynamic_note
    criterion = rule['criterion'] if rule else '待映射公司检查项'
    if rule:
        reference = f"J{rule_row}:K{rule_row}，{rule['enforcement']}，{rule['market']} / {rule['supply']} / 污染等级 {rule['pollution_degree']}"
    else:
        reference = f'未找到公司检查表行 {rule_row}' if rule_row is not None else '未映射公司检查表'
    comparable = measured is not None and limit is not None
    return {
        **item,
        **dynamic,
        'boundary': item.get('boundary') or criterion,
        'metric': item.get('metric') or (rule['metric'] if rule else '待核对'),
        'location': item.get('location') or '未提供定位',
        'vrms': number_or_blank(voltage),
        'limit': number_or_blank(limit),
        'target': number_or_blank(target),
        'measured': number_or_blank(measured),
        'status': status,
        'amber': amber,
        'note': reason,
        'rule': reference,
        'lowerBound': comparable and not exact and bound == 'lower',
        'upperBound': comparable and not exact and bound == 'upper',
        'comparable': comparable,
        'marginAllowed': comparable and exact,
    }


def evaluate_document(document, rule_catalog):
    """Return workbook-ready pcbSafety rows while keeping other report sections intact."""
    safety = document['pcbSafety']
    branch = {key: safety.get(key) for key in BRANCH_KEYS}
    rows = [evaluate_row(row, rule_catalog['rules'], branch, rule_catalog.get('iec_references')) for row in safety['rows']]
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError('PCB 检查项 id 有重复。')
    source = rule_catalog['source']
    citation = f"{source['workbook']} / 第 {source['tab_index']} 个工作表「{source['sheet']}」 / {source['range']}"
    iec_sources = [row['iec'][field] for row in rows if isinstance(row.get('iec'), dict)
                   for field in ('creepage_source', 'clearance_source', 'coating_source') if field in row['iec']]
    sources = list(dict.fromkeys([citation, *safety.get('sources', []), *iec_sources]))
    return {**document, 'pcbSafety': {**safety, 'sources': sources, 'rows': rows}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='待判定的 PCB 距离记录 JSON')
    parser.add_argument('output', type=Path, help='供 Excel 生成器使用的报告 JSON')
    parser.add_argument('--rules', type=Path, default=DEFAULT_CATALOG, help='覆盖包内公司规则文件')
    args = parser.parse_args()
    try:
        result = evaluate_document(read_json(args.input), load_rule_catalog(args.rules))
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
