"""Source-bound name gap completion. No model or network calls.

Queries retrieve candidates; only original-name, reviewed-name or explicit
SKU/code evidence can authorize per-field adoption. Original text is immutable.
"""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import json,re
from urllib.parse import urlsplit
from .sources import norm,code,known,source_entries,_iter_records,_identity_keys,SourceError
from .matching import _ref,_choose,_price,_price_eligible,_is_active,_issue,_order_scope
from .strict_flow import _common_main_field, product_card_material_reference
from .storage import identity
from .service import digest,save_json,load_json,MvpError

SCHEMA='arrival-name-search-evidence/1'
POLICY='name-gap-completion/20261117.1'
TARGETS=('name','specification','yd','sku','purchase_price','channel','image_url','category','material_reference')
MAP={'name':'F','specification':'G','purchase_price':'H','channel':'P','yd':'Q','image_url':'E','category':'N','material_reference':'S'}

def enabled(config):
    p=load_json(config['policy'])
    settings=p.get('name_search_completion',{})
    if not isinstance(settings,dict)or set(settings)-{'enabled','version'}:
        raise MvpError('CONFIG_INVALID','Invalid name-search policy')
    if not isinstance(settings.get('enabled',False),bool):
        raise MvpError('CONFIG_INVALID','Name-search enabled must be boolean')
    if settings.get('enabled')and settings.get('version')!=POLICY:
        raise MvpError('CONFIG_INVALID','Unknown name-search rule revision')
    return settings.get('enabled',False)

def key(value):
    text=norm(value)
    # An explicit version marker is not a count suffix.
    if re.search(r'(?:\bver(?:sion)?|\bvol|\bv|版本|第)\s*\d+$',text,re.I):
        return text
    result=re.sub(r'[0-9]+$','',text).rstrip()
    return result or text

def url_value(value):
    try:
        p=urlsplit(str(value).strip())
        return str(value).strip()if p.scheme in {'http','https'}and p.hostname and not p.username and not p.password else None
    except ValueError:return None

def rid(record):return (record['source_id'],record['sheet'],record['row'])

def collect(config):
    audit={'field_maps':[],'skipped_sheets':[]};records=[];sources=[]
    roles={'business_summary','purchase_list','order_detail','purchase_order'}
    library_cards = defaultdict(list)
    for c,meta in source_entries((s for s in config['sources'] if s['role'] in roles),config.get('product_library'), source_id=config.get('supplement_source_id')):
        if meta['role'] == 'product_card' and c.get('library_path'):
            for record in _iter_records(c, meta, audit):
                fields = record['fields']
                if known(fields.get('yd')) and known(fields.get('material')):
                    library_cards[fields['yd']].append(record)
            continue
        if meta['role'] not in roles:continue
        meta={k:v for k,v in meta.items() if k not in ('bytes','allowed_fields')}
        sources.append(meta)
        for record in _iter_records(c,meta,audit):
            records.append(record)
    purchase=[r for r in records if r['role']in {'purchase_list','order_detail'}]
    scoped,_=_order_scope(purchase,[r for r in records if r['role']=='purchase_order'])
    replacements={rid(r):r for r in scoped}
    records=[replacements.get(rid(r),r)for r in records]
    return {'sources':sources,'records':records,'audit':audit,'library_cards':dict(library_cards)}

def trusted(row,field):
    value=row['values'].get(field)
    if field in row.get('native_preserved_fields',[]):return value
    if (not known(value)and not(field=='purchase_price'and str(value).strip()in {'0','0.0','0.00'}))or field in row.get('review_candidates',{}):return None
    refs=row.get('evidence',{}).get(field,[])
    if not refs or any(e.get('provisional')or e.get('scope',{}).get('provisional')for e in refs):return None
    return value

def descriptor(r):
    f=r['fields']
    spec=f.get('sku_name')or f.get('specification')or ''
    return key(f.get('name','')),key(spec)

