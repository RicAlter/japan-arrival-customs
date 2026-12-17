"""Generate the two accepted layouts directly from one confirmed operator workbook."""
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import subprocess
import xml.etree.ElementTree as ET
import zipfile

from .confirmed_pair_math import integer, round0
from .confirmed_return_pair import weights
from .historical_math import exact_tail, select_rate
from .historical_pair import excel, merge, tax_sources, widths
from .image_removal import without_images
from .ip_fields import IP_COLUMN, IP_HEADER, valid_ip
from .projection_export import export_customs
from .quantity_math import number
from .service import HERE, MvpError, code_version, digest, load_json, save_json, writer
from .storage import identity
from .xlsxio import HEADERS, Q, WorkbookError, _merge_styles, extract_batch, read_book, sheet_info

MODE = 'confirmed_delivery'
SCHEMA = 'arrival-confirmed-delivery/1'
REQUIRED = {'batch_id', 'confirmed_source', 'operator_confirmed', 'tax_history',
            'tax_catalogue', 'vat_rate', 'internal_template', 'renderer'}
REFERENCES = ('confirmed_source', 'tax_history', 'tax_catalogue', 'internal_template')
OPTIONAL = {'allow_missing_ip_column', 'wholesale_evidence'}
INTERNAL_HEADERS = ['CartonNo.', 'Origin', 'ProductCode(JANCode)', 'JC', '商品名称',
                    '规格', 'DescriptionofGoods', '盒装数', 'Qty', 'UnitPrice(日本JPY)',
                    'Subtotal', '品类', '材质', '每盒原数量', '关税率', '增值税',
                    '关税', '盒装合计税金（日元', 'YD编码', None]


