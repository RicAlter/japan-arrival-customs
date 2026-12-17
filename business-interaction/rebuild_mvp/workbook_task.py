"""Inspect a supplied sheet and fill requested gaps on a copy using the installed business rules."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import shutil

from . import name_search
from .image_preservation import picture_rows
from .ip_fields import row_ip
from .local_library import apply_confirmations
from .matching import match_batch
from .scc_input import LABELS
from .service import save_json
from .sources import collect_sources
from .xlsxio import ALIASES, HEADERS, WorkbookError, _norm, col_letter, col_number, read_book
from .review_return import overlay
from .review_return import workcopy_tag


def project_return(req, book, sheet, rows, layout):
    """Map an explicitly confirmed foreign sheet onto the existing batch's protected workcopy."""
    from .review_return import IP_EDITABLE
    from .review_return import equal_cell
    base, weight = read_book(req['workcopy'])['sheets']
    markers = [v for row in sheet['rows'] if row['row'] == layout['header_row'] for v in row['values'].values()
               if str(v).startswith('arrival-review:')]
    if markers:
        raise WorkbookError('TASK_CONFLICT', '带有批次标识的回传表须按其原批次回传')
    target = dict(zip(FIELDS, (col_letter(i) for i in range(1, len(FIELDS)+1))))
    target['ip'] = 'AA'
    cols = layout['columns']
    keys = ('carton', 'code', 'ja', 'qty')
    if not all(k in cols for k in keys):
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', '回传需要对应本批的箱号、商品编码、日文品名及数量')
    def identity(values, mapping):
        carton, code, name, qty = (str(values.get(mapping[k], '')).strip() for k in keys)
        try:
            units = Decimal(qty)
        except InvalidOperation:
            return None
        if carton and code and name and units.is_finite() and units > 0:
            return carton, code, name, units
        return None
    by_key = defaultdict(list)
    expected = [r for r in base['rows'][1:] if r['values'].get('C') or r['values'].get('J')]
    for r in expected:
        by_key[identity(r['values'], target)].append(r)
    seen = Counter(identity(r['values'], cols) for r in rows)
    changed, issues, matched = {}, [], set()
    for tab in book['sheets']:
        if tab['name'] == sheet['name']:
            continue
        title = tab['name'].strip().casefold()
        if title == weight['name'].strip().casefold() or '重さ' in title or 'weight' in title:
            def populated(tab):
                return {r['row']: r for r in tab['rows'] if r['values'] or r['formulas']}
            old, incoming = populated(weight), populated(tab)
            if (old.keys() != incoming.keys() or any(old[n]['formulas'] != incoming[n]['formulas'] or
                    any(not equal_cell(old[n], incoming[n], col, weight_sheet=True)
                        for col in old[n]['values'].keys() | incoming[n]['values'].keys()) for n in old)):
                issues.append({'sheet': tab['name'], 'reason': '重量页与本批依据不同'})
        elif layouts({'sheets': [tab]}, req['input_file'], {}):
            issues.append({'sheet': tab['name'], 'reason': '另有业务明细页，需核对归属'})
    protected = set(req['protected'])
    for row in rows:
        key = identity(row['values'], cols)
        if key is None or seen[key] != 1 or len(by_key[key]) != 1:
            issues.append({'row': row['row'], 'reason': '明细新增或行身份无法唯一对应'})
            continue
        dst = by_key[key][0]
        matched.add(dst['row'])
        for field, col in cols.items():
            dest = target[field]
            value = row['values'].get(col)
            if value in (None, '') or value == dst['values'].get(dest):
                continue
            address = dest+str(dst['row'])
            if field in {'specification','yd'} and dst['values'].get(dest):
                issues.append({'row': row['row'], 'field': field, 'reason': '商品规格或身份依据冲突'})
                continue
            if dest not in IP_EDITABLE:
                if field in {'origin','jpy_price','amount','jc'} and dst['values'].get(dest):
                    issues.append({'row': row['row'], 'field': field, 'reason': '与本批原始依据不一致'})
                continue
            if dst['values'].get(dest) or address in protected or dest in dst['formulas'] or col in row['formulas']:
                issues.append({'row': row['row'], 'field': field, 'reason': '与已确认值或公式存在差异'})
                continue
            changed[address] = str(value)
    missing = sorted(r['row'] for r in expected if r['row'] not in matched)
    if layout['ambiguous_fields']:
        issues.append({'reason': '回传栏名重复', 'fields': layout['ambiguous_fields']})
    output = Path(req['output'])
    output.parent.mkdir(parents=True, exist_ok=True)
    save_json(output.with_suffix('.json'), {'source': req['input_file'], 'sheet': sheet['name'],
              'source_sha256': req['source_sha256'], 'columns': cols, 'matched_rows': len(matched),
              'missing_target_rows': missing, 'issues': issues, 'mapped_cells': changed})
    # A partially matched workbook cannot authorize calculating the entire shipment.
    if issues or missing or not matched:
        return {'status': 'partial', 'result_kind': 'needs_business_review', 'business_files': [],
                'summary': {'matched_rows': len(matched), 'missing_rows': len(missing), 'issues': len(issues),
                            'evidence_file': str(output.with_suffix('.json'))}, 'issues': issues[:12],
                'message': '已保存可对应的明细，请核对其余行的归属或冲突字段。'}
    if changed:
        overlay(req['workcopy'], output, base['name'], changed)
    else:
        shutil.copyfile(req['workcopy'], output)
    return {'status': 'ready', 'business_files': [str(output)], 'summary': {'matched_rows': len(matched)}}