def scope_conflict(row,r):
    f=r['fields'];conflicts=r.get('scope',{}).get('duplicate_field_conflicts',{})
    if any(k in conflicts for k in ('name','sku_name','specification','code','sku','yd')):return True
    spec=trusted(row,'specification')
    if spec and (f.get('sku_name')or f.get('specification'))and key(spec)!=descriptor(r)[1]:return True
    yd=trusted(row,'yd')
    if yd and known(f.get('yd'))and norm(yd)!=norm(f['yd']):return True
    return False

def main_lookup_text(r):
    value=norm(r['fields'].get('code'))
    return value if r['role']=='business_summary'and value and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.\-/]*',value)else''

class Index:
    def __init__(self,records):
        self.records=records;self.codes=defaultdict(list);self.names=defaultdict(list)
        self.products=defaultdict(list);self.anchors=defaultdict(list)
        for position,r in enumerate(records):
            self.anchors[rid(r)].append((position,r))
            if r['role']=='purchase_order':continue
            f=r['fields']
            for c in _identity_keys(f)[0]:self.codes[c].append(r)
            names={key(f.get(x))for x in ('name','ja','lookup_text','sku_name')if known(f.get(x))}
            if main_lookup_text(r):names.add(key(main_lookup_text(r)))
            for n in names:self.names[n].append(r)
            p,s=descriptor(r)
            if p and s:self.products[p].append(r)
        from .japanese_search import compact
        self.compact_names=[(compact(n),items) for n,items in self.names.items()]

    def original(self,row):
        text=norm(row['raw'].get('ja'));k=key(text);proven={};candidates={}
        def add(r,proof):
            candidates[rid(r)]=r
            if proof:proven[rid(r)]=(r,proof)
        for r in self.names.get(k,[]):
            f=r['fields'];p,s=descriptor(r)
            # Explicit original-language alias is an independent identity anchor.
            if main_lookup_text(r)and key(main_lookup_text(r))==k:
                add(r,'main_complete_lookup_exact')
            elif any(known(f.get(n))and key(f[n])==k for n in ('ja','lookup_text')):
                add(r,'original_language_exact')
            elif r['role']=='business_summary':
                add(r,'main_complete_name_exact')
            elif key(f.get('name'))==k:
                # A group title alone cannot select one of its SKU variants.
                add(r,'complete_name_contains_spec'if not s or k.endswith(s)else None)
            else:add(r,None)
        # Source-led segmentation: every character must be explained by product
        # and descriptor, allowing only the approved terminal digits and space.
        for i in range(1,len(text)+1):
            prefix=text[:i]
            if prefix not in self.products:continue
            rest=text[i:];rest=re.sub(r'^[0-9]+','',rest).strip()
            for r in self.products[prefix]:
                if key(rest)==descriptor(r)[1]:add(r,'complete_product_spec_pair')
        p=trusted(row,'name');s=trusted(row,'specification')
        if p:
            for r in self.names.get(key(p),[]):
                rp,rs=descriptor(r)
                if rp==key(p)and ((s and rs==key(s))or not rs):
                    add(r,'confirmed_name_spec')
                else:add(r,None)
        for r in self.query(text):candidates.setdefault(rid(r),r)
        return list(proven.values()),list(candidates.values())

    def query(self,query):
        result={}
        text=key(query)
        from .japanese_search import compact
        compact_query=compact(text)
        for r in self.names.get(text,[]):result[rid(r)]=r
        # Approximate retrieval is always unadopted, never an identity proof.
        if not result:
            for cn,records in self.compact_names:
                if len(compact_query)>=4 and (compact_query in cn or len(cn)>=4 and cn in compact_query):
                    for r in records:result[rid(r)]=r
        return list(result.values())

