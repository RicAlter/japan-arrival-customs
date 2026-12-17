"""Read the SCC invoice, packing order and carton register independently."""
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
import re
import shutil

from .xlsxio import ALIASES, HEADERS, WorkbookError, _norm, col_letter, col_number, detect_header, read_book


SCC_ID = re.compile(r'(?<![A-Za-z0-9])(20[0-9]{2})\s*SCC-([0-9]{4})(?![0-9])', re.I)
LABELS = {
    **ALIASES,
    'carton': ['NO. OF PKGS'],
    'ja': ['FULL DESCRIPTION OF GOODS'],
    'qty': ['QTY. (PCS)'],
    'jpy_price': ['UNIT VALUE (EX-WORK)JPY'],
    'amount': ['TOTAL VALUE JPY'],
    'code': ['jancode'],
}
REQUIRED = {'carton', 'origin', 'ja', 'qty', 'jpy_price', 'amount', 'code'}
REVIEW_INPUTS = dict(zip(
    ('E', 'F', 'G', 'H', 'N', 'O', 'P', 'Q', 'R', 'S', 'T', 'U', 'V', 'W', 'X'),
    (HEADERS[i - 1] for i in (5, 6, 7, 8, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24)),
))
REVIEW_INPUTS['AA'] = 'IP'


def batch_ids(clues):
    return {f'{year}SCC-{number}' for clue in clues for year, number in SCC_ID.findall(clue)}


def structure(book):
    tabs = {s['name'].strip().casefold(): s for s in book['sheets']}
    if not {'invoice', 'packing'} <= tabs.keys():
        return None
    packing, invoice = tabs['packing'], tabs['invoice']
    header, mapping = detect_header(packing['rows'][:100], LABELS, REQUIRED)
    invoice_header, invoice_mapping = detect_header(invoice['rows'][:100], LABELS, REQUIRED)
    weights = [s for s in book['sheets'] if '重さ' in s['name'] or 'weight' in s['name'].casefold()]
    if len(weights) != 1:
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', 'SCC 原件须能唯一识别重量页。')
    headings = next(row['values'] for row in packing['rows'] if row['row'] == header)
    # The compact SCC packing form has a category beside its seven registered
    # inputs. Its adjacent allocation marker is separate.
    compact = {'carton': 'A', 'origin': 'B', 'ja': 'C', 'qty': 'D', 'jpy_price': 'E', 'amount': 'F', 'code': 'G'}
    if mapping == compact and not headings.get('H'):
        mapping['category'] = 'H'
    clues = [value for sheet in (invoice, packing) for row in sheet['rows']
             if row['row'] <= 7 for value in row['values'].values()]
    ids = batch_ids(clues)
    if len(ids) != 1:
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', 'SCC 发票和装箱页须有一致的报单编号。')
    return {'batch_id': next(iter(ids)), 'packing': packing, 'invoice': invoice, 'weight': weights[0],
            'header': header, 'mapping': mapping, 'invoice_header': invoice_header, 'invoice_mapping': invoice_mapping}


def line_rows(sheet, header, mapping):
    footer = [r for r in sheet['rows'] if r['row'] > header and
              any(_norm(value) == 'totalinvoicevalue' for value in r['values'].values())]
    if len(footer) != 1:
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', f'SCC {sheet["name"]} 无法唯一定位货单合计。')
    rows = [r for r in sheet['rows'] if header < r['row'] < footer[0]['row']
            and (r['values'].get(mapping['code']) or r['values'].get(mapping['qty']))]
    return rows, footer[0]


def fractions(*values):
    try:
        return tuple(Fraction(value) for value in values)
    except (ValueError, ZeroDivisionError):
        return ()


def line_totals(rows, mapping, footer):
    totals = defaultdict(lambda: [0, 0])
    invalid = []
    qty, amount = 0, 0
    for row in rows:
        values = row['values']
        code, units, price, cost = (values.get(mapping[key], '') for key in ('code', 'qty', 'jpy_price', 'amount'))
        parsed = fractions(units, price, cost)
        if not parsed or not code or not values.get(mapping['ja']):
            invalid.append(row['row'])
            continue
        q, p, a = parsed
        qty += q
        amount += a
        if q <= 0 or p < 0 or a != q * p:
            invalid.append(row['row'])
        totals[code, p][0] += q
        totals[code, p][1] += a
    return totals, qty, amount, invalid, fractions(footer['values'].get(mapping['amount'], ''))


def carton_numbers(value):
    match = re.fullmatch(r'\s*([1-9][0-9]{0,3})(?:\s*[-－〜～]\s*([1-9][0-9]{0,3}))?\s*', value)
    if not match:
        return set()
    start, end = int(match[1]), int(match[2] or match[1])
    return set(range(start, end + 1))


