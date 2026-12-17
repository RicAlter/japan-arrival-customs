"""Operator returns with revision checks, partial acceptance and immutable originals."""
from pathlib import Path
import json,re,sqlite3,zipfile,copy,os,uuid
from decimal import Decimal,InvalidOperation
from .service import writer,save_json,load_json,digest,code_version,verify_versions,MvpError
from .storage import identity
from .xlsxio import read_book,sheet_info,col_number
from .quantity_math import number
from .quantity_units import POLICY as QUANTITY_POLICY, check_packaging, positive_integer
from .ip_fields import IP_COLUMN, IP_HEADER, extend_layout, valid_ip
from xml.etree import ElementTree as ET
Q='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
EDITABLE=set('EFGHNOPQRSTUVWX')
IP_EDITABLE = EDITABLE | {'AA'}
SUPPLEMENT_FIELDS = set('EFGHNOPQRST')
CONFIRMED_REVIEW_ROLE = 'confirmed_review'
CONFIRMED_REVIEW_FIELDS = set('FGNOPQRSTUVWX') | {IP_COLUMN}
WEBSITE_MATERIAL_ROLE = 'website_material'


def workcopy_tag(job, revision):
    return 'arrival-review:' + identity([job['batch_id'], job['source'], job['initial_sha256']]) + ':' + str(revision)


def normalize_added_columns(original, returned):
    from .xlsxio import col_letter, remap_formula
    sheet = returned['sheets'][0]
    incoming = sheet['rows'][0]['values']
    canonical = dict(original['sheets'][0]['rows'][0]['values'])
    markers = [c for c,v in incoming.items() if str(v).startswith('arrival-review:')]
    if len(markers) != 1:
        return
    canonical['AB'] = incoming[markers[0]]
    if not canonical.get('AA') and 'IP' in incoming.values():
        canonical['AA'] = 'IP'
    if all(incoming.get(c)==v for c,v in canonical.items() if v) and not any(
            c not in canonical and v for c,v in incoming.items()):
        return
    mapping = {}
    for col, label in canonical.items():
        if not label:
            continue
        matches = [key for key,value in incoming.items() if value == label]
        if len(matches) != 1:
            raise MvpError('TASK_CONFLICT','确认表栏目缺失或重名：'+str(label))
        mapping[matches[0]] = col
    extras = {c for c,v in incoming.items() if v and c not in mapping}
    removed = sorted(col_number(c) for c in extras)
    for row in sheet['rows']:
        for col in set(row['values']) | set(row['formulas']) | set(row['types']):
            if col not in mapping and col not in extras:
                index = col_number(col)
                mapping[col] = col_letter(index-sum(c<index for c in removed))
    if len(set(mapping.values())) != len(mapping):
        raise MvpError('TASK_CONFLICT','新增列和原业务列对应不唯一')
    for row in sheet['rows']:
        for key in ('types','values','formulas'):
            translated = {}
            for col,value in row[key].items():
                if col in extras:
                    continue
                if key == 'formulas':
                    value = remap_formula(value,mapping,0,sheet['name'],returned['sheets'][1]['name'])
                translated[mapping[col]] = value
            row[key] = translated
    sheet['merges'] = [remap_formula(area,mapping,0,sheet['name'],returned['sheets'][1]['name'])
                       for area in sheet['merges']]


def workcopy(root, job, result, *, create):
    if not job.get('operator_workcopy'):
        return result
    path = root / '运营编辑' / f'{job["batch_id"]}_运营确认_{result["revision"]:03d}.xlsx'
    if create and not path.exists():
        path.parent.mkdir(exist_ok=True)
        marker = {'AB1': workcopy_tag(job, result['revision'])}
        if not result['revision'] and job.get('legacy_ip_header'):
            marker['AA1'] = IP_HEADER
        overlay(result['reviewed_source']['path'], path, job['sheet'], marker)
    return {**result, 'workcopy': str(path) if path.is_file() else None}


def receipt_for(db, revision):
    for payload, in db.execute('SELECT payload FROM review_submissions'):
        receipt = json.loads(payload)
        if receipt['revision'] == revision:
            return receipt
    raise MvpError('SOURCE_CHANGED', '运营回传版本回执缺失')