def same_scope(records,require_product=False):
    """No choosing between different SKU descriptors/explicit pack versions."""
    products={descriptor(r)[0]for r in records if descriptor(r)[0]}
    if require_product and len(products)>1:
        codes=[_identity_keys(r['fields'])[0]for r in records]
        if not codes or not set.intersection(*codes):return False
    specs={descriptor(r)[1]for r in records if descriptor(r)[1]}
    packs={norm(r.get('scope',{}).get('packaging_unit'))for r in records if r.get('scope',{}).get('packaging_unit')}
    versions={norm(r['fields'].get('product_version'))for r in records if r['fields'].get('product_version')}
    return len(specs)<=1 and len(packs)<=1 and len(versions)<=1

def clear_candidate(row,field):
    if field in row.get('review_candidates',{}):
        row.setdefault('superseded_review_candidates',{})[field]=row['review_candidates'].pop(field)
        row['values'].pop(field,None);row['evidence'].pop(field,None)

def unique(row,target,records,source_field=None):
    field=source_field or target
    if target=='image_url'and row.get('original_image_preserved'):return
    available=[r for r in records if known(r['fields'].get(field))]
    if not available:return
    if target=='image_url':
        available=[r for r in available if url_value(r['fields'][field])]
    if not available:return
    groups={norm(r['fields'][field])for r in available}
    current=trusted(row,target)
    if current is not None:
        if any(norm(current)!=x for x in groups):
            row.setdefault('name_search_conflicts',[]).append({'field':target,'preserved':current,
                'candidates':[_ref(r,field)for r in available]})
        return
    if len(groups)>1:
        _issue(row,'NAME_FIELD_CONFLICT',target,'名称补查有不同值，未选首条',
               [{'value':r['fields'][field],'source':_ref(r,field)}for r in available])
        return
    clear_candidate(row,target)
    _choose(row,target,available,source_field=field,prefer_source_priority=False)

def adopt(row,records):
    active=[r for r in records if _is_active(r)]
    main=[r for r in records if r['role']=='business_summary']
    purchase=[r for r in active if r['role']in {'purchase_list','order_detail'}]
    for target in ('name','specification','category','material_reference','yd','sku','channel','image_url'):
        field='sku_name'if target=='specification'else target
        main_field='specification'if target=='specification'else'material'if target=='material_reference'else target
        supplied=[r for r in main if known(r['fields'].get(main_field))]
        if supplied:unique(row,target,supplied,main_field)
        else:
            sources=purchase
            if target=='specification':
                # Both aliases retain their actual source coordinates.
                supplied=[r for r in sources if known(r['fields'].get('sku_name'))]
                if supplied:unique(row,target,supplied,'sku_name')
                else:unique(row,target,sources,'specification')
            else:unique(row,target,sources)
    if trusted(row,'purchase_price')is None:
        main_price=[r for r in main if known(r['fields'].get('price'))and _is_active(r)]
        if main_price:
            clear_candidate(row,'purchase_price')
            _common_main_field(row,'purchase_price',[r for r in main if _is_active(r)])
        if trusted(row,'purchase_price')is None and not any(i.get('field')=='purchase_price'and i.get('code')in {'FIELD_CONFLICT','NAME_FIELD_CONFLICT','MAIN_RECORD_PARTIAL','PRICE_BASIS_MISSING'}for i in row['issues']):
            eligible=[r for r in purchase if _price_eligible(r)]
            if eligible:
                clear_candidate(row,'purchase_price')
                _price(row,eligible,bool(main))
    # Clear only issues whose own fields were actually resolved.
    retained=[]
    for i in row['issues']:
        if i.get('code')in {'FIELD_MISSING','PRODUCT_UNMATCHED'}and (
            trusted(row,i.get('field'))is not None or i.get('field')=='identity'and records):
            row.setdefault('resolved_issues',[]).append({**i,'resolution':'source_proven_name_completion'})
        else:retained.append(i)
    row['issues']=retained