def carton_totals(weight, packing, carton_col):
    expected = set()
    invalid = []
    total_weight = 0
    # SCC weight positions are validated independently from the line columns.
    headings = weight['rows'][0]['values']
    if [headings.get(c) for c in 'ABCD'] != ['箱番', '重さ', 'カートン個数', '合計重量（KGS)']:
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', 'SCC 重量页缺少可识别的箱号、单箱重量、箱数和总重量。')
    weight_rows = []
    for row in weight['rows'][1:]:
        values = row['values']
        if carton_numbers(values.get('A', '')):
            weight_rows.append(row)
        elif not values.get('A') and len(values) > 1 and fractions(values.get('C', ''), values.get('D', '')):
            footer = fractions(values['C'], values['D'])
            break
    else:
        footer = ()
    for row in weight_rows:
        values = row['values']
        cartons = carton_numbers(values['A'])
        numbers = fractions(*(values.get(c, '') for c in 'BCD'))
        if (not numbers or len(cartons) != numbers[1] or cartons & expected or numbers[0] <= 0
                or abs(numbers[0] * numbers[1] - numbers[2]) > Fraction(1, 1000)):
            invalid.append(row['row'])
        if numbers:
            total_weight += numbers[2]
        expected.update(cartons)
    groups = [carton_numbers(row['values'].get(carton_col, '')) for row in packing]
    used = set().union(*groups)
    checked = (bool(footer) and not invalid and bool(expected) and used == expected
               and all(groups) and footer[0] == len(expected) and abs(footer[1] - total_weight) <= Fraction(1, 1000))
    return len(expected), round(float(total_weight), 3), bool(checked)


def reconcile(info):
    packing, packing_total = line_rows(info['packing'], info['header'], info['mapping'])
    invoice, invoice_total = line_rows(info['invoice'], info['invoice_header'], info['invoice_mapping'])
    a, aq, av, bad_packing, a_total = line_totals(packing, info['mapping'], packing_total)
    b, bq, bv, bad_invoice, b_total = line_totals(invoice, info['invoice_mapping'], invoice_total)
    difference = sum(a.get(key) != b.get(key) for key in a.keys() | b.keys())
    cartons, kg, checked = carton_totals(info['weight'], packing, info['mapping']['carton'])
    code = info['mapping']['code']
    description = info['mapping']['ja']
    parents = [row['row'] for row in packing if
               not row['values'].get(code, '').isdigit() and
               re.search(r'SET\s*[x×＊*]\s*\d+', row['values'].get(description, ''), re.I)]
    return packing, {
        'batch_id': info['batch_id'], 'packing_rows': len(packing), 'invoice_rows': len(invoice),
        'packing_quantity': str(aq), 'invoice_quantity': str(bq),
        'packing_jpy': str(av), 'invoice_jpy': str(bv), 'cartons': cartons, 'kg': kg,
        'invoice_matches': bool(not difference and not bad_packing and not bad_invoice
                                and a_total == b_total == (av,) and aq == bq and av == bv),
        'cartons_match': checked, 'invoice_group_differences': difference,
        'invalid_packing_rows': bad_packing, 'invalid_invoice_rows': bad_invoice,
        'possible_purchase_parent_rows': parents,
    }


def preview(request):
    from .ip_fields import row_ip
    from .portable_xlsx import write_matrix
    from .review_return import overlay

    view = request['view']
    output = Path(request['output'])
    if output.exists():
        raise WorkbookError('TASK_CONFLICT', '预览必须另存新文件。')
    fields = [*HEADERS, None, None, 'IP']
    matrix = [fields]
    summary = {'preview': view, 'rows': 0}
    if view != 'headers':
        book = read_book(request['input'])
        info = structure(book)
        if info is None:
            raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', '这份文件未识别为 SCC 发票及装箱原表。')
        lines, reconciliation = reconcile(info)
        summary['scc'] = reconciliation
        if view == 'append':
            rows = info['packing']['rows']
            last = max(col_number(c) for row in rows for c in set(row['values']) | set(row['formulas']))
            existing = next(r['values'] for r in rows if r['row'] == info['header'])
            append = (label for col, label in REVIEW_INPUTS.items()
                      if label not in existing.values() and (col != 'N' or 'category' not in info['mapping']))
            changes = {f'{col_letter(n)}{info["header"]}': label for n, label in enumerate(append, last + 1)}
            if 'category' in info['mapping'] and not existing.get(info['mapping']['category']):
                changes[f'{info["mapping"]["category"]}{info["header"]}'] = '品类'
            if changes:
                overlay(book['path'], output, info['packing']['name'], changes)
            else:
                shutil.copyfile(book['path'], output)
            return {'status': 'completed', 'business_files': [str(output)], 'summary': summary}
        if view != 'example' or not lines:
            raise WorkbookError('INPUT_INVALID', '预览需要原件中的一行商品。')
        first = lines[0]['values']
        raw = {key: first.get(column, '') for key, column in info['mapping'].items()}
        example = [None] * len(fields)
        for position, key in ((0, 'carton'), (1, 'origin'), (2, 'code'), (9, 'ja'), (10, 'qty'), (13, 'category')):
            example[position] = raw.get(key, '')
        example[3] = raw['code']
        parsed = fractions(raw['qty'])
        if parsed and parsed[0].denominator == 1:
            example[10] = int(parsed[0])
        example[26] = row_ip({}, raw['ja'], ())
        matrix.append(example)
        summary.update(rows=1, source_row=lines[0]['row'],
                       source_invoice_unit_jpy=raw['jpy_price'], source_invoice_amount_jpy=raw['amount'])
    write_matrix(output, '确认表预览', matrix, freeze_header=True)
    return {'status': 'completed', 'business_files': [str(output)], 'summary': summary}