def check_inputs(config, root):
    batch = config['batch_id']
    if not isinstance(config.get('allow_missing_ip_column', False), bool):
        raise MvpError('CONFIG_INVALID', '历史确认表布局选项须为布尔值')
    if (config['operator_confirmed'] is not True or not isinstance(batch, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', batch)):
        raise MvpError('CONFIG_INVALID', '需要有效批次号和已确认运营回传')
    references = {key: config[key] for key in REFERENCES}
    if 'wholesale_evidence' in config:
        evidence = config['wholesale_evidence']
        if not isinstance(evidence, dict) or evidence.keys() != {'arrival', 'invoice'}:
            raise MvpError('CONFIG_INVALID', '补卸价须同时绑定原始到货与本批货单')
        references.update(evidence)
    for key, ref in references.items():
        if not isinstance(ref, dict) or not {'path', 'sha256'} <= ref.keys():
            raise MvpError('CONFIG_INVALID', '缺少来源路径或摘要：' + key)
        path = Path(ref['path']).resolve()
        if path.is_relative_to(root) or path.with_name('~$' + path.name).exists():
            raise MvpError('TASK_CONFLICT', '来源位于输出目录或正在编辑：' + key)
        if not path.is_file() or digest(path) != ref['sha256']:
            raise MvpError('SOURCE_CHANGED', '来源摘要不符：' + key)
    try:
        vat = Fraction(config['vat_rate'])
    except (ValueError, TypeError, ZeroDivisionError) as exc:
        raise MvpError('CONFIG_INVALID', '参考增值税率无效') from exc
    if not 0 <= vat <= 1:
        raise MvpError('CONFIG_INVALID', '参考增值税率不在有效范围')
    return vat


def apply_wholesale_evidence(book, evidence):
    """Supply the actual JPY amounts only to calculation, without revising the operator file."""
    if len(book['sheets']) != 2 or not book['sheets'][0]['rows']:
        raise MvpError('SOURCE_CHANGED', '当前运营确认表缺明细页或重量页')
    source = extract_batch(evidence['arrival']['path'])
    try:
        invoice = extract_batch(evidence['invoice']['path'], discover_wholesale=True)
    except (WorkbookError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise MvpError('WHOLESALE_SOURCE_INVALID', '补传货单的实际卸价、逐行金额或总额无法核验：' + str(exc)) from exc

    def shipment_key(carton, code, description, qty):
        return carton, code, description, number(qty)

    def raw_key(row):
        v = row['raw']
        return shipment_key(v['carton'], v['code'], v['ja'], v['qty'])

    if Counter(map(raw_key, source['rows'])) != Counter(map(raw_key, invoice['rows'])):
        raise MvpError('WHOLESALE_BATCH_CONFLICT', '补传货单的箱号、商品、日文品名或数量与原批次不完全对应')
    prices = {}
    for row in invoice['rows']:
        key = raw_key(row)
        actual = row['raw']['jpy_price'], row['raw']['amount']
        if key in prices and tuple(map(number, prices[key])) != tuple(map(number, actual)):
            raise MvpError('WHOLESALE_BATCH_CONFLICT', '同一出荷标识有不同卸价，无法唯一对应原行')
        prices[key] = actual

    main, weight = book['sheets']
    header, *rows = main['rows']
    by_row = {row['row']: row for row in rows}
    offset = 1 - source['metadata']['header_row']
    items = []
    for source_row in source['rows']:
        row = by_row.get(source_row['source_row'] + offset)
        v = row['values'] if row else {}
        key = shipment_key(*(v.get(col, '') for col in 'ACJK'))
        if key != raw_key(source_row):
            raise MvpError('SOURCE_CHANGED', '运营确认表与固定原件的出荷行不一致')
        if any(v.get(col) or col in row['formulas'] for col in 'LM'):
            raise MvpError('SOURCE_CHANGED', '补卸价仅适用于预留为空的卸价和金额字段')
        price, amount = prices[key]
        items.append({**row, 'values': {**v, 'L': price, 'M': amount}})
    footer = len(items) + 2
    total = sum(number(row['values']['M']) for row in items)
    note = {'arrival': evidence['arrival'], 'invoice': evidence['invoice'], 'currency': 'JPY',
            'rows': len(items), 'amount_jpy': int(total),
            'invoice_columns': {key: invoice['metadata']['mapping'][key] for key in ('jpy_price', 'amount')}}
    # Non-detail source rows stay in the immutable workbooks and never enter the calculation input.
    total_row = {'row': footer, 'values': {'M': str(total)}}
    return {**book, 'sheets': [{**main, 'rows': [header, *items, total_row]}, weight]}, note


def confirmed_items(book, *, allow_missing_ip_column=False):
    if len(book['sheets']) != 2 or not book['sheets'][0]['rows']:
        raise MvpError('INPUT_INVALID', '运营表须有明细页及重量页')
    rows = book['sheets'][0]['rows']
    if [rows[0]['values'].get(chr(65 + i), '') for i in range(24)] != HEADERS:
        raise MvpError('FIELD_MAPPING_AMBIGUOUS', '运营确认表须采用当前24列布局')
    header = rows[0]['values']
    legacy = allow_missing_ip_column and IP_COLUMN not in header and all(
        IP_COLUMN not in row['values'] and IP_COLUMN not in row['formulas'] for row in rows)
    if header.get(IP_COLUMN) != IP_HEADER and not legacy:
        raise MvpError('FIELD_MAPPING_AMBIGUOUS', '运营确认表缺AA列IP，请先核对该列')
    if len(rows) < 3:
        raise MvpError('INPUT_INVALID', '缺商品明细或货单合计')
    items = rows[1:-1]
    if [item['row'] for item in items] != list(range(2, len(items) + 2)):
        raise MvpError('INPUT_INVALID', '商品行不连续，需核对原表')
    target = number(rows[-1]['values'].get('M'))
    if target is None or target < 0 or target.denominator != 1:
        raise MvpError('INPUT_INVALID', '货单末行M须为整数日元合计')
    for item in items:
        values = item['values']
        qty, price, amount = (number(values.get(col)) for col in 'KLM')
        if not values.get('J') or qty is None or qty <= 0 or price is None or price < 0 or amount != qty * price:
            raise MvpError('INPUT_INVALID', f'原Qty、卸价或金额不符：第{item["row"]}行')
    if sum(number(item['values']['M']) for item in items) != target:
        raise MvpError('INPUT_INVALID', '货单原金额与末行合计不符')
    return items, int(target)


def confirmed_pieces(values):
    count = integer(values.get('U'))
    factor = integer(values.get('V'))
    existing = integer(values.get('X'))
    implied = count * factor if count and factor else None
    if not implied and not values.get('U') and factor == 1:
        implied = integer(values.get('K'))
    pieces = existing or implied
    if (not pieces or pieces <= 0 or (values.get('X') not in ('', None) and not existing)
            or (existing and implied and existing != implied)
            or (values.get('U') not in ('', None) and not count)):
        return None
    return pieces


def project(book, items, target, historical, catalogue, vat):
    transport, audit = weights(book, items)
    if (any(audit[key] for key in ('unmatched_cartons', 'unused_source_cartons',
                                  'conflicting_cartons', 'source_issues'))
            or any('error' in row for row in transport.values())):
        raise MvpError('INPUT_INVALID', '本批箱号或重量无法完整对应')
    prices = []
    for item in items:
        v = item['values']
        factor = integer(v.get('V'))
        pieces = confirmed_pieces(v)
        if pieces is None:
            raise MvpError('INPUT_INVALID', f'确认件数或盒装数不符：第{item["row"]}行')
        base = round0(number(v['M']) / pieces)
        prices.append({'row': item['row'], 'q': pieces, 'base': base, 'final': base,
                       'single': factor == 1})
    difference = abs(target - sum(row['q'] * row['base'] for row in prices))
    if difference > 1_000_000:
        raise MvpError('INPUT_INVALID', '尾差超出求解范围，请核对计价单位和卸价')
    tail = exact_tail(prices, target)
    if tail['status'] != 'aligned':
        raise MvpError('INPUT_INVALID', '整票尾差未对齐：' + tail['status'])

    matrix = [INTERNAL_HEADERS]
    formulas, caches, customs, gaps, names_used = {}, {}, [], [], []

    def formula(col, row, expression, value):
        formulas[f'{col}{row}'] = expression
        caches[f'{col}{row}'] = excel(value)

    for item, price in zip(items, prices):
        v, n = item['values'], item['row']
        boxes = integer(v.get('U'))
        qty, unit, amount = (number(v[col]) for col in 'KLM')
        rate, _, tax_basis = select_rate(v, historical, catalogue)
        ratio = qty / boxes if boxes else None
        tax = unit * (1 + rate) * vat if rate is not None else None
        duty = unit * rate if rate is not None else None
        box_tax = (tax + duty) * ratio if tax is not None and ratio is not None else None
        matrix.append([v.get('A'), v.get('B'), v.get('C'), v.get('D'), v.get('F'),
                       v.get('G'), v.get('J'), boxes, excel(qty), excel(unit), excel(amount),
                       v.get('N'), v.get('O'), excel(ratio), excel(rate), excel(tax),
                       excel(duty), excel(box_tax), v.get('Q'), None])
        formula('K', n, f'I{n}*J{n}', amount)
        if ratio is not None:
            formula('N', n, f'I{n}/H{n}', ratio)
        if rate is None:
            gaps.append({'row': n, 'field': '关税率', 'reason': tax_basis})
        else:
            formula('P', n, f'J{n}*(1+O{n})*({vat.numerator}/{vat.denominator})', tax)
            formula('Q', n, f'J{n}*O{n}', duty)
            if box_tax is not None:
                formula('R', n, f'(P{n}+Q{n})*N{n}', box_tax)
        raw_ip = v.get(IP_COLUMN, '')
        ip = (raw_ip.strip() if valid_ip(raw_ip) and IP_COLUMN not in item.get('formulas', {})
              and item.get('types', {}).get(IP_COLUMN) in {'s', 'inlineStr', 'str'} else '')
        category = v.get('N', '')
        label = ip + category.strip() if ip and category.strip() else None
        names_used.append({'row': n, 'ip': ip, 'source_cell': f'AA{n}'})
        if not label:
            gaps.append({'row': n, 'field': 'IP＋品类', 'reason': 'AA缺有效确认IP' if not ip else 'N缺确认品类'})
        origin = v.get('B', '').strip()
        if origin in {'无', '未知', '未提供', '待核', '-', '—'}:
            origin = ''
        values = {'A': v.get('A'), 'B': v.get('C'), 'C': label, 'D': origin,
                  'E': boxes, 'F': price['q'], 'G': price['final'], 'H': v.get('P'),
                  'I': label, 'J': category, 'K': v.get('W'), 'M': v.get('O'),
                  'P': price['q'] * price['final']}
        for value, field in ((origin, '原产地'), (v.get('O', '').strip(), '材质')):
            if not value:
                gaps.append({'row': n, 'field': field, 'reason': '缺少该申报字段的确认值'})
        values.update({col: excel(val) for col, val in transport[n].items()})
        customs.append({'output_row': n, 'values': {c: val for c, val in values.items() if val not in (None, '')},
                        'cells': {}, 'formula': f'IF(AND(ISNUMBER(G{n}),ISNUMBER(F{n})),G{n}*F{n},"")'})
    footer = len(items) + 2
    total = [None] * len(INTERNAL_HEADERS)
    total[0], total[10] = '货单原金额合计', target
    matrix.append(total)
    formula('K', footer, f'SUM(K2:K{footer-1})', target)
    return matrix, formulas, caches, customs, tail, gaps, names_used, audit


def apply_internal_style(path, template, destination):
    """Apply template widths, hidden columns and styles without bringing over its data."""
    source_sheets, template_sheets = sheet_info(path), sheet_info(template)
    if len(template_sheets) != 2:
        raise MvpError('INPUT_INVALID', '内部样板须含明细页和重量页')
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(template) as ref:
        styles, offset, _ = _merge_styles(src.read('xl/styles.xml'), ref.read('xl/styles.xml'))
        parts = {'xl/styles.xml': styles}
        for sheet, example in zip(source_sheets, template_sheets):
            doc = ET.fromstring(src.read(sheet['path']))
            model = ET.fromstring(ref.read(example['path']))
            data = doc.find(Q+'sheetData')
            sample_rows = list(model.find(Q+'sheetData'))
            if len(sample_rows) < 2:
                raise MvpError('INPUT_INVALID', '内部样板缺明细格式')
            column_defs = model.find(Q+'cols')
            if doc.find(Q+'cols') is not None:
                doc.remove(doc.find(Q+'cols'))
            if column_defs is not None:
                column_defs = deepcopy(column_defs)
                for col in column_defs:
                    if col.get('style') is not None:
                        col.set('style', str(int(col.get('style')) + offset))
                doc.insert(list(doc).index(data), column_defs)
            header = {col_of(cell): int(cell.get('s', '0')) for cell in sample_rows[0]}
            body = {}
            for row in sample_rows[1:]:
                for cell in row:
                    body.setdefault(col_of(cell), Counter())[int(cell.get('s', '0'))] += 1
            common = {col: counts.most_common(1)[0][0] for col, counts in body.items()}
            for row in data:
                is_header = row.get('r') == '1'
                height = sample_rows[0 if is_header else 1].get('ht')
                if height:
                    row.set('ht', height)
                    row.set('customHeight', '1')
                for cell in row.findall(Q+'c'):
                    style = (header if is_header else common).get(col_of(cell))
                    if style is not None:
                        cell.set('s', str(style + offset))
            parts[sheet['path']] = ET.tostring(doc, encoding='utf-8', xml_declaration=True)
        with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as out:
            for entry in src.infolist():
                out.writestr(entry, parts[entry.filename] if entry.filename in parts else src.read(entry))


def col_of(cell):
    return cell.get('r', '').rstrip('0123456789')


def write_internal(config, scratch, base, book, destination, matrix, formulas, caches):
    renderer = config['renderer']
    template = config['internal_template']['path']
    view = {'kind': 'box', 'matrix': matrix, 'formulas': formulas, 'caches': caches,
            'pending': [], 'widths': widths(template, len(INTERNAL_HEADERS)),
            'money_cols': ['J', 'K', 'P', 'Q', 'R'], 'authored': str(scratch/'internal.xlsx'),
            'inspect': str(scratch/'internal.inspect.json'), 'preview': str(scratch/'internal.png'),
            'preview_range': 'H1:S4'}
    if renderer.get('backend') == 'xlsxwriter':
        from .portable_xlsx import write_matrix
        write_matrix(view['authored'], book['sheets'][0]['name'], matrix, formulas=formulas, caches=caches)
    else:
        plan = scratch/'internal-plan.json'
        save_json(plan, {'sheet': book['sheets'][0]['name'], 'views': [view],
                         'node_modules': renderer['node_modules']})
        run = subprocess.run([renderer['node'], str(HERE/'historical_author.mjs'), str(plan)],
                             capture_output=True, encoding='utf-8', timeout=300)
        if run.returncode:
            raise MvpError('RUNTIME_FAILURE', '内部共箱表生成失败：' + run.stderr[-1200:])
    merged = scratch/'internal-merged.xlsx'
    merge(base, view, merged)
    apply_internal_style(merged, template, destination)
    result = read_book(destination)
    if result['sheets'][1] != book['sheets'][1]:
        raise MvpError('RUNTIME_FAILURE', '重量页的原值、公式或行序变化')
    if [row['row'] for row in result['sheets'][0]['rows']] != list(range(1, len(matrix)+1)):
        raise MvpError('RUNTIME_FAILURE', '内部出表行序变化')
    for n, (row, expected) in enumerate(zip(result['sheets'][0]['rows'], matrix), 1):
        for idx, value in enumerate(expected):
            col = chr(65+idx)
            actual = row['values'].get(col, '')
            consistent = (number(actual) == number(value) if isinstance(value, (int, float))
                          else actual == (value or '') or actual == "'" + str(value))
            if not consistent or row['formulas'].get(col) != formulas.get(f'{col}{n}'):
                raise MvpError('RUNTIME_FAILURE', f'内部数据或公式读回不符：{col}{n}')


def render_pair(config, root, state, vat):
    source = config['confirmed_source']['path']
    book = read_book(source)
    wholesale = None
    if 'wholesale_evidence' in config:
        book, wholesale = apply_wholesale_evidence(book, config['wholesale_evidence'])
    items, target = confirmed_items(book, allow_missing_ip_column=config.get('allow_missing_ip_column', False))
    history, catalogue = tax_sources(config['tax_history']['path'], config['tax_catalogue']['path'])
    matrix, formulas, caches, customs, tail, gaps, names_used, audit = project(
        book, items, target, history, catalogue, vat)
    cartons = audit['shipment_unique_cartons']
    batch = config['batch_id']
    final = root/'交付'
    filenames = [f'{batch} 共{cartons}箱.xlsx', f'{batch} 批次资料 共{cartons}箱.xlsx']
    totals = {col: sum((Fraction(str(row['values'].get(col, 0))) for row in customs), Fraction())
              for col in ('E', 'F', 'P', 'Q', 'S')}
    if totals['P'] != target or totals['Q'] != cartons:
        raise MvpError('RUNTIME_FAILURE', '总金额或总箱数校验不符')
    with TemporaryDirectory(dir=root, prefix='.prepare-') as folder:
        scratch = Path(folder)
        stage = scratch/'publish'
        stage.mkdir()
        base = scratch/'source-no-images.xlsx'
        without_images(source, base)
        write_internal(config, scratch, base, book, stage/filenames[0], matrix, formulas, caches)
        export_customs(customs, {c: {'excel_value': excel(v), 'complete': True}
                                 for c, v in totals.items()}, scratch/filenames[1], config['renderer'],
                       [], fit_descriptions=True, include_note=False)
        (scratch/filenames[1]).rename(stage/filenames[1])
        outputs = [{'path': str(final/name), 'sha256': digest(stage/name)} for name in filenames]
        for name in filenames:
            with zipfile.ZipFile(stage/name) as archive:
                if any(n.startswith('xl/media/') for n in archive.namelist()):
                    raise MvpError('RUNTIME_FAILURE', '交付文件含图片')
        check_inputs(config, root)
        result = {'schema': SCHEMA, 'status': 'partial' if gaps else 'completed', 'step': 'saved',
                  'business_files': [file['path'] for file in outputs], 'formal_output': False,
                  'result_kind': 'draft_pending' if gaps else 'ready_for_operator',
                  'next_action': 'submit' if gaps else 'current',
                  'summary': {'rows': len(items), 'pieces': int(totals['F']), 'amount_jpy': target,
                              'cartons': cartons, 'weight_kg': str(totals['S']),
                              'tax_pending_rows': sum(g['field'] == '关税率' for g in gaps),
                              'ip_pending_rows': sum(g['field'] == 'IP＋品类' for g in gaps),
                              'customs_pending_rows': len({g['row'] for g in gaps if g['field'] != '关税率'})}}
        # The published directory and receipt appear together. A retry never mixes two exports.
        save_json(stage/'pair-save-receipt.json', {'task_id': state['task_id'], 'files': outputs,
                                                   'result': result, 'gaps': gaps, 'ip_sources': names_used,
                                                   'tail': tail, 'weight_audit': audit,
                                                   **({'wholesale_evidence': wholesale} if wholesale else {})})
        stage.rename(final)
        return result


def handle(request):
    action = request.get('action')
    location = request.get('output') if action == 'prepare' else request.get('task_root')
    if action not in {'prepare', 'current', 'resume'} or not location:
        raise MvpError('INPUT_INVALID', '需要执行动作和独立输出目录')
    root = Path(location).resolve()
    job = root/'job.json'
    if action == 'prepare':
        if not REQUIRED <= request.keys():
            raise MvpError('CONFIG_INVALID', '缺少确认出表配置')
        config = {k: request[k] for k in REQUIRED | (OPTIONAL & request.keys())}
        check_inputs(config, root)
        root.mkdir(parents=True, exist_ok=True)
    elif not job.is_file():
        raise MvpError('INPUT_INVALID', '确认出表任务尚未准备')
    with writer(root):
        if job.exists():
            state = load_json(job)
            if action == 'prepare' and config != state['config']:
                raise MvpError('TASK_CONFLICT', '来源改变，请使用新的任务目录')
            config = state['config']
        else:
            if any(p.name != '.writer.lock' for p in root.iterdir()):
                raise MvpError('TASK_CONFLICT', '确认出表需要独立任务目录')
            state = {'mode': MODE, 'config': config, 'code': code_version()}
            state['task_id'] = identity(state)
            save_json(job, state)
        if (state['code'] != code_version()
                or state['task_id'] != identity({k: state[k] for k in ('mode', 'config', 'code')})):
            raise MvpError('SOURCE_CHANGED', '确认出表程序或绑定发生变化')
        vat = check_inputs(config, root)
        receipt = root/'交付'/'pair-save-receipt.json'
        if receipt.is_file():
            saved = load_json(receipt)
            if saved['task_id'] != state['task_id'] or any(
                    not Path(f['path']).is_file() or digest(f['path']) != f['sha256']
                    for f in saved['files']):
                raise MvpError('SOURCE_CHANGED', '确认出表文件已改变')
            return saved['result']
        if action == 'current':
            return {'schema': SCHEMA, 'status': 'prepared', 'step': 'prepared', 'business_files': []}
        return render_pair(config, root, state, vat)