def complete_card_reference(row, cards, ambiguous):
    yd = trusted(row, 'yd')
    if not yd or yd not in cards or ambiguous or 'material_reference' in row.get('native_preserved_fields', []):
        return
    if (any(issue.get('field') in {'identity', 'yd'} and 'CONFLICT' in issue.get('code', '') for issue in row['issues'])
            or any(item.get('field') == 'yd' for item in row.get('name_search_conflicts', []))):
        return
    if product_card_material_reference(row, cards[yd]):
        for ref in row['evidence']['material_reference']:
            ref['scope']['reference_stage'] = 'final_verified_yd'


def apply(rows,pool,queries=None):
    index=Index(pool['records']);queries=queries or {}
    result=deepcopy(rows)
    for row in result:
        row.setdefault('values',{});row.setdefault('evidence',{});row.setdefault('issues',[])
        original_values=deepcopy(row['values'])
        selected={};proofs={};candidates={}
        incoming=code(row['raw'].get('code'))
        for r in index.codes.get(incoming,[])if incoming else []:
            if not scope_conflict(row,r):
                selected[rid(r)]=r;proofs[rid(r)]='explicit_code'
        # Main matching can have resolved a PCS/alias which links procurement.
        main_refs={tuple(e.get(k)for k in ('source_id','sheet','row'))for e in row.get('matching',{}).get('basis',[])}
        anchored=[r for _,r in sorted(pair for ref in main_refs for pair in index.anchors.get(ref,()))]
        linked=set()
        for r in anchored:linked.update(_identity_keys(r['fields'])[0]);selected[rid(r)]=r;proofs[rid(r)]='existing_match_basis'
        for c in linked:
            for r in index.codes.get(c,[]):
                if not scope_conflict(row,r):selected[rid(r)]=r;proofs[rid(r)]='explicit_linked_code'
        dg=[]
        if incoming and trusted(row,'yd'):
            dg=[r for r in index.codes.get('DG'+incoming,[])if norm(r['fields'].get('yd'))==norm(trusted(row,'yd'))and not scope_conflict(row,r)]
            # Preserve the existing DG+confirmed-YD picture rule; it does not
            # promote those observations into a general procurement-price link.
            unique(row,'image_url',dg)
            unique(row,'sku',dg)
        code_records=list(selected.values())
        # Code evidence is authoritative only within a unique descriptor scope.
        code_ambiguous=bool(code_records)and not same_scope(code_records)
        if not code_ambiguous:adopt(row,code_records)
        proven,near=index.original(row)
        for r in near:candidates[rid(r)]=r
        for r,proof in proven:
            if not scope_conflict(row,r):selected[rid(r)]=r;proofs[rid(r)]=proof
        name_anchors=[r for r,proof in proven if not scope_conflict(row,r)]
        name_linked=set()
        if name_anchors and same_scope(name_anchors,require_product=True):
            for r in name_anchors:name_linked.update(_identity_keys(r['fields'])[0])
            anchor_specs={descriptor(r)[1]for r in name_anchors if descriptor(r)[1]}
            for linked_code in name_linked:
                for r in index.codes.get(linked_code,[]):
                    if scope_conflict(row,r):continue
                    if descriptor(r)[1]and anchor_specs and descriptor(r)[1]not in anchor_specs:continue
                    selected[rid(r)]=r;proofs.setdefault(rid(r),'source_proven_name_code_bridge')
        for q in queries.get(row['row_id'],[]):
            for r in index.query(q['query_zh']):
                candidates[rid(r)]=r
                # A new translation never self-authorizes its unique hit.
                if any(code(r['fields'].get(k))in linked|({incoming}if incoming else set())for k in ('code','sku'))and not scope_conflict(row,r):
                    selected[rid(r)]=r;proofs[rid(r)]='query_with_independent_code'
        records=list(selected.values())
        ambiguous=code_ambiguous or not same_scope(records,require_product=not bool(code_records or name_linked))
        if ambiguous:
            _issue(row,'NAME_IDENTITY_CONFLICT','identity','来源商品规格或包装不一致，未用名称绕过冲突')
        else:adopt(row,records)
        if records and not ambiguous and any(trusted(row,f)is not None for f in ('name','yd','sku')):
            row.setdefault('matching',{})['name_completion_path']='source_proven_name_completion'
            if row['matching'].get('path')=='unresolved':row['matching']['path']='name_completion'
        for field in TARGETS:
            if field in row.get('review_candidates',{}):continue
            refs=row.get('evidence',{}).get(field,[])
            if refs and row['values'].get(field)!=original_values.get(field):
                for e in refs:e.setdefault('scope',{}).update(name_search_policy=POLICY,identity_proven=True)
        complete_card_reference(row, pool.get('library_cards', {}), ambiguous)
        row['name_search']={'policy':POLICY,'original_query':row['raw'].get('ja',''),'comparison_key':key(row['raw'].get('ja','')),
            'queries':deepcopy(queries.get(row['row_id'],[])),
            'image_code_proofs':[{'record':list(rid(r)),'kind':'DG_plus_confirmed_YD_picture_only'}for r in dg],
            'status':'conflict'if ambiguous else'resolved_with_gaps'if records else'candidates_only'if candidates else'not_found',
            'proofs':[{'record':list(k),'kind':v}for k,v in sorted(proofs.items())],
            'candidate_records':[deepcopy(r)for _,r in sorted(candidates.items())],
            'selected_records':[]if ambiguous else[deepcopy(r)for _,r in sorted(selected.items())],
            'fields':{f:{'value':row['values'].get(f),'state':'preserved'if f in row.get('native_preserved_fields',[])else'candidate'if f in row.get('review_candidates',{})else'adopted'if trusted(row,f)is not None else'conflict'if any(i.get('field')==f and 'CONFLICT'in i.get('code','')for i in row['issues'])else'missing',
                         'evidence':deepcopy(row.get('evidence',{}).get(f,[]))}for f in TARGETS}}
    return result

