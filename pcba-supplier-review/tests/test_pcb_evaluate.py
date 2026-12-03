"""Known-distance and evidence regressions for FB-19."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from pcb_evaluate import COATING_TYPE_1, evaluate_document, group_for_cti, load_rule_catalog


class DynamicLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_rule_catalog()

    def evaluate(self, rule_row=17, vrms=250, vpeak=373, cti=175, measured=8.1,
                 conditions=None, catalog=None):
        if conditions is None:
            conditions = {}
        row = {
            'id': 'IEC-TEST', 'rule_row': rule_row, 'applicable': True,
            'location': 'Known geometry fixture', 'measurement_mm': measured, 'working_vrms': vrms,
            'operating_conditions': {
                'voltage_evidence': 'Fixture RMS reading', 'working_vpeak': vpeak,
                'peak_evidence': 'Fixture peak reading', 'material_cti': cti,
                'material_evidence': 'Fixture laminate material report', **conditions,
            },
        }
        document = {'pcbSafety': {'rows': [row]}}
        return evaluate_document(document, catalog or self.catalog)['pcbSafety']['rows'][0]

    def test_cti_boundaries(self):
        for cti, expected in [(None, None), (99, None), (100, 'IIIb'), (174, 'IIIb'),
                              (175, 'IIIa'), (399, 'IIIa'), (400, 'II'), (599, 'II'), (600, 'I')]:
            with self.subTest(cti=cti):
                self.assertEqual(group_for_cti(cti), expected)

    def test_creepage_cti_pollution_voltage_and_basic_reinforced(self):
        for rule_row, vrms, vpeak, cti, basic, reinforced in [
            (17, 250, 373, 175, 4.0, 8.0),
            (17, 250, 373, 600, 3.2, 6.4),
            (62, 250, 373, 175, 2.5, 5.0),
            (62, 250, 373, 600, 1.25, 2.5),
            (17, 400, 600, 175, 6.3, 12.6),
            (62, 400, 600, 600, 2.0, 4.0),
        ]:
            with self.subTest(rule=rule_row, vrms=vrms, cti=cti):
                result = self.evaluate(rule_row, vrms, vpeak, cti)
                self.assertEqual(result['iec_creepage_mm'], {'basic': basic, 'reinforced': reinforced})
                self.assertEqual(result['iec_reference_mm'], reinforced)
                self.assertEqual(result['effective_limit_mm'], max(result['limit'], reinforced))

    def test_clearance_uses_peak_and_reinforced_withstand_voltage(self):
        pd1 = {'pollution_degree': 1, 'pollution_evidence': 'Enclosure micro-environment fixture'}
        low = self.evaluate(16, conditions=pd1)
        high = self.evaluate(16, vrms=400, vpeak=600, conditions=pd1)
        self.assertAlmostEqual(low['iec_clearance_mm']['basic'], 0.016142857142857)
        self.assertAlmostEqual(low['iec_clearance_mm']['reinforced'], 0.05936)
        self.assertEqual(high['iec_clearance_mm'], {'basic': 0.06, 'reinforced': 0.234})
        self.assertEqual(self.evaluate(16)['iec_clearance_mm'], {'basic': 0.8, 'reinforced': 0.8})
        pd2 = self.evaluate(61, vrms=400, vpeak=600)
        self.assertEqual(pd2['iec_clearance_mm'], {'basic': 0.2, 'reinforced': 0.234})

    def test_linear_interpolation_and_appliance_profile(self):
        generic = self.evaluate(vrms=300)
        appliance = self.evaluate(vrms=300, conditions={'iec_profile': 'iec_60335_1'})
        self.assertAlmostEqual(generic['iec_creepage_mm']['basic'], 4 + 50 / 70)
        self.assertAlmostEqual(appliance['iec_creepage_mm']['basic'], 4 + 2.3 * 50 / 150)
        band = self.evaluate(vrms=700, conditions={'iec_profile': 'iec_60335_1'})
        self.assertEqual(band['iec_creepage_mm']['basic'], 10.0)
        self.assertEqual(self.evaluate(vrms=24, conditions={'iec_profile': 'iec_60335_1'})
                         ['iec_creepage_mm']['basic'], 1.9)

    def test_type_1_qualification_is_reference_only(self):
        generic = self.evaluate(conditions={
            'conformal_coating': True, 'coating_evidence': 'Purchase spec, coating present',
        })
        self.assertNotIn('coated_pd1_reference', generic['iec'])
        qualified = self.evaluate(conditions={
            'conformal_coating': True, 'coating_qualification': COATING_TYPE_1,
            'coating_evidence': 'Fixture qualification report 123 §4, actual trace pair',
        })
        self.assertEqual(qualified['iec']['coated_pd1_reference']['creepage_mm']['reinforced'], 1.12)
        self.assertEqual(qualified['iec']['uncoated_references']['PD2']['creepage_mm']['reinforced'], 5.0)
        self.assertEqual(qualified['iec']['uncoated_references']['PD3']['creepage_mm']['reinforced'], 8.0)
        self.assertEqual(qualified['effective_limit_mm'], 8)
        self.assertEqual(qualified['company_recommended_mm'], 8.3)

    def test_missing_evidence_and_invalid_conditions(self):
        invalid = [
            ('voltage_evidence', {'voltage_evidence': ''}),
            ('peak_evidence', {'peak_evidence': None}),
            ('material_evidence', {'material_evidence': 10}),
            ('pollution_evidence', {'pollution_degree': 1}),
            ('pollution_degree', {'pollution_degree': True}),
            ('coating_evidence', {'conformal_coating': True, 'coating_qualification': COATING_TYPE_1}),
            ('coating_qualification', {'coating_qualification': COATING_TYPE_1}),
        ]
        for text, conditions in invalid:
            with self.subTest(conditions=conditions), self.assertRaisesRegex(ValueError, text):
                self.evaluate(conditions=conditions)

    def test_missing_and_out_of_scope_reference(self):
        for result in [
            self.evaluate(vrms=1001),
            self.evaluate(cti=99),
            self.evaluate(cti=174, conditions={'iec_profile': 'iec_60335_1'}),
            self.evaluate(vrms=631, cti=174),
            self.evaluate(16, vpeak=1251),
        ]:
            with self.subTest(raw=result['operating_conditions']):
                self.assertIsNone(result['iec_reference_mm'])
                self.assertEqual(result['iec']['reference_status'], 'unavailable')
                self.assertEqual(result['effective_limit_mm'], result['limit'])
                self.assertEqual(result['effective_limit_basis'], 'company_j')

    def test_effective_decision_and_original_workbook_fields(self):
        legacy_catalog = deepcopy(self.catalog)
        legacy_catalog.pop('iec_references')
        row = self.evaluate(27, vrms=400, vpeak=600, measured=5)
        legacy = self.evaluate(27, vrms=400, vpeak=600, measured=5, catalog=legacy_catalog)
        for field in ('limit', 'target', 'status', 'amber', 'measured', 'comparable', 'marginAllowed'):
            self.assertEqual(row[field], legacy[field])
        self.assertEqual(row['status'], 'OK')
        self.assertEqual(row['effective_limit_mm'], 6.3)
        self.assertEqual(row['effective_status'], 'NG')
        self.assertIn('综合判定 NG', row['note'])
        self.assertNotIn('effective_limit_mm', legacy)

    def test_rows_without_operating_conditions_remain_unchanged(self):
        legacy_catalog = deepcopy(self.catalog)
        legacy_catalog.pop('iec_references')
        document = {'pcbSafety': {'rows': [{
            'id': 'LEGACY', 'rule_row': 17, 'applicable': True, 'working_vrms': 250,
            'location': 'Legacy', 'measurement_mm': 8.1,
        }]}}
        self.assertEqual(evaluate_document(document, self.catalog), evaluate_document(document, legacy_catalog))


if __name__ == '__main__':
    unittest.main()