FIELDS = dict(zip(('carton', 'origin', 'code', 'jc', 'image_url', 'name', 'specification',
                   'purchase_price', 'multiplier', 'ja', 'qty', 'jpy_price', 'amount',
                   'category', 'material', 'channel', 'yd', 'website_material', 'material_reference',
                   'pack_reference', 'box_count', 'box_size', 'blind', 'total_pieces'), HEADERS))
FIELDS.update(ip='IP', sku='SKU')
TARGETS = ('name', 'specification', 'purchase_price', 'channel', 'yd', 'ip', 'image_url', 'category',
           'material', 'website_material', 'material_reference', 'pack_reference', 'box_size', 'blind')
EXTRA = {'code': ['JAN码', '条码'], 'ja': ['日文品名', '日文原名'], 'name': ['中文名', '中文商品名'],
         'ip': ['作品名', '中文作品名'], 'purchase_price': ['采购价', '采购单价'],
         'image_url': ['商品图', '图片'], 'website_material': ['网站材质'], 'specification': ['商品规格']}


def layouts(book, path, req):
    aliases = {_norm(label): field for field, title in FIELDS.items()
               for label in [title, *ALIASES.get(field, []), *LABELS.get(field, []), *EXTRA.get(field, [])]}
    results = []
    for sheet in book['sheets']:
        if req.get('sheet') and sheet['name'] != req['sheet']:
            continue
        candidates = []
        for row in sheet['rows']:
            if req.get('header_row') and row['row'] != req['header_row']:
                continue
            columns = {}
            duplicates = set()
            for col, label in row['values'].items():
                field = aliases.get(_norm(label))
                if field in columns:
                    duplicates.add(field)
                if field:
                    columns[field] = col
            for field in duplicates:
                del columns[field]
            if req.get('mapping') and req.get('header_row') == row['row']:
                for field, col in req['mapping'].items():
                    if field not in FIELDS or col not in row['values']:
                        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', '指定的列和实际表头不一致')
                    columns[field] = col
                    duplicates.discard(field)
            if len(set(columns.values())) != len(columns):
                raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', '同一列对应了多个字段')
            if {'code', 'ja'} & columns.keys() and len(columns) >= 2:
                candidates.append((len(columns), row['row'], columns, sorted(duplicates)))
        photos = picture_rows(path, sheet['path'])
        best = max((item[0] for item in candidates), default=0)
        for _, header, cols, duplicates in (x for x in candidates if x[0] == best):
            footer = next((r['row'] for r in sheet['rows'] if r['row'] > header and
                           any(_norm(v) == 'totalinvoicevalue' for v in r['values'].values())), float('inf'))
            details = [r for r in sheet['rows'] if header < r['row'] < footer and
                       (r['values'].get(cols.get('code')) or r['values'].get(cols.get('ja'))) and
                       not any(_norm(r['values'].get(cols.get(k))) in
                               {'合计', '总计', '小计', 'subtotal', 'total', 'totalinvoicevalue'} for k in ('code','ja'))]
            missing = {k: sum(not r['values'].get(c) and c not in r['formulas'] for r in details)
                       for k, c in cols.items() if k in TARGETS}
            results.append((sheet, details, {'sheet': sheet['name'], 'header_row': header, 'columns': cols,
                            'ambiguous_fields': duplicates, 'rows': len(details), 'missing': missing,
                            'rows_with_images': sum(r['row'] in photos for r in details)}))
    return results