def requests(rows,job,queries):
    out=[]
    for r in rows:
        # Ask only where there is no reliable local name and further gaps remain.
        if known(trusted(r,'name'))or queries.get(r['row_id']):continue
        original=norm(r['raw'].get('ja'))
        if not original:continue
        ident=identity([job['task_id'],r['row_id'],original,POLICY])
        out.append({'kind':'name_search_query','request_id':ident,'row_id':r['row_id'],
                    'original_japanese':r['raw']['ja'],'purpose':'Chinese retrieval terms only; not adopted facts'})
    return out

def query_responses(job,previous,responses):
    if not isinstance(responses,list):raise MvpError('INPUT_INVALID','responses must be a list')
    known_requests={x['request_id']:x for x in job.get('name_query_requests',[])}
    result=deepcopy(previous)
    for response in responses:
        if not isinstance(response,dict)or set(response)!={'request_id','row_id','original_japanese','query_zh','source'}:
            raise MvpError('INPUT_INVALID','Name query response fields invalid')
        req=known_requests.get(response['request_id'])
        if not req or any(response[k]!=req[k]for k in ('row_id','original_japanese')):
            raise MvpError('TASK_CONFLICT','Name query response is not bound to this shipment row')
        if not all(isinstance(response[k],str)and response[k].strip()and len(response[k])<=2000 for k in ('query_zh','source')):
            raise MvpError('INPUT_INVALID','Query and provenance are required')
        prior=[x for x in result.get(req['row_id'],[])if x.get('request_id')==req['request_id']]
        if prior and prior[0]!=response:raise MvpError('TASK_CONFLICT','Different response for completed query')
        if not prior:result.setdefault(req['row_id'],[]).append(deepcopy(response))
    return result

