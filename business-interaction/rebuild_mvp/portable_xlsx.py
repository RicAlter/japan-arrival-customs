"""Write the staging cells with the wheel pinned by the frozen release."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def write_matrix(path, name, matrix, *, formulas=None, caches=None, fills=None, merges=(), freeze_header=False):
    wheel = Path(__file__).with_name('vendor') / 'xlsxwriter.whl'
    if not wheel.is_file():
        raise ValueError('冻结包缺少表格组件')
    if str(wheel) not in sys.path:
        sys.path.insert(0, str(wheel))
    from xlsxwriter import Workbook
    from xlsxwriter.utility import xl_rowcol_to_cell

    formulas = formulas or {}
    caches = caches or {}
    fills = fills or {}
    with Workbook(str(path), {'strings_to_formulas': False, 'strings_to_urls': False}) as book:
        sheet = book.add_worksheet(name)
        blank = book.add_format()
        if freeze_header:
            sheet.freeze_panes(1, 0)
            sheet.hide_gridlines(2)
        for area in merges:
            if sheet.merge_range(area, '', blank):
                raise ValueError(f'无法保存 Excel 合并范围 {area}')
        colors = {color: book.add_format({'bg_color': color}) for color in set(fills.values())}
        for row, values in enumerate(matrix):
            for col, value in enumerate(values):
                cell = xl_rowcol_to_cell(row, col)
                fmt = colors.get(fills.get(cell), blank)
                if cell in formulas:
                    cache = caches.get(cell, value)
                    written = sheet.write_formula(row, col, formulas[cell], fmt, '' if cache is None else cache)
                elif value is None or value == '':
                    written = sheet.write_blank(row, col, None, fmt)
                elif isinstance(value, str):
                    written = sheet.write_string(row, col, value, fmt)
                else:
                    written = sheet.write(row, col, value, fmt)
                if written:
                    raise ValueError(f'无法保存 Excel 单元格 {cell}')


def preflight():
    from .xlsxio import read_book

    with TemporaryDirectory(prefix='arrival-xlsx-') as folder:
        path = Path(folder) / '表格预检.xlsx'
        write_matrix(path, '表格预检', [['00123', 2, 4]], formulas={'C1': 'B1*2'})
        row = read_book(path)['sheets'][0]['rows'][0]
        if row['values'] != {'A': '00123', 'B': '2', 'C': '4'} or row['formulas'] != {'C': 'B1*2'}:
            raise ValueError('生成的工作簿未通过读回核对')
    return {'status': 'ready', 'spreadsheet_renderer': 'xlsxwriter'}
