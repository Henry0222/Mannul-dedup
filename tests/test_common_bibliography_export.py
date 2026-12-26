from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from wos_filter.address_fields import raw_field_groups
from wos_filter.basic_export import export_basic_records
from wos_filter.models import WosRecord
from wos_filter.plain_merge import merge_files_without_changes
from wos_filter.wos import build_citespace_text, build_vosviewer_text, deduplicate, parse_wos_file


def sample_record() -> WosRecord:
    return WosRecord({
        'PT': ['J'], 'TI': ['A multi-country study'], 'PY': ['2026'],
        'UT': ['WOS:COMMON1'], 'DI': ['10.1000/common'], 'EP': ['18'],
        'C1': ['[Li, A; Wang, B] Alpha University, Beijing, China.;',
               'Beta University, Stockholm, Sweden.;',
               'Gamma University, New York, NY United States.'],
        'C3': ['Alpha University; Beta University; Gamma University'],
    }, '', 'source.txt', 1)


def c1_rows(text: str) -> list[str]:
    return [value for group in raw_field_groups(text, 'C1') for value in group]


class CommonBibliographyExportTests(unittest.TestCase):
    expected = ['[Li, A; Wang, B] Alpha University, Beijing, China.',
                'Beta University, Stockholm, Sweden.',
                'Gamma University, New York, NY, United States.']

    def test_default_txt_and_vos_target_both_emit_native_country_rows(self):
        record = sample_record()
        before = copy.deepcopy(record)
        for target in ('interchange', 'vosviewer'):
            with self.subTest(target=target):
                text = build_citespace_text('', [record], target=target)
                self.assertEqual(c1_rows(text), self.expected)
                self.assertNotIn('.;', text)
                self.assertNotIn('NY United States', text)
        self.assertEqual(record, before)

    def test_default_saved_txt_is_identical_to_vos_bibliography(self):
        record = sample_record()
        with tempfile.TemporaryDirectory() as directory:
            output = export_basic_records(Path(directory) / 'download.txt', [record], '')
            self.assertEqual(output.read_text(encoding='utf-8'), build_vosviewer_text('', [record]))

    def test_multidatabase_plain_merge_cannot_bypass_country_normalization(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            wos = folder / 'wos.txt'
            csv = folder / 'scopus.csv'
            wos.write_text('FN Clarivate Web of Science\nVR 1.0\nPT J\nTI WoS study\n'
                           'PY 2026\nUT WOS:MERGE\nDI 10.1000/wos\n'
                           'C1 Alpha University, Beijing, China.;\n'
                           '   Beta University, Stockholm, Sweden.\nER\nEF\n', encoding='utf-8')
            csv.write_text('Title,Authors,Year,Affiliations,DOI\n'
                           'Scopus study,Smith A,2026,"Department of Medicine, Gamma University, New York, NY United States; Delta University, Rome, Italy",10.1000/scopus\n',
                           encoding='utf-8')
            original = (wos.read_bytes(), csv.read_bytes())
            result = merge_files_without_changes([str(wos), str(csv)], folder / 'merged.txt')
            text = result.destination.read_text(encoding='utf-8')
            self.assertEqual(result.records, 2)
            self.assertNotIn('.;', text)
            self.assertIn('New York, NY, United States.', text)
            self.assertEqual(len(parse_wos_file(result.destination).records), 2)
            self.assertEqual((wos.read_bytes(), csv.read_bytes()), original)

    def test_deduplication_then_default_export_keeps_country_rows_and_scalar_fields(self):
        record = sample_record()
        other = copy.deepcopy(record)
        other.source_file = 'scopus.txt'
        other.source_kind = 'scopus'
        retained, _ = deduplicate([record, other])
        text = build_citespace_text('', retained)
        self.assertEqual(len(retained), 1)
        self.assertEqual(c1_rows(text), self.expected)
        self.assertEqual(text.count('\nDI '), 1)
        self.assertEqual(text.count('\nEP '), 1)

    def test_bibliometrix_isi2df_period_split_keeps_all_country_boundaries(self):
        # Cached upstream isi2df.R removes author brackets, flattens physical
        # C1 rows, and substitutes each period with '.;'. Native period-ended
        # addresses already supply the boundaries that this importer needs.
        import re
        text = build_citespace_text('', [sample_record()])
        flattened = re.sub(r'\[.*?\]', '', ' '.join(c1_rows(text)))
        imported = flattened.replace('.', '.;')
        addresses = [part.strip() for part in imported.split(';') if part.strip()]
        self.assertEqual([part.rsplit(',', 1)[-1].strip(' .') for part in addresses],
                         ['China', 'Sweden', 'United States'])


if __name__ == '__main__':
    unittest.main()