def editor_baseline(db, job, returned, revision, path):
    if not returned['sheets'][0]['rows']:
        raise MvpError('INPUT_INVALID', '运营确认表明细页为空')
    header = returned['sheets'][0]['rows'][0]
    marker = header['values'].pop('AB', '')
    header['types'].pop('AB', None)
    version = marker.rpartition(':')[2]
    if not re.fullmatch(r'[0-9]{1,10}', version):
        raise MvpError('TASK_CONFLICT', '请回传本批发出的运营确认表，保留AB1版本标识')
    version = int(version)
    if version > revision or marker != workcopy_tag(job, version):
        raise MvpError('TASK_CONFLICT', '回传表的批次或参考版本不一致')
    if not version and job.get('legacy_ip_header'):
        if header['values'].pop(IP_COLUMN, '') != IP_HEADER or IP_COLUMN in header['formulas']:
            raise MvpError('TASK_CONFLICT', '历史确认表的编辑副本须保留AA列IP表头')
        header['types'].pop(IP_COLUMN, None)
    if version == revision:
        return path
    if version == 0:
        previous, expected = job['source'], job['initial_sha256']
    else:
        ref = receipt_for(db, version)['reviewed_source']
        previous, expected = ref['path'], ref['sha256']
    if not Path(previous).is_file() or digest(previous) != expected:
        raise MvpError('SOURCE_CHANGED', '历史回传基准发生外部修改')
    return previous


def checked_supplement(root, job, current, submitted, checksum):
    batch = root.parent
    if submitted == batch / '补充来源' / f'{CONFIRMED_REVIEW_ROLE}-{checksum}.xlsx':
        source = {'path': str(submitted), 'sha256': checksum, 'role': CONFIRMED_REVIEW_ROLE}
        checkpoint = batch / '补充处理中.json'
        if not checkpoint.is_file() or load_json(checkpoint) != source:
            raise MvpError('SOURCE_CHANGED', '历史确认资料缺少本批补传回执')
        return source
    if (submitted.parent.parent == batch / '网站材质'
            and submitted.name == '材质查询_阶段结果.xlsx'):
        query = load_json(submitted.parent / 'job.json')
        writeback = load_json(submitted.parent / 'last-writeback.json')
        if (query.get('source') != current or query.get('sheet') != job['sheet']
                or query.get('source_sha256') != digest(current)
                or query.get('columns') != {'code': 'C', 'material': 'R'}
                or not query.get('one_pass')
                or writeback.get('source_sha256') != query['source_sha256']
                or writeback.get('output_sha256') != checksum
                or writeback.get('business_files') != [str(submitted)]):
            raise MvpError('SOURCE_CHANGED', '网站材质结果与当前批次或基准不一致')
        return {'path': str(submitted), 'sha256': checksum, 'role': WEBSITE_MATERIAL_ROLE}
    receipt_path = submitted.parent / 'job.json'
    if (submitted.parent.parent != root.parent or not re.fullmatch(r'fill-[0-9a-f]{24}', submitted.parent.name)
            or not receipt_path.is_file()):
        raise MvpError('SOURCE_CHANGED', '补充结果缺少本批的来源核验回执')
    receipt = load_json(receipt_path)
    config = receipt.get('config', {})
    if (receipt.get('step') != 'exported' or receipt.get('output_sha256') != checksum
            or receipt.get('business_files') != [str(submitted)] or not config.get('supplement_source_id')
            or config.get('input_file') != current or config.get('batch_id') != job['batch_id']):
        raise MvpError('SOURCE_CHANGED', '补充结果与当前批次或基准不一致')
    verify_versions(receipt)
    from .name_search_runtime import verify_evidence
    verify_evidence(receipt)
    return {'path': str(submitted), 'sha256': checksum, 'evidence': receipt.get('name_search_source')}


