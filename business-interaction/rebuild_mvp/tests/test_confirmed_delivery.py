from fractions import Fraction
from unittest import TestCase

from rebuild_mvp.confirmed_delivery import confirmed_items, confirmed_pieces, project, weights
from rebuild_mvp.ip_fields import propose_ip
from rebuild_mvp.service import MvpError
from rebuild_mvp.xlsxio import HEADERS


def confirmed_book():
    product = {'A': 'AA01', 'B': '日本', 'C': '0123456789012', 'D': '0123456789012',
               'F': '心理测量者 amnibus 徽章套组', 'G': '款式9', 'J': '缶バッジ',
               'K': '1', 'L': '100', 'M': '100', 'N': '徽章', 'O': '马口铁',
               'P': 'amnibus', 'Q': 'YD-1', 'T': '不要导出的备注', 'U': '1', 'V': '5',
               'W': '否', 'AA': '心理测量者'}
    return {'sheets': [
        {'rows': [{'row': 1, 'values': {**dict(zip('ABCDEFGHIJKLMNOPQRSTUVWX', HEADERS)), 'AA': 'IP'}},
                  {'row': 2, 'values': product, 'types': {'AA': 'inlineStr'}},
                  {'row': 3, 'values': dict(product), 'types': {'AA': 'inlineStr'}},
                  {'row': 4, 'values': {'M': '200'}}]},
        {'rows': [{'row': 1, 'values': {}},
                  {'row': 2, 'values': {'A': 'AA01', 'B': '5.5', 'C': '1', 'D': '5.5'},
                   'formulas': {}}]}]}


class ConfirmedDeliveryTests(TestCase):
    def test_review_only_requests_quantity_if_delivery_lacks_a_basis(self):
        self.assertEqual(confirmed_pieces({'K': '80', 'U': '80', 'V': '17'}), 1360)
        self.assertEqual(confirmed_pieces({'K': '7', 'V': '1'}), 7)
        self.assertEqual(confirmed_pieces({'X': '10'}), 10)
        self.assertIsNone(confirmed_pieces({'K': '80', 'V': '17'}))
        self.assertIsNone(confirmed_pieces({'U': '80', 'V': '17', 'X': '80'}))

    def test_final_fields_and_once_per_carton(self):
        book = confirmed_book()
        items, target = confirmed_items(book)
        matrix, formulas, caches, rows, tail, gaps, _, audit = project(
            book, items, target, [], [{'label': '徽章', 'rate': Fraction(0)}],
            Fraction('0.13'))
        self.assertEqual(len(matrix[0]), 20)
        self.assertEqual(matrix[0][13], '每盒原数量')
        self.assertTrue(all(len(row) == 20 and row[19] is None for row in matrix))
        self.assertEqual(matrix[1][14:18], [0, 13, 0, 13])
        self.assertEqual(caches['K4'], 200)
        first, second = (row['values'] for row in rows)
        self.assertEqual((first['C'], first['I'], first['H'], first['E'], first['P']),
                         ('心理测量者徽章', '心理测量者徽章', 'amnibus', 1, 100))
        self.assertEqual((first['Q'], first['R'], first['S']), (1, 5.5, 5.5))
        self.assertFalse(set(first) & set('LNOTUVWXYZ'))
        self.assertFalse(set(second) & {'Q', 'R', 'S'})
        self.assertEqual(audit['shipment_unique_cartons'], 1)
        self.assertEqual(tail['status'], 'aligned')
        self.assertFalse(gaps)

    def test_excel_weight_residue_does_not_change_gram_precision_export(self):
        book = confirmed_book()
        items, _ = confirmed_items(book)
        row = book['sheets'][1]['rows'][1]
        row['values'].update(A='AA01-07', B='8.8', C='7', D='61.600000000000009')
        row['formulas']['D'] = 'B2*C2'
        items[0]['values']['A'] = items[1]['values']['A'] = 'AA01-07'
        result, audit = weights(book, items)
        self.assertEqual(result[2]['S'], Fraction('61.6'))
        self.assertFalse(audit['conflicting_cartons'])
        row['values'].update(A='AA01', B='4.7569999999999997', C='1', D='4.7569999999999997')
        items[0]['values']['A'] = items[1]['values']['A'] = 'AA01'
        result, audit = weights(book, items)
        self.assertEqual(result[2]['R'], Fraction('4.757'))
        row['values']['D'] = '4.758'
        self.assertEqual(weights(book, items)[1]['conflicting_cartons'], ['AA1'])

    def test_customs_uses_confirmed_aa_without_fallback(self):
        book = confirmed_book()
        items, target = confirmed_items(book)
        items[0]['values'].update(C='4570194459930', F='Bushiroad 武士道 PalVerse 第二弹',
                                  J='PalVerse 刀剣乱舞ONLINE vol.2', P='Bushiroad Creative',
                                  AA='刀剑乱舞')
        items[1]['values'].pop('AA')
        matrix, _, _, rows, _, gaps, *_ = project(
            book, items, target, [], [], Fraction('0.13'))
        self.assertEqual(rows[0]['values']['I'], '刀剑乱舞徽章')
        self.assertEqual(rows[0]['values']['C'], '刀剑乱舞徽章')
        self.assertEqual(rows[0]['values']['H'], 'Bushiroad Creative')
        self.assertFalse({'C', 'I'} & rows[1]['values'].keys())
        self.assertEqual(matrix[1][14:18], [None] * 4)
        self.assertEqual({row['field'] for row in gaps}, {'关税率', 'IP＋品类'})

    def test_ip_prefill_uses_explicit_series_even_after_brand(self):
        self.assertEqual(propose_ip('Bushiroad 武士道 PalVerse 刀剑乱舞 第二弹',
                                   'PalVerse 刀剣乱舞ONLINE vol.2',
                                   'Bushiroad Creative'), '刀剑乱舞')
        self.assertEqual(propose_ip('武士道 徽章', '', 'Bushiroad Creative'), '')
        self.assertEqual(propose_ip('HZW 2026 立牌', '', '其他'), 'HZW 2026')

    def test_unresolved_ip_and_product_line_are_not_customs_names(self):
        for value in ('待核', 'PalVerse'):
            with self.subTest(value=value):
                book = confirmed_book()
                items, target = confirmed_items(book)
                items[0]['values']['AA'] = value
                _, _, _, rows, _, gaps, *_ = project(book, items, target, [], [], Fraction(0))
                self.assertFalse({'C', 'I'} & rows[0]['values'].keys())
                self.assertTrue(any(gap['reason'] == 'AA缺有效确认IP' for gap in gaps))

    def test_legacy_sheet_without_aa_is_not_a_confirmed_ip_source(self):
        book = confirmed_book()
        book['sheets'][0]['rows'][0]['values'].pop('AA')
        with self.assertRaisesRegex(MvpError, '缺AA'):
            confirmed_items(book)

    def test_conflicting_pieces_and_invoice_rejected(self):
        book = confirmed_book()
        rows, target = confirmed_items(book)
        rows[0]['values']['X'] = '27'
        with self.assertRaisesRegex(MvpError, '确认件数'):
            project(book, rows, target, [], [], Fraction(0))
        rows[0]['values']['L'] = '99'
        with self.assertRaisesRegex(MvpError, '卸价'):
            confirmed_items(book)
