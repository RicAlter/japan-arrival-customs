from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from rebuild_mvp import scc_input
from rebuild_mvp.xlsxio import extract_batch, read_book


class SccInputTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_packing_order_and_invoice_independently_reconcile(self):
        input_file = self.root / 'arrival.xlsx'
        headings = ['NO. OF\nPKGS', 'ORIGIN', 'FULL DESCRIPTION OF GOODS', 'QTY. (PCS)',
                    'UNIT VALUE (EX-WORK)JPY', 'TOTAL VALUE\nJPY', 'jancode']
        book = Workbook()
        invoice = book.active
        invoice.title = 'invoice'
        invoice.append(['2026 SCC-1101'])
        invoice.append(headings)
        invoice.append([None, None, '商品', 3, 20, 60, '00123'])
        invoice.append([None, None, '代購SETx18', 1, 99, 99, 'P08'])
        invoice.append([None, None, None, None, 'TOTAL INVOICE VALUE', 159])
        packing = book.create_sheet('packing')
        packing.append(['2026 SCC-1101'])
        packing.append(headings)
        packing.append(['1-2', 'China', '商品', 2, 20, 40, '00123', '收藏卡片', 'A'])
        packing.append(['1-2', 'Japan', '代購SETx18', 1, 99, 99, 'P08', '填充玩具', 'B'])
        packing.append(['3', 'China', '商品', 1, 20, 20, '00123', '收藏卡片', 'A'])
        packing.append([None, None, None, None, 'TOTAL INVOICE VALUE', 159])
        weights = book.create_sheet('重さとサイズ1')
        weights.append(['箱番', '重さ', 'カートン個数', '合計重量（KGS)'])
        weights.append(['1-2', 5, 2, 10])
        weights.append(['3', 4, 1, 4])
        weights.append([None, '合計', 3, 14])
        book.save(input_file)
        batch = extract_batch(input_file)
        self.assertEqual([row['raw']['code'] for row in batch['rows']], ['00123', 'P08', '00123'])
        self.assertEqual(batch['rows'][0]['raw']['category'], '收藏卡片')
        summary = batch['metadata']['scc']
        self.assertTrue(summary['invoice_matches'])
        self.assertTrue(summary['cartons_match'])
        self.assertEqual(summary['possible_purchase_parent_rows'], [4])
        self.assertTrue(batch['metadata']['wholesale_pending'])

    def test_separate_supplement_fills_only_unique_empty_fields_and_keeps_new_rows_pending(self):
        workcopy = self.root / 'workcopy.xlsx'
        workbook = Workbook()
        header = [*scc_input.HEADERS, None, None, 'IP']
        row = [None] * 27
        for col, value in ((0, '1-2'), (2, '00123'), (9, '商品'), (10, 2), (13, '已确认品类')):
            row[col] = value
        workbook.active.append(header)
        workbook.active.append(row)
        workbook.save(workcopy)
        upload = self.root / 'supplement.xlsx'
        workbook = Workbook()
        workbook.active.append(['箱号', '商品编码', '日文品名', '数量', '规格', '商品名称', '品类'])
        workbook.active.append(['1-2', '00123', '商品', 2, '整盒', '保留人工清空', '不同品类'])
        workbook.active.append(['1-2', 'P09', '新追加代购明细', 1, '单件', '新商品', '玩具'])
        workbook.active.append(['银行资料', '另注', '参考数字', 123456])
        workbook.save(upload)
        output = self.root / 'accepted.xlsx'
        result = scc_input.supplement({'input': str(upload), 'workcopy': str(workcopy), 'output': str(output),
                                       'protected_cells': ['F2'], 'batch_id': '2026SCC-1101'})
        self.assertEqual(result['summary']['updated_cells'], 1)
        self.assertEqual(len(result['issues']), 3)
        values = read_book(output)['sheets'][0]['rows'][1]['values']
        self.assertEqual(values, {'A': '1-2', 'C': '00123', 'G': '整盒', 'J': '商品', 'K': '2', 'N': '已确认品类'})