def confirmed_review_fields(current, incoming, job, manually_touched, name_rows):
    from .confirmed_delivery import confirmed_items
    from .sources import norm

    source_rows, _ = confirmed_items(incoming, allow_missing_ip_column=True)
    rows = current['sheets'][0]['rows']
    target_rows = [row for row in rows[1:] if row['values'].get('J')]
    if len(source_rows) != len(target_rows):
        raise MvpError('TASK_CONFLICT', '历史确认表与本批商品行数不同')
    patched, issues = {}, []
    for source, target in zip(source_rows, target_rows):
        src, dst = source['values'], target['values']
        n = target['row']
        numeric = 'K' if job.get('wholesale_pending') else 'KLM'
        if (source['row'] != n or any(src.get(c, '') != dst.get(c, '') for c in 'ACJ')
                or any(number(src.get(c)) != number(dst.get(c)) for c in numeric)):
            raise MvpError('TASK_CONFLICT', f'历史确认表与本批行身份、数量或实际价额不一致：第{n}行')
        if not dst.get('C') and n not in name_rows:
            issues.append({'cell': f'C{n}', 'reason': '缺少可核验的商品编码或名称匹配证据，保留本行'})
            continue
        if (f'G{n}' in manually_touched and src.get('G')
                and norm(src['G']) != norm(dst.get('G', ''))):
            issues.append({'cell': f'G{n}', 'reason': '历史规格与本批人工规格不同，保留本行'})
            continue
        columns = CONFIRMED_REVIEW_FIELDS
        if (src.get('G') and dst.get('G') and norm(src['G']) != norm(dst['G'])):
            columns = columns - set('FPQRS')
        if src.get('Q') and dst.get('Q') and norm(src['Q']) != norm(dst['Q']):
            columns = columns - set('RS')
        if (not job.get('has_ip') or not valid_ip(src.get(IP_COLUMN))
                or norm(src.get('G', '')) != norm(dst.get('G', ''))):
            columns = columns - {IP_COLUMN}
        # Do not assemble a package from conflicting old and current components.
        competing = [c for c in 'UVWX' if src.get(c) and (dst.get(c) or f'{c}{n}' in manually_touched)
                     and norm(src[c]) != norm(dst.get(c, ''))]
        if competing:
            issues.extend({'cell': f'{c}{n}', 'reason': '历史装箱与本批已保存值不同，保留本行装箱字段'}
                          for c in competing)
            columns = columns - set('UVWX')
        values = {c: src[c] for c in columns if src.get(c) and not dst.get(c)
                  and c not in source['formulas'] and c not in target['formulas']
                  and f'{c}{n}' not in manually_touched}
        if values:
            patched[n] = {**target, 'values': {**dst, **values},
                          'types': {**target['types'], **{c: source['types'].get(c, 'n') for c in values}}}
    sheet = {**current['sheets'][0], 'rows': [patched.get(row['row'], row) for row in rows]}
    return {**current, 'sheets': [sheet, current['sheets'][1]]}, issues


def equal_cell(a, b, col, *, weight_sheet=False):
    old, new = a['values'].get(col, ''), b['values'].get(col, '')
    old_numeric, new_numeric = (row['types'].get(col, 'n') == 'n' for row in (a, b))
    if not (old_numeric and new_numeric):
        return old == new and not (old and old_numeric != new_numeric)
    if old == new:
        return True
    try:
        left, right = Decimal(old), Decimal(new)
    except InvalidOperation:
        return False
    if left == right:
        return True
    # Native spreadsheet applications serialize binary weights at Excel precision.
    return (weight_sheet and left.is_finite() and right.is_finite()
            and abs(left - right) <= Decimal('0.000000000001')
            and Decimal(format(left, '.15g')) == Decimal(format(right, '.15g')))


