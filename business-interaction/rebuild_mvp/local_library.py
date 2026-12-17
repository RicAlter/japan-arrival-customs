"""Versioned local source snapshots in a copy of the existing product library."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from .storage import canonical, identity
from .ip_fields import valid_ip


SCHEMA = 'arrival-mvp-local-library/1'
MASTER = 'business_summary'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def pinned(reference):
    path = Path(reference['path']).resolve(strict=True)
    if not path.is_file() or digest(path) != reference['sha256']:
        raise ValueError('SOURCE_CHANGED: 商品库或来源摘要不符：' + str(path))
    return path


def open_readonly(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    connection.execute('PRAGMA query_only=ON')
    return connection


def read_sources(reference):
    with closing(open_readonly(reference['path'])) as db:
        schema = db.execute("SELECT value FROM mvp_library_metadata WHERE key='schema'").fetchone()
        if schema != (SCHEMA,):
            raise ValueError('CONFIG_INVALID: 商品库匹配视图版本不兼容')
        return [json.loads(meta) for meta, in db.execute(
            'SELECT metadata FROM mvp_library_sources WHERE active=1 ORDER BY ordinal')]


def read_records(path, source_id, meta):
    with closing(open_readonly(path)) as db:
        for sheet, row, payload in db.execute('''
            SELECT p.sheet,p.source_row,v.payload FROM mvp_library_positions p
            JOIN mvp_library_values v ON v.value_sha=p.value_sha
            WHERE p.source_id=? ORDER BY p.ordinal
        ''', (source_id,)):
            record = json.loads(payload)
            record['scope']['source_version'] = meta['version']
            yield {**record, 'source_id': source_id, 'source_sha256': meta['sha256'],
                   'role': meta['role'], 'sheet': sheet, 'row': row}


def pointer(home):
    home = Path(home).resolve(strict=True)
    ref = json.loads((home/'active.json').read_text(encoding='utf8'))
    path = (home / ref['file']).resolve(strict=True)
    if ref.get('schema') != SCHEMA or path.parent != home / 'snapshots' or path.suffix != '.sqlite3':
        raise ValueError('CONFIG_INVALID: 本地商品库指针无效')
    return {'path': str(path), 'sha256': ref['sha256']}


def source_records(config, sha):
    from .sources import _iter_records, validate_source
    validate_source(config)
    source_id = f'SRC-{sha[:24]}-{config["role"]}'
    meta = {'source_id': source_id, 'sha256': sha, 'role': config['role'],
            'version': config.get('version', 'sha256:' + sha),
            'source_file': Path(config['path']).name, 'origin': 'local_sqlite'}
    audit = {'field_maps': [], 'skipped_sheets': []}
    records = _iter_records(config, meta, audit)
    return meta, records, audit


def initialize(db):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'catalogue_entries', 'source_workbook_observations', 'governance_confirmations'} <= tables:
        raise ValueError('CONFIG_INVALID: 需要现有统一商品资料库的副本')
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript('''
        CREATE TABLE IF NOT EXISTS mvp_library_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS mvp_library_sources(
            source_id TEXT PRIMARY KEY,role TEXT NOT NULL,active INTEGER NOT NULL,
            ordinal INTEGER NOT NULL,metadata TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS mvp_library_values(value_sha TEXT PRIMARY KEY,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS mvp_library_positions(
            source_id TEXT NOT NULL REFERENCES mvp_library_sources, sheet TEXT NOT NULL,
            source_row INTEGER NOT NULL,ordinal INTEGER NOT NULL,
            value_sha TEXT NOT NULL REFERENCES mvp_library_values,
            PRIMARY KEY(source_id,sheet,source_row));
    ''')
    db.execute('INSERT OR IGNORE INTO mvp_library_metadata VALUES (?,?)', ('schema', SCHEMA))


def normalized_payload(row):
    scope = {k:v for k,v in row['scope'].items() if k != 'source_version'}
    return canonical({'fields':row['fields'], 'columns':row['columns'], 'scope':scope})


def import_file(db, config, replace_master):
    path = Path(config['path'])
    checksum = digest(path)
    meta, records, audit = source_records({**config,'sha256':config.get('sha256') or checksum}, checksum)
    sid = meta['source_id']
    exists = db.execute('SELECT active FROM mvp_library_sources WHERE source_id=?',(sid,)).fetchone()
    if meta['role'] == MASTER:
        current = db.execute('SELECT source_id FROM mvp_library_sources WHERE role=? AND active=1',(MASTER,)).fetchone()
        if current and current != (sid,) and not replace_master:
            raise ValueError('CONFIG_INVALID: 更新主表必须通过 update-master')
    if exists and exists[0]:
        return {'source':meta,'status':'unchanged','rows':0,'new_values':0}
    order = db.execute('SELECT coalesce(max(ordinal),0)+1 FROM mvp_library_sources').fetchone()[0]
    if meta['role'] == MASTER:
        db.execute('UPDATE mvp_library_sources SET active=0 WHERE role=?',(MASTER,))
    if exists:
        db.execute('UPDATE mvp_library_sources SET active=1 WHERE source_id=?',(sid,))
        return {'source':meta,'status':'reactivated','rows':0,'new_values':0}
    db.execute('INSERT INTO mvp_library_sources VALUES (?,?,?,?,?)',(sid,meta['role'],1,order,canonical(meta)))
    columns = Counter()
    count = created = 0
    for count, row in enumerate(records,1):
        data = normalized_payload(row)
        key = hashlib.sha256(data.encode('utf8')).hexdigest()
        created += db.execute('INSERT OR IGNORE INTO mvp_library_values VALUES (?,?)',(key,data)).rowcount
        db.execute('INSERT INTO mvp_library_positions VALUES (?,?,?,?,?)',(sid,row['sheet'],row['row'],count,key))
        columns.update(row['fields'].keys())
    if not count:
        raise ValueError('INPUT_INVALID: 未识别可导入字段：' + path.name)
    if digest(path) != checksum:
        raise ValueError('SOURCE_CHANGED: 导入期间文件变化：' + path.name)
    return {'source':meta,'status':'imported','rows':count,'new_values':created,
            'fields':dict(columns),'skipped_sheets':audit['skipped_sheets']}


def statistics(db):
    from .name_search import descriptor
    from .sources import _identity_keys
    codes, names = defaultdict(set), defaultdict(set)
    fields, roles = Counter(), Counter()
    sql = '''SELECT s.role,v.payload FROM mvp_library_sources s
             JOIN mvp_library_positions p ON p.source_id=s.source_id
             JOIN mvp_library_values v ON v.value_sha=p.value_sha WHERE s.active=1'''
    for role, payload in db.execute(sql):
        row=json.loads(payload)
        source=row['fields']
        fields.update(source.keys())
        roles[role]+=1
        product, spec=descriptor(row)
        pack=row['scope'].get('packaging_unit') or ''
        if spec or pack:
            for key in _identity_keys(source)[0]:
                codes[key].add((spec,pack))
        if product and spec and source.get('sku'):
            names[(product,spec)].add(source['sku'])
    return {'rows_by_role':dict(roles),'field_observations':dict(fields),'coded_groups_with_spec':len(codes),
            'codes_with_multiple_spec_or_pack':sum(len(values)>1 for values in codes.values()),
            'name_spec_groups_with_multiple_sku':sum(len(values)>1 for values in names.values()),
            'distinct_observation_values':db.execute('SELECT count(*) FROM mvp_library_values').fetchone()[0]}


def build(base, sources, destination, *, replace_master=False, report=True, superseded_sources=()):
    source_path=pinned(base)
    target=Path(destination).resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('xb'):
        pass
    try:
        with closing(open_readonly(source_path)) as origin, closing(sqlite3.connect(target)) as db:
            origin.backup(db)
            initialize(db)
            with db:
                updates=[import_file(db,item,replace_master) for item in sources]
                db.executemany('UPDATE mvp_library_sources SET active=0 WHERE source_id=? AND role=?',
                               ((source_id, 'product_card') for source_id in superseded_sources))
            stats=statistics(db) if report else None
            if db.execute('PRAGMA quick_check').fetchone()!=('ok',) or db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('CONFIG_INVALID: 商品库候选完整性失败')
        if digest(source_path)!=base['sha256']:
            raise ValueError('SOURCE_CHANGED: 原库在整理期间发生变化')
        return {'schema':SCHEMA, 'library':{'path':str(target),'sha256':digest(target)},
                'previous_sha256':base['sha256'],'imports':updates,'statistics':stats}
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def activate(home, result):
    home=Path(home).resolve()
    database=pinned(result['library'])
    sources=read_sources(result['library'])
    if (result.get('schema')!=SCHEMA or database.parent!=home/'snapshots'
            or sum(row['role']==MASTER for row in sources)!=1):
        raise ValueError('CONFIG_INVALID: 只启用已验证的本地候选库')
    current=home/'active.json'
    if current.exists() and pointer(home)['sha256']!=result['previous_sha256']:
        raise ValueError('SOURCE_CHANGED: 本地商品库已有新版本')
    pending=home/('.active-'+uuid.uuid4().hex+'.json')
    pending.write_text(canonical({'schema':SCHEMA,'file':database.relative_to(home).as_posix(),
                                   'sha256':result['library']['sha256']}),encoding='utf8')
    pending.replace(current)
    return pointer(home)


@contextmanager
def writer(home):
    # Keep the historical marker as evidence if present; process lifetime owns the new lock.
    from .service import writer as process_writer
    with process_writer(home):
        yield


def update(home, sources, *, replace_master=False):
    home=Path(home).resolve()
    with writer(home):
        current=pointer(home)
        target=home/'snapshots'/('library-'+uuid.uuid4().hex+'.sqlite3')
        result=build(current,sources,target,replace_master=replace_master,report=False)
        if all(row['status']=='unchanged' for row in result['imports']):
            target.unlink()
            result['library']=current
        else:
            result['library']=activate(home,result)
        return result


REVIEW_FIELDS={'F':'name','G':'specification','N':'category','O':'material','P':'channel','Q':'yd',
               'H':'purchase_price','V':'packaging','AA':'ip'}
REUSABLE={'name','specification','category','material','channel','yd','ip'}


def review_key(values):
    from .sources import norm,code
    identifier=code(values.get('C'))
    japanese=norm(values.get('J'))
    return (identifier,japanese,norm(values.get('G'))) if identifier and japanese else None


def save_review(home, request):
    """Persist only cells already saved by R2, alongside the previous release."""
    from .xlsxio import read_book
    path=pinned(request['reviewed'])
    state=Path(request['review_db']).resolve(strict=True)
    if state.parent!=path.parent or state.name!='candidate.sqlite3':
        raise ValueError('CONFIG_INVALID: 缺少同任务的运营保存回执')
    with closing(open_readonly(state)) as db:
        revision, filename, checksum=db.execute('SELECT revision,path,sha FROM review_state WHERE id=1').fetchone()
        if (revision<1 or Path(filename).resolve()!=path or checksum!=request['reviewed']['sha256']):
            raise ValueError('SOURCE_CHANGED: 运营保存回执已变化')
        saved=list(db.execute('SELECT address,value,evidence FROM manual_decisions WHERE revision=?',(revision,)))
    if not saved:return {'status':'unchanged','saved':0}
    sheet=read_book(path)['sheets'][0]
    rows={row['row']:row['values'] for row in sheet['rows']}
    changes=[]
    for address,value,evidence in saved:
        column=address.rstrip('0123456789')
        field=REVIEW_FIELDS.get(column)
        if not field or (not value and field != 'ip'):continue
        values=rows[int(address[len(column):])]
        key=review_key(values)
        if not key or values.get(column, '') != value:continue
        evidence={'reviewed_sha256':checksum,'sheet':sheet['name'],'address':address,
                  'revision':revision,'submitted':json.loads(evidence)}
        changes.append((identity([checksum,address]),canonical(key),field,canonical(value),canonical(evidence)))
    if not changes:return {'status':'unchanged','saved':0}
    home=Path(home).resolve()
    with writer(home):
        current=pointer(home)
        with closing(open_readonly(pinned(current))) as db:
            if all(db.execute('SELECT 1 FROM governance_confirmations WHERE confirmation_id=?',(row[0],)).fetchone() for row in changes):
                return {'status':'unchanged','saved':0}
        target=home/'snapshots'/('library-'+uuid.uuid4().hex+'.sqlite3')
        result=build(current,[],target,report=False)
        from datetime import datetime, timezone
        with closing(sqlite3.connect(target)) as db,db:
            db.executemany('''INSERT OR IGNORE INTO governance_confirmations
                (confirmation_id,entity_key_json,field_name,value_json,evidence_json,confirmed_by,confirmed_at_utc,status)
                VALUES(?,?,?,?,?,?,?,?)''',
                [(*row,'operator_return',datetime.now(timezone.utc).isoformat(),'mvp_operator_saved') for row in changes])
        result['library']['sha256']=digest(target)
        return {'status':'saved','saved':len(changes),'library':activate(home,result)}


def apply_confirmations(reference, rows):
    from .sources import norm,code
    from .name_search import key
    candidates=defaultdict(lambda:defaultdict(dict))
    with closing(open_readonly(reference['path'])) as db:
        for raw_key,field,value,evidence in db.execute('''SELECT entity_key_json,field_name,value_json,evidence_json
                FROM governance_confirmations WHERE status='mvp_operator_saved' '''):
            identifier,japanese,spec=json.loads(raw_key)
            if field == 'ip':
                ip = json.loads(value)
                if not spec or (ip != '' and not valid_ip(ip)):
                    continue
            if field in REUSABLE:
                candidates[(identifier,japanese)][field].setdefault((spec,value),[]).append(json.loads(evidence))
    for row in rows:
        identifier,japanese=code(row['raw'].get('code')),norm(row['raw'].get('ja'))
        if not identifier or not japanese:continue
        fields=candidates.get((identifier,japanese),{})
        specs={spec for field, options in fields.items() if field != 'ip' for spec,_ in options}
        current=norm(row['values'].get('specification'))
        match_spec = ((current in specs if current else all(spec and key(spec) in key(japanese) for spec in specs))
                      and len(specs) <= 1)
        for field,options in fields.items():
            if field == 'ip':
                options = {(spec, value): evidence for (spec, value), evidence in options.items() if spec == current}
                if not current or not options or 'specification' in row.get('review_candidates', {}):
                    continue
            elif not match_spec:
                continue
            if any(issue.get('field')==field and 'CONFLICT' in issue.get('code','') for issue in row['issues']):
                continue
            current_value=row['values'].get(field)
            if len(options)!=1 or (current_value and all(norm(json.loads(value))!=norm(current_value) for _,value in options)):
                row['issues'].append({'field':field,'code':'LIBRARY_CONFIRMATION_CONFLICT','message':'商品库人工历史值冲突'})
                continue
            if current_value:
                continue
            (_,value),evidence=next(iter(options.items()))
            row['values'][field]=json.loads(value)
            row['evidence'][field]=[{'source':'saved_operator_return','value':json.loads(value),
                'source_sha256':item['reviewed_sha256'],'sheet':item['sheet'],
                'row':int(item['address'][len(item['address'].rstrip('0123456789')):]),
                'column':item['address'].rstrip('0123456789')} for item in evidence]


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=('inspect','preview','activate','update-master','supplement','save-review'))
    p.add_argument('--home',type=Path,required=True)
    p.add_argument('--config',type=Path)
    p.add_argument('--report',type=Path)
    a=p.parse_args()
    config=json.loads(a.config.read_text(encoding='utf-8-sig')) if a.config else {}
    if a.action=='inspect':
        reference=pointer(a.home)
        pinned(reference)
        result={'status':'ready','library':reference,'sources':read_sources(reference)}
    elif a.action=='preview':
        slot=a.home/'snapshots'/('library-'+uuid.uuid4().hex+'.sqlite3')
        result=build(config['base'],config['sources'],slot)
    elif a.action=='activate':
        with writer(a.home.resolve()):
            result=activate(a.home,config)
    elif a.action=='save-review':
        result=save_review(a.home,config)
    else:
        sources=config['sources']
        if a.action=='update-master' and [item['role'] for item in sources]!=[MASTER]:
            raise ValueError('INPUT_INVALID: 更新主表须提交唯一一份已确认主表')
        if a.action=='supplement' and any(item['role']==MASTER for item in sources):
            raise ValueError('INPUT_INVALID: 请选择主表更新入口')
        result=update(a.home,sources,replace_master=a.action=='update-master')
        result['status']='unchanged' if all(row['status']=='unchanged' for row in result['imports']) else 'saved'
    result.setdefault('status','saved')
    result.setdefault('business_files',[])
    data=json.dumps(result,ensure_ascii=False,indent=2)
    if a.report:
        with a.report.open('x',encoding='utf8') as out:
            out.write(data)
    print(data)


if __name__=='__main__':
    main()