def file_queries(config,rows):
    result={}
    if not config.get('translation_file'):return result
    d=load_json(config['translation_file'])
    if d.get('schema')!='arrival-translations/1'or not isinstance(d.get('records'),list):
        raise MvpError('INPUT_INVALID','Invalid translation query input')
    for item in d['records']:
        if not isinstance(item,dict)or not isinstance(item.get('fields'),dict)or set(item['fields'])-{'name','specification'}:
            raise MvpError('INPUT_INVALID','Translation file contains non-query fields')
        if not item.get('source')or not item.get('japanese_name'):raise MvpError('INPUT_INVALID','Translation query lacks provenance')
        for r in rows:
            if code(item.get('code'))!=code(r['raw'].get('code'))or norm(item['japanese_name'])!=norm(r['raw'].get('ja')):continue
            if item.get('row_id')and item['row_id']!=r['row_id']:continue
            for f in ('name','specification'):
                q=item.get('fields',{}).get(f)
                if known(q):result.setdefault(r['row_id'],[]).append({'query_zh':str(q),'source':item['source'],
                     'source_file_sha256':digest(config['translation_file']),'original_japanese':item['japanese_name']})
    return result

def evidence(job,rows,export):
    offset=export.get('source_row_offset',0)
    from .xlsxio import read_book
    actual={s['name']:{r['row']:r['values']for r in s['rows']}for s in read_book(export['file'])['sheets']}
    return {'schema':SCHEMA,'task_id':job['task_id'],'policy':POLICY,'versions':job['versions'],
        'output':{'path':export['file'],'sha256':export['sha256']},'fields_do_not_authorize_quantity_or_tax':True,
        'rows':[{'row_id':r['row_id'],'sheet':r['sheet'],'source_row':r['source_row'],
                 'output_sheet':r['sheet'],'output_row':r['source_row']+offset,'original_picture_present':bool(r.get('original_image_preserved')),
                 'source_raw':deepcopy(r['raw']),
                 'protected':{c:str(actual[r['sheet']][r['source_row']+offset].get(c,''))for c in ('C','J','K','A')},
                 'bound_fields':{MAP[f]:str(actual[r['sheet']][r['source_row']+offset].get(MAP[f],''))for f in MAP},
                 **deepcopy(r['name_search'])}for r in rows]}

def display_candidates(rows,config):
    """Render only the already collected/scoped candidates; never rescan names."""
    if not (config.get('candidate_review')or{}).get('enabled'):return rows
    from .candidate_display import candidate_text
    from .quote_values import numeric_text,currency
    for row in rows:
        candidates=row['name_search']['candidate_records']
        for target,field in [('name','name'),('specification','sku_name'),('yd','yd'),('channel','channel'),('purchase_price','price')]:
            if row['values'].get(target)not in ('',None):continue
            options={}
            for r in candidates:
                f=r['fields'];sf=field
                if target=='specification'and not known(f.get(sf)):sf='specification'
                if target=='purchase_price':
                    sf='actual_price'if numeric_text(f.get('actual_price'))is not None else'price'
                    n=numeric_text(f.get(sf));c=currency(f.get('currency'))
                    if n is None or c is None or not _price_eligible(r):continue
                    value=n+('元'if c=='CNY'else'日元'if c=='JPY'else' '+c)
                else:
                    if not known(f.get(sf)):continue
                    value=f[sf]
                ref=_ref(r,sf)
                if target=='purchase_price':ref.update(currency=c,unit=f.get('unit'),packaging_unit=r.get('scope',{}).get('packaging_unit'))
                options.setdefault(value,[]).append(ref)
            if not options:continue
            note='待选'if target=='yd'else'采购候选'
            row.setdefault('review_candidates',{})[target]={'confirmed':False,'note':note,
                'options':[{'value':v,'evidence':refs}for v,refs in options.items()]}
            row['values'][target]=candidate_text(target,list(options),note)
            row['evidence'][target]=[r for refs in options.values()for r in refs]
            row['name_search']['fields'][target]={'state':'candidate','value':row['values'][target],'evidence':row['evidence'][target]}
    return rows