def overlay(source,destination,sheet,changes):
    member=next(s['path'] for s in sheet_info(source) if s['name']==sheet)
    before=read_book(source);temp=destination.with_suffix('.'+uuid.uuid4().hex+'.tmp');published=False
    try:
        with zipfile.ZipFile(source) as old:
            tree=ET.fromstring(old.read(member));rows={int(r.get('r')):r for r in tree.find(Q+'sheetData')}
            for address,value in changes.items():
                row=rows[int(re.search(r'\d+',address)[0])];cell=next((c for c in row if c.get('r')==address),None)
                if cell is None:cell=ET.SubElement(row,Q+'c',{'r':address})
                for c in list(cell):cell.remove(c)
                cell.set('t','inlineStr');text=ET.SubElement(ET.SubElement(cell,Q+'is'),Q+'t');text.text=value;text.set('{http://www.w3.org/XML/1998/namespace}space','preserve')
                if address == 'AA1':
                    model = row.find(Q+"c[@r='N1']")
                    if model is not None and model.get('s'):
                        cell.set('s', model.get('s'))
                row[:]=sorted(row,key=lambda c:col_number(re.match('[A-Z]+',c.get('r'))[0]))
            dimension = tree.find(Q + 'dimension')
            if changes and dimension is not None:
                first, _, last = dimension.get('ref').partition(':')
                last = last or first
                last_col = max(col_number(re.match('[A-Z]+', address)[0]) for address in [last, *changes])
                last_row = max(int(re.search(r'\d+', address)[0]) for address in [last, *changes])
                from .xlsxio import col_letter
                dimension.set('ref', f'{first}:{col_letter(last_col)}{last_row}')
            if changes.get('AA1') == IP_HEADER:
                extend_layout(tree, Q, max(rows))
            with zipfile.ZipFile(temp,'x',allowZip64=True) as out:
                for info in old.infolist():
                    if info.filename==member:out.writestr(info,ET.tostring(tree,encoding='utf-8',xml_declaration=True));continue
                    with old.open(info) as f,out.open(info,'w') as g:
                        while chunk:=f.read(1024*1024):g.write(chunk)
            after=read_book(temp)
            for a,b in zip(before['sheets'],after['sheets']):
                assert a['name']==b['name'] and a['merges']==b['merges'] and len(a['rows'])==len(b['rows'])
                for r,s in zip(a['rows'],b['rows']):
                    r=copy.deepcopy(r);s=copy.deepcopy(s)
                    for col in list(set(r['values'])|set(s['values'])):
                        address=col+str(r['row'])
                        if a['name']==sheet and address in changes:
                            assert s['values'].get(col,'')==changes[address]
                            for item in (r,s):item['values'].pop(col,None);item['types'].pop(col,None)
                    assert r==s,('NON_TARGET_CHANGED',a['name'],r['row'])
            with zipfile.ZipFile(temp) as check:
                assert old.namelist()==check.namelist()
                for name in old.namelist():
                    if name!=member:assert old.getinfo(name).CRC==check.getinfo(name).CRC
            temp.rename(destination);published=True
    finally:
        if not published and temp.exists():temp.unlink()