def handle(req):
    source = Path(req['input_file'])
    book = read_book(source)
    options = layouts(book, source, req)
    if req['action'] == 'inspect':
        return {'status': 'ready', 'step': 'inspected', 'sheets': [s['name'] for s in book['sheets']],
                'layouts': [o[2] for o in options], 'business_files': []}
    if len(options) != 1:
        raise WorkbookError('FIELD_MAPPING_AMBIGUOUS', '先查看各页实际表头，再选择明细页和表头行')
    sheet, details, layout = options[0]
    if req['action'] == 'map-return':
        return project_return(req, book, sheet, details, layout)
    header, cols = layout['header_row'], layout['columns'].copy()
    if req['action'] == 'example':
        from .portable_xlsx import write_matrix
        if not details:
            raise WorkbookError('INPUT_INVALID', '该工作表没有可用于示例的商品行')
        source_row = details[0]
        example = [None] * 27
        for i, field in enumerate(list(FIELDS)[:24]):
            if field in cols and field not in {'jpy_price', 'amount', 'multiplier'}:
                example[i] = source_row['values'].get(cols[field])
        example[-1] = source_row['values'].get(cols.get('ip')) or row_ip(
            {}, source_row['values'].get(cols.get('ja')), ())
        output = Path(req['output'])
        write_matrix(output, '示例', [[*HEADERS, None, None, 'IP'], example], freeze_header=True)
        return {'status': 'ready', 'business_files': [str(output)],
                'summary': {'sheet': sheet['name'], 'source_row': source_row['row'], 'rows': 1}}
    fields = req.get('fields') or list(TARGETS)
    if set(fields) - set(TARGETS):
        raise WorkbookError('INPUT_INVALID', '需要补充的字段超出基础资料范围')
    unresolved = set(fields) & set(layout['ambiguous_fields'])
    fields = [f for f in fields if f not in unresolved]
    occupied = [col_number(c) for row in sheet['rows'] for c in row['types']]
    for area in sheet['merges']:
        occupied.extend(col_number(c) for c in re.findall('[A-Z]+', area))
    end = max(occupied)
    changes = {}
    for field in fields:
        if field not in cols:
            end += 1
            if end > 16384:
                raise WorkbookError('INPUT_INVALID', '表内没有可追加的空列')
            cols[field] = col_letter(end)
            changes[cols[field] + str(header)] = FIELDS[field]
    rows = []
    protected = set()
    baseline_rows = {}
    if req.get('review_job'):
        import json
        job = json.loads(Path(req['review_job']).read_text(encoding='utf-8'))
        tag = next((str(v) for r in sheet['rows'] if r['row'] == header for v in r['values'].values()
                    if str(v).startswith('arrival-review:')), '')
        if re.fullmatch(r'arrival-review:[0-9a-f]{64}:[0-9]{1,10}', tag):
            version = int(tag.rsplit(':', 1)[1])
            if tag == workcopy_tag(job, version):
                protected.update(req['protected'])
                from .review_return import receipt_for
                import sqlite3
                from contextlib import closing
                if version:
                    database = Path(req['review_job']).with_name('candidate.sqlite3')
                    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
                        ref = receipt_for(db, version)['reviewed_source']
                else:
                    ref = {'path': job['source'], 'sha256': job['initial_sha256']}
                base = read_book(ref['path'])
                if base['sha256'] != ref['sha256']:
                    raise WorkbookError('SOURCE_CHANGED', '同批确认基准发生变化')
                baseline_rows = {r['row']: r['values'] for r in base['sheets'][0]['rows']}
    for row in details:
        raw = {f: row['values'].get(c, '') for f, c in cols.items()}
        rows.append({'row_id': str(row['row']), 'sheet': sheet['name'], 'source_row': row['row'],
                     'raw': raw, 'raw_cells': {f: {'column': c} for f, c in cols.items()}})
    source_ref = {'sha256': book['sha256'], 'path': str(source)}
    batch = {'rows': rows, 'sheet': sheet['name'], 'source': source_ref}
    library = req['library']
    pool = collect_sources(req['sources'], batch, library=library)
    matched = match_batch(batch, pool, defer_name_candidates=True)
    conflicts, comparisons = set(), []
    for item in matched:
        raw, values = item['raw'], item['values']
        for field in fields:
            candidate = values.get(field)
            if field == 'ip':
                candidate = row_ip({**values, 'name': raw.get('name') or values.get('name')},
                                   raw.get('ja'), item['issues'])
            if raw.get(field) and candidate and _norm(raw[field]) != _norm(candidate):
                comparisons.append({'cell': cols[field]+str(item['source_row']), 'field': field,
                                    'existing': raw[field], 'candidate': candidate,
                                    'sources': item['evidence'].get(field, []), 'description': raw.get('ja')})
        if any(raw.get(k) and values.get(k) and _norm(raw[k]) != _norm(values[k])
               for k in ('specification', 'yd', 'sku')):
            conflicts.add(item['source_row'])
        item['native_preserved_fields'] = []
        for k in FIELDS:
            if raw.get(k):
                values[k] = raw[k]
                item['native_preserved_fields'].append(k)
    records = [r for r in pool['records'] if r['role'] in
               {'business_summary', 'purchase_list', 'order_detail', 'purchase_order'}]
    cards = {}
    for r in pool['records']:
        if r['role'] == 'product_card' and r['fields'].get('yd'):
            cards.setdefault(r['fields']['yd'], []).append(r)
    matched = name_search.apply(matched, {'records': records, 'library_cards': cards})
    apply_confirmations(library, matched)
    audit, pending = {}, Counter()
    photos = picture_rows(source, sheet['path'])
    for row, item in zip(details, matched, strict=True):
        n, values = row['row'], item['values']
        for field in fields:
            col = cols[field]
            address = col + str(n)
            canonical = next((col_letter(i) for i, f in enumerate(FIELDS, 1) if f == field), '')
            if field == 'ip':
                canonical = 'AA'
            if (row['values'].get(col) or col in row['formulas'] or canonical+str(n) in protected
                    or baseline_rows.get(n, {}).get(canonical)
                    or (field == 'image_url' and n in photos)):
                continue
            value = values.get(field)
            refs = item['evidence'].get(field, [])
            if field == 'ip':
                value = row_ip(values, item['raw'].get('ja'), item['issues'])
                refs = refs or [{'source': source_ref, 'sheet': sheet['name'], 'row': n,
                                 'description': item['raw'].get('ja'), 'name': values.get('name'),
                                 'name_evidence': item['evidence'].get('name', [])}]
            if (n in conflicts or any(i.get('field') == field and 'CONFLICT' in i.get('code','') for i in item['issues'])
                    or not value or not refs or field == 'website_material'):
                pending[field] += 1
                continue
            changes[address] = str(value)
            audit[address] = {'field': field, 'value': value, 'evidence': refs}
    folder = Path(req['output'])
    target = folder / '基础资料.xlsx'
    if changes:
        overlay(source, target, sheet['name'], changes)
    else:
        shutil.copyfile(source, target)
    save_json(folder / '字段依据.json', {'input': source_ref, 'library': library, 'sheet': sheet['name'],
              'columns': cols, 'changes': audit, 'identity_conflicts': sorted(conflicts), 'recheck': comparisons})
    return {'status': 'ready', 'step': 'fields_checked', 'business_files': [str(target)],
            'summary': {'rows': len(details), 'updated_cells': len(audit), 'missing': dict(pending),
                        'recheck_differences': len(comparisons), 'evidence_file': str(folder / '字段依据.json'),
                        'ambiguous_fields': sorted(unresolved), 'rows_with_images': layout['rows_with_images']},
            'sheet': sheet['name'], 'header_row': header, 'columns': cols, 'item_rows': [r['row'] for r in details]}
