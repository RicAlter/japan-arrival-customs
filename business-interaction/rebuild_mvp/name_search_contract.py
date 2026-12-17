"""Pinned row mapping for consumers; no code/YD-based row merging."""
from pathlib import Path
from copy import deepcopy
from .service import MvpError,load_json,save_json,digest
from .name_search import SCHEMA,POLICY,MAP
from .xlsxio import read_book

def read(ref,path):
    if not isinstance(ref,dict)or set(ref)!={'schema','path','sha256'}or ref['schema']!=SCHEMA:
        raise MvpError('CONFIG_INVALID','Expected explicit name_search_source schema/path/SHA')
    p=Path(ref['path'])
    if not p.is_file()or digest(p)!=ref['sha256']:raise MvpError('SOURCE_CHANGED','Name-search source changed')
    data=load_json(p)
    if data.get('schema')!=SCHEMA or data.get('policy')!=POLICY or data.get('output',{}).get('sha256')!=digest(path):
        raise MvpError('SOURCE_CHANGED','Name row map is not bound to this workbook version')
    book=read_book(path);sheets={s['name']:{r['row']:r for r in s['rows']}for s in book['sheets']}
    seen=set();ids=set()
    for row in data['rows']:
        if set(row.get('protected',{}))!={'A','C','J','K'}or set(row.get('bound_fields',{}))!=set(MAP.values()):
            raise MvpError('CONFIG_INVALID','Name row binding fields incomplete')
        if not __import__('re').fullmatch('[0-9a-f]{64}',str(row.get('row_id','')))or not isinstance(row['output_row'],int)or row['output_row']<2:
            raise MvpError('CONFIG_INVALID','Name row identity invalid')
        if not(row['protected'].get('C')or row['protected'].get('J')):
            raise MvpError('CONFIG_INVALID','Name map cannot authorize an auxiliary row')
        pos=(row['output_sheet'],row['output_row'])
        if pos in seen or row['row_id']in ids:raise MvpError('TASK_CONFLICT','Duplicate name row identity/map')
        seen.add(pos);ids.add(row['row_id'])
        actual=sheets.get(pos[0],{}).get(pos[1])
        if not actual:raise MvpError('SOURCE_CHANGED','Name row missing from workbook')
        for col,value in {**row['protected'],**row['bound_fields']}.items():
            if str(actual['values'].get(col,''))!=str(value):
                raise MvpError('SOURCE_CHANGED','Name row cell differs: '+col+str(pos[1]))
    return data

def rowmap(data,sheet):return {r['output_row']:r for r in data['rows']if r['output_sheet']==sheet}

def write_immutable(path,data):
    path=Path(path)
    if path.exists():
        if load_json(path)!=data:raise MvpError('SOURCE_CHANGED','Existing name-map revision differs')
    else:save_json(path,data)
    return {'schema':SCHEMA,'path':str(path),'sha256':digest(path)}

def revise(parent,data,destination,changes,root,revision,*,supplemental=False):
    result=deepcopy(data);book=read_book(destination)
    values={s['name']:{r['row']:r['values']for r in s['rows']}for s in book['sheets']}
    for row in result['rows']:
        current=values[row['output_sheet']][row['output_row']]
        touched={col for col in row['bound_fields']if col+str(row['output_row'])in changes}
        for col in row['bound_fields']:row['bound_fields'][col]=str(current.get(col,''))
        if touched&{'F','G','Q'}:
            row['status']='needs_recheck'
            for f in ['sku','image_url']:
                if f in row['fields']:row['fields'][f]['state']='needs_recheck'
        inverse={'F':'name','G':'specification','Q':'yd','E':'image_url','H':'purchase_price','P':'channel','N':'category','S':'material_reference'}
        for col in touched:
            f=inverse[col];row['fields'][f]={'state':'needs_recheck' if supplemental else 'manual_return','value':current.get(col,''),
                 'evidence':[{'source':'local_library_supplement' if supplemental else 'operator_return','revision':revision,'row_id':row['row_id'],'cell':col+str(row['output_row'])}]}
    result.update(output={'path':str(destination),'sha256':digest(destination)},parent=parent,review_revision=revision)
    suffix = '.json.gz' if Path(parent['path']).suffix == '.gz' else '.json'
    return write_immutable(Path(root) / (f'name-search-review-{revision:03d}' + suffix), result)

def current_ref(db,job,revision):
    if not job.get('name_search_source'):return None
    if revision==0:return job['name_search_source']
    for payload, in db.execute('SELECT payload FROM review_submissions'):
        value=__import__('json').loads(payload)
        if value.get('revision')==revision:
            ref=value.get('name_search_source')
            if ref:return ref
    raise MvpError('SOURCE_CHANGED','Current review name-source receipt missing')