def row_key(values, mapping):
    key = tuple(values.get(mapping.get(field), '').strip() for field in ('carton', 'code', 'ja', 'qty'))
    units = fractions(key[-1])
    if (not all(key) or not units or units[0] <= 0 or not carton_numbers(key[0])
            or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z_.\-/]*', key[1])):
        return None
    return (*key[:-1], units[0])


def supplement(request):
    from .review_return import overlay

    upload = read_book(request['input'])
    workcopy = read_book(request['workcopy'])['sheets'][0]
    original = structure(upload)
    clues = [Path(upload['path']).stem]
    if original:
        clues.append(original['batch_id'])
    if batch_ids(clues) - {request['batch_id']}:
        raise WorkbookError('TASK_CONFLICT', '补充资料属于其他 SCC 批次。')
    reference = defaultdict(list)
    identity_fields = {'carton': 'A', 'code': 'C', 'ja': 'J', 'qty': 'K'}
    for row in workcopy['rows'][1:]:
        if key := row_key(row['values'], identity_fields):
            reference[key].append(row)
    protected = set(request['protected_cells'])
    updates = defaultdict(list)
    pending = []
    aliases = {field: [*ALIASES[field], *LABELS[field]] for field in identity_fields}
    aliases['ja'].append('日文品名')
    if original:
        packing = original['packing']
        inputs = [(packing, original['header'], original['mapping'])]
        ignored = {s['name'] for s in (packing, original['invoice'], original['weight'])}
        _, packing_footer = line_rows(packing, original['header'], original['mapping'])
    else:
        inputs, ignored = [], set()
    for sheet in upload['sheets']:
        if sheet['name'] in ignored:
            continue
        try:
            n, mapping = detect_header(sheet['rows'][:100], aliases, set(identity_fields))
        except WorkbookError:
            pending.append({'sheet': sheet['name'], 'reason': '未取得可唯一映射的箱号、编码、日文品名和数量'})
        else:
            inputs.append((sheet, n, mapping))
    for sheet, n, mapping in inputs:
        headings = next(row['values'] for row in sheet['rows'] if row['row'] == n)
        input_columns = {}
        for col, label in REVIEW_INPUTS.items():
            matches = [c for c, heading in headings.items() if _norm(heading) == _norm(label)]
            if len(matches) == 1:
                input_columns[col] = matches[0]
            elif matches:
                pending.append({'sheet': sheet['name'], 'column': label, 'reason': '补充栏目有重名'})
        for row in sheet['rows']:
            if row['row'] <= n:
                continue
            values = row['values']
            fields = {col: c for col, c in input_columns.items() if values.get(c) or c in row['formulas']}
            key = row_key(values, mapping)
            if original and sheet is packing and row['row'] >= packing_footer['row'] and key is None:
                # The compact form reuses its unlabelled category column for
                # the date/value ledger after the invoice total.
                fields.pop('N', None)
            if not fields and (key is None or key in reference):
                continue
            scope = {'sheet': sheet['name'], 'row': row['row']}
            matches = reference.get(key, ())
            if len(matches) != 1:
                pending.append({**scope, 'reason': '新增明细或无法唯一匹配，原始汇总保留，待核明细归属和计价'})
                continue
            target = matches[0]
            for col, source_col in fields.items():
                address = col + str(target['row'])
                current = target['values'].get(col, '')
                if current == values.get(source_col) and source_col not in row['formulas']:
                    continue
                if address in protected or current or col in target['formulas'] or source_col in row['formulas']:
                    pending.append({**scope, 'cell': address, 'reason': '已有值、人工清空或公式需核对'})
                    continue
                updates[address].append((values[source_col], {**scope, 'column': source_col}))
    changes, evidence = {}, {}
    for address, options in updates.items():
        values = {value for value, _ in options}
        if len(values) != 1:
            pending.append({'cell': address, 'reason': '补充资料对同一字段给出多个值'})
            continue
        changes[address] = next(iter(values))
        evidence[address] = [source for _, source in options]
    if changes:
        overlay(request['workcopy'], Path(request['output']), workcopy['name'], changes)
    return {'status': 'partial' if pending else 'completed', 'business_files': [], 'issues': pending,
            'summary': {'updated_cells': len(changes), 'pending': pending, 'source_cells': evidence}}