def handle(req):
    root=Path(req.get('output') or req.get('task_root','')).resolve()
    if not req.get('output') and not req.get('task_root'):raise MvpError('INPUT_INVALID','缺少任务目录')
    root.mkdir(parents=True,exist_ok=True)
    with writer(root):
        jf=root/'job.json'
        if not jf.exists():
            if req['action']!='prepare':raise MvpError('INPUT_INVALID','回传任务未建立')
            if any(p.name!='.writer.lock' for p in root.iterdir()):raise MvpError('TASK_CONFLICT','任务目录非空')
            source=Path(req['input_file']).resolve(strict=True);book=read_book(source)
            if source.with_name('~$'+source.name).exists():raise MvpError('TASK_CONFLICT','输入正在编辑')
            if len(book['sheets'])!=2:raise MvpError('INPUT_INVALID','要求固定两张表')
            sheet=book['sheets'][0]
            header=sheet['rows'][0]['values']
            base_header = {chr(65+i) for i in range(24)}
            has_ip = header.get(IP_COLUMN) == IP_HEADER
            if (header.get('E')!='商品图片' or header.get('R')!='网站查找材质'
                    or set(header) != base_header | ({IP_COLUMN} if has_ip else set())):
                raise MvpError('INPUT_INVALID','要求固定核对表，可附AA列IP')
            job={'mode':'review_return','batch_id':req['batch_id'],'source':str(source),'code':code_version(),'sheet':sheet['name'],'initial_sha256':digest(source)}
            job['operator_workcopy'] = req.get('operator_workcopy') is True
            if req.get('wholesale_pending') is True:
                job['wholesale_pending'] = True
            job['legacy_ip_header'] = (
                job['operator_workcopy'] and req.get('allow_missing_ip_column') is True and not has_ip
                and all(IP_COLUMN not in row['values'] and IP_COLUMN not in row['formulas'] for row in sheet['rows']))
            job['has_ip'] = has_ip or job['legacy_ip_header']
            if req.get('name_search_source'):
                from .name_search_contract import read
                read(req['name_search_source'],source)
                job['name_search_source']=req['name_search_source']
            save_json(jf,job)
        job=json.loads(jf.read_text(encoding='utf8'))
        if job['mode']!='review_return' or job['code']!=code_version():raise MvpError('SOURCE_CHANGED','回传任务程序绑定变化')
        db=sqlite3.connect(root/'candidate.sqlite3')
        try:
            db.executescript('CREATE TABLE IF NOT EXISTS review_state(id INTEGER PRIMARY KEY,revision INTEGER,path TEXT,sha TEXT); CREATE TABLE IF NOT EXISTS review_submissions(sha TEXT PRIMARY KEY,payload TEXT); CREATE TABLE IF NOT EXISTS manual_decisions(revision INTEGER,address TEXT,value TEXT,evidence TEXT,PRIMARY KEY(revision,address));')
            with db:db.execute('INSERT OR IGNORE INTO review_state VALUES(1,0,?,?)',(job['source'],job['initial_sha256']))
            revision,path,sha=db.execute('SELECT revision,path,sha FROM review_state WHERE id=1').fetchone()
            if not Path(path).is_file() or digest(path)!=sha:raise MvpError('SOURCE_CHANGED','当前核对文件发生外部修改，保留原件并核对')
            if req['action']=='prepare':
                if str(Path(req['input_file']).resolve())!=job['source'] or req['batch_id']!=job['batch_id']:raise MvpError('TASK_CONFLICT','回传任务已绑定其他输入')
            from .name_search_contract import current_ref,read as read_name_map,rowmap,revise as revise_name_map
            name_ref=current_ref(db,job,revision)
            name_data=read_name_map(name_ref,Path(path))if name_ref else None
            name_rows=rowmap(name_data,job['sheet'])if name_data else {}
            result={'schema':'arrival-review-return/1','status':'ready','revision':revision,'reference_sha256':sha,'business_files':[path],'operator_submission_accepted':False,'professional_approved':False}
            if job.get('wholesale_pending'):
                result['wholesale_pending'] = True
            result['reviewed_source']={'path':path,'sha256':sha,'role':'reviewed_basics','version':'operator-return-'+str(revision),'purpose':'inherit operator-saved fields within original shipment identity'}
            if name_ref:result['name_search_source']=name_ref
            if req['action'] in ('current','prepare'):
                if revision and job.get('operator_workcopy'):
                    result = receipt_for(db, revision)
                return workcopy(root, job, result, create=req['action'] == 'prepare')
            if req['action']!='resume':raise MvpError('INPUT_INVALID','回传仅支持prepare/current/resume')
            submitted=Path(req['submitted_file']).resolve(strict=True);subsha=digest(submitted)
            supplement = req.get('supplemental_sha256')
            if supplement is not None and (not job.get('operator_workcopy') or subsha != supplement):
                raise MvpError('SOURCE_CHANGED', '补充结果未通过固定摘要核验')
            receipt_key = 'supplement:' + subsha if supplement else subsha
            receipt=db.execute('SELECT payload FROM review_submissions WHERE sha=?',(receipt_key,)).fetchone()
            if receipt:
                previous = json.loads(receipt[0])
                if previous['revision'] == revision:
                    previous = workcopy(root, job, previous, create=True)
                return {**previous,'idempotent':True,'current_revision':revision}
            if req.get('expected_revision')!=revision or req.get('expected_reference_sha256')!=sha:raise MvpError('TASK_CONFLICT','旧版回传，需以当前版本重新核对')
            supplement_source = checked_supplement(root, job, path, submitted, subsha) if supplement else None
            if submitted.with_name('~$'+submitted.name).exists():raise MvpError('TASK_CONFLICT','回传表正在编辑')
            original=read_book(path);returned=read_book(submitted)
            baseline = original
            if job.get('operator_workcopy') and not supplement:
                if len(returned['sheets']) != len(original['sheets']) or not returned['sheets'][0]['rows']:
                    raise MvpError('TASK_CONFLICT','确认表缺少原有工作表或商品表头')
                normalize_added_columns(original,returned)
                previous = editor_baseline(db, job, returned, revision, path)
                if previous != path:
                    baseline = read_book(previous)
            manually_touched = {address for address, in db.execute('SELECT DISTINCT address FROM manual_decisions')} if supplement else set()
            historical = supplement_source and supplement_source.get('role') == CONFIRMED_REVIEW_ROLE
            quarantine = []
            if historical:
                returned, quarantine = confirmed_review_fields(original, returned, job, manually_touched, name_rows)
            website = supplement_source and supplement_source.get('role') == WEBSITE_MATERIAL_ROLE
            supplemental_fields = {'R'} if website else CONFIRMED_REVIEW_FIELDS if historical else SUPPLEMENT_FIELDS
            if supplement and not historical and not website and (not revision or not receipt_for(db, revision).get('operator_submission_accepted')):
                supplemental_fields = supplemental_fields | {IP_COLUMN}
            if len(original['sheets'])!=len(returned['sheets']):raise MvpError('TASK_CONFLICT','工作表数量变化')
            changes={};issues=quarantine;typed_decisions={};clear=req.get('clear_cells',[])
            editable = IP_EDITABLE if job.get('has_ip') else EDITABLE
            if (not isinstance(clear, list) or any(not isinstance(x, str)
                    or not re.fullmatch('[A-Z]+[0-9]+', x)
                    or x.rstrip('0123456789') not in editable for x in clear)):
                raise MvpError('INPUT_INVALID','清空地址必须为可编辑业务格列表')
            for a,b,current in zip(baseline['sheets'],returned['sheets'],original['sheets']):
                business_sheet = a['name'] == job['sheet']
                actual = {row['row']: row for row in b['rows']}
                expected = {row['row']: row for row in a['rows']}
                if a['name'] != b['name'] or a['merges'] != b['merges'] or any(
                        row['row'] not in expected and (row['values'] or row['formulas']) for row in b['rows']):
                    raise MvpError('TASK_CONFLICT','表结构或行序变化')
                if not job.get('operator_workcopy') and list(expected) != list(actual):
                    raise MvpError('TASK_CONFLICT', '表结构或行序变化')
                current_rows = {row['row']: row for row in current['rows']}
                for r in a['rows']:
                    s = actual.get(r['row'], {'values': {}, 'types': {}, 'formulas': {}})
                    latest = current_rows[r['row']]
                    if r['formulas']!=s['formulas']:raise MvpError('TASK_CONFLICT','公式变化，拒绝覆盖')
                    for col in set(r['values'])|set(s['values']):
                        new=s['values'].get(col,'');address=col+str(r['row'])
                        if job.get('operator_workcopy') and col in r['formulas']:
                            continue
                        same = (equal_cell(r, s, col, weight_sheet=not business_sheet)
                                if job.get('operator_workcopy') else new == r['values'].get(col, ''))
                        if same:
                            continue
                        if not business_sheet or r['row']==1 or col not in editable or col in r['formulas']:raise MvpError('TASK_CONFLICT','原始字段或箱重变化：'+address)
                        if not r['values'].get('C')and r['row']not in name_rows:raise MvpError('TASK_CONFLICT','辅助行不是商品行：'+address)
                        latest_value = latest['values'].get(col, '')
                        if supplement and (col not in supplemental_fields or latest_value
                                           or address in manually_touched or not new):
                            continue
                        if job.get('operator_workcopy') and latest_value == new:
                            continue
                        if baseline is not original and latest_value != r['values'].get(col, ''):
                            issues.append({'cell':address,'reason':'该字段已有较新结果，保留现值，请核对最新编辑副本'})
                            continue
                        if not new and address not in clear:issues.append({'cell':address,'reason':'空格未明确清空，保留当前值'});continue
                        if col == IP_COLUMN and new and (not valid_ip(new) or s['types'].get(col) not in {'s', 'inlineStr', 'str'}):
                            issues.append({'cell': address, 'reason': 'IP须为名称文本'})
                            continue
                        if col in 'UX' and new:
                            try:
                                n=Decimal(str(new));assert n.is_finite() and n>0
                            except (InvalidOperation,AssertionError):issues.append({'cell':address,'reason':'数量或盒规须为正数'});continue
                            typed_decisions[address]={'quantity_policy':QUANTITY_POLICY,
                                'adoption_state':'source_checked' if positive_integer(new) else 'pending_fraction',
                                'meaning':'actual_physical_boxes' if col=='U' else 'customs_content_count'}
                        if col=='V' and new:
                            try:
                                decimal_value=Decimal(str(new));numeric=decimal_value.is_finite() and decimal_value>0
                            except InvalidOperation:numeric=False
                            if numeric:
                                typed_decisions[address]={'quantity_policy':QUANTITY_POLICY,'adoption_state':'pending_unit' if positive_integer(new) else 'pending_fraction','legacy_numeric':True}
                            else:
                                try: relations=check_packaging(new)
                                except ValueError as exc:issues.append({'cell':address,'reason':str(exc)});continue
                                typed_decisions[address]={'quantity_policy':QUANTITY_POLICY,'adoption_state':'source_checked','packaging_relations':relations}
                        if address in typed_decisions:
                            typed_decisions[address]['scope']={'sheet':a['name'],'row':r['row'],
                                **{k:r['values'].get(c,'') for k,c in [('code','C'),('ja','J'),('qty','K'),('carton','A')]}}
                        if col=='E' and new and not str(new).startswith(('http://','https://')):issues.append({'cell':address,'reason':'图片格只接收HTTP链接'});continue
                        if col=='W' and new and new not in ('是','否','盲盒','盲抽','非盲盒','非盲抽'):issues.append({'cell':address,'reason':'盲抽标记不明确'});continue
                        changes[address]=str(new)
            if digest(submitted)!=subsha or digest(path)!=sha:raise MvpError('SOURCE_CHANGED','核对期间文件变化')
            if job.get('operator_workcopy') and not changes and not issues and (revision or supplement):
                previous = receipt_for(db, revision) if revision else result
                if supplement or previous.get('operator_submission_accepted') and previous.get('status') != 'partial':
                    return {**workcopy(root, job, previous, create=True), 'idempotent': True}
            destination=root/f'运营回传_{revision+1:03d}.xlsx'
            overlay_changes = ({'AA1': IP_HEADER, **changes}
                               if not revision and job.get('legacy_ip_header') else changes)
            if destination.exists():
                # Interrupted publication: only reuse the exact expected overlay.
                temp=root/f'recovery-{uuid.uuid4().hex}.xlsx';overlay(path,temp,job['sheet'],overlay_changes)
                try:
                    if read_book(temp)['sheets']!=read_book(destination)['sheets']:raise MvpError('TASK_CONFLICT','既有输出内容不同')
                    with zipfile.ZipFile(temp) as a,zipfile.ZipFile(destination) as b:
                        if a.namelist()!=b.namelist() or any(a.read(n)!=b.read(n) for n in a.namelist()):raise MvpError('TASK_CONFLICT','既有输出部件变化')
                finally:temp.unlink()
            else:overlay(path,destination,job['sheet'],overlay_changes)
            if digest(path)!=sha or digest(submitted)!=subsha:raise MvpError('SOURCE_CHANGED','发布前来源已变化，保留待核输出')
            outsha=digest(destination)
            result.update(status='partial' if issues else 'saved',revision=revision+1,reference_sha256=outsha,business_files=[str(destination)],accepted_cells=len(changes),issues=issues,operator_submission_accepted=True)
            result['reviewed_source'].update(path=str(destination),sha256=outsha,version='operator-return-'+str(revision+1))
            if supplement:
                previous = receipt_for(db, revision) if revision else {}
                result['operator_submission_accepted'] = bool(previous.get('operator_submission_accepted'))
                result['issues'].extend(previous.get('issues', []))
                result['status'] = ('partial' if result['issues'] else
                                    'saved' if result['operator_submission_accepted'] else 'ready')
                result['supplemental_source'] = supplement_source
            if name_data:
                result['name_search_source']=revise_name_map(name_ref,name_data,destination,changes,root,revision+1,
                                                            supplemental=bool(supplement))
            with db:
                for address,value in ({} if supplement else changes).items():db.execute('INSERT INTO manual_decisions VALUES(?,?,?,?)',(revision+1,address,value,json.dumps({'submitted_file':str(submitted),'sha256':subsha,'source_cell':address,'scope':'operator_return_not_professional_approval',**typed_decisions.get(address,{})},ensure_ascii=False)))
                db.execute('UPDATE review_state SET revision=?,path=?,sha=? WHERE id=1',(revision+1,str(destination),outsha))
                db.execute('INSERT INTO review_submissions VALUES(?,?)',(receipt_key,json.dumps(result,ensure_ascii=False)))
            return workcopy(root, job, result, create=True)
        finally:db.close()
