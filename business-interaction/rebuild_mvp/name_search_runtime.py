"""Checkpointed matching extension and recoverable, immutable publication."""
from copy import deepcopy
from pathlib import Path
import uuid
from . import SCHEMA
from .service import (MvpError,save_json,load_json,digest,verify_versions,public,row_semantics,summarize)
from .storage import identity
from . import name_search as N

NATIVE_FIELDS = {**N.MAP, 'material': 'O', 'website_material': 'R', 'pack_reference': 'T'}

def verify_evidence(job):
    ref=job.get('name_search_source')
    if ref and (not Path(ref['path']).is_file()or digest(ref['path'])!=ref['sha256']):
        raise MvpError('SOURCE_CHANGED','Name-search evidence changed')

def publish(root,batch,rows,job):
    """Write-ahead receipt pins the exact staged bytes before publishing."""
    from .xlsxio import write_book
    config=job['config'];signature=identity([row_semantics(rows),job['versions']])
    revision=int(job.get('name_export_revision',0))+1
    outfile=root/(config['batch_id']+'_基础资料匹配_无图片'+(''if revision==1 else'_'+str(revision).zfill(3))+'.xlsx')
    receipt=root/('matching-export-'+str(revision).zfill(3)+'.json')
    if receipt.exists():
        r=load_json(receipt)
        if r['signature']!=signature:raise MvpError('TASK_CONFLICT','Matching export receipt differs')
        target=outfile if outfile.exists()else Path(r['staging'])
        if not target.is_file()or digest(target)!=r['result']['sha256']:
            raise MvpError('SOURCE_CHANGED','Matching staged/published bytes changed')
        if target!=outfile:target.rename(outfile)
        return r['result'],revision
    if outfile.exists():raise MvpError('TASK_CONFLICT','Unregistered output exists; no overwrite')
    staging=root/('staged-'+uuid.uuid4().hex+'.xlsx')
    manifest={'schema':SCHEMA,'task_id':job['task_id'],'semantic_sha256':signature,
              'source_sha256':batch['source']['sha256'],'rules_sha256':digest(config['policy']),'preserve_original_images':True}
    from .xlsxio import read_book,HEADERS,col_letter
    source_book=read_book(config['input_file']);source_sheet=next(s for s in source_book['sheets']if s['name']==batch['sheet'])
    native=(not batch['metadata'].get('wholesale_pending') and source_sheet['rows'][0]['row']==1
            and [source_sheet['rows'][0]['values'].get(col_letter(i),'')for i in range(1,25)]==HEADERS)
    if native:
        from .review_return import overlay
        from .image_preservation import picture_rows
        import re
        changes={}
        originals={r['row']:r for r in source_sheet['rows']}
        for row in rows:
            original=originals[row['source_row']]
            for field,col in NATIVE_FIELDS.items():
                value=row['values'].get(field)
                if value in ('',None)or col in original['formulas']or original['values'].get(col,'')!='':continue
                if col=='H':value=re.sub(r'(?<=\d)\s*(?:日元|JPY|円)$','',str(value),flags=re.I)
                changes[col+str(row['source_row'])]=str(value)
        from .ip_fields import draft_changes
        changes.update(draft_changes(source_sheet['rows'], changes, {row['source_row']: row for row in rows}))
        if changes:overlay(config['input_file'],staging,batch['sheet'],changes)
        else:__import__('shutil').copyfile(config['input_file'],staging)
        member=source_sheet['path']
        result={'rows':len(rows),'columns':25,'ip_column':'AA','source_row_offset':0,'images':len(picture_rows(config['input_file'],member)),
                'weight_xml_preserved':True,'mode':'native_24_column_overlay'}
    else:
        result=write_book(config['input_file'],staging,rows,config['layout_contract'],manifest,
                          allow_pending_wholesale=config.get('allow_pending_wholesale', False))
    result.update(file=str(outfile),sha256=digest(staging))
    verify_versions(job)
    save_json(receipt,{'signature':signature,'staging':str(staging),'result':result})
    staging.rename(outfile)
    # Renderer previews are optional, local, and never used as source evidence.
    for suffix in ('.preview.png','.main.png','.detail.png','.weight.png'):
        preview=staging.with_suffix(suffix)
        if preview.is_file()and not outfile.with_suffix(suffix).exists():preview.rename(outfile.with_suffix(suffix))
    return result,revision

def execute(store,job,batch,collected,request):
    from .matching import match_batch
    from .candidate_pipeline import apply_candidates
    root=Path(job['config']['output']);config=job['config']
    job['name_search_enabled']=True
    base=store.get_checkpoint('name_base_matches')
    if base is None:
        # Defer only the old candidate scan; the pinned business policy is
        # validated unchanged before running code/PCS/exact-name matching.
        match_input = batch
        if config.get('supplement_source_id'):
            # Keep source-row coordinates; skip rows whose patchable fields are complete.
            # The native publisher overlays the subset on the full immutable workbook.
            patchable = set(NATIVE_FIELDS.values()) | {'AA'}
            eligible = [row for row in batch['rows'] if any(
                not row['original_row']['values'].get(col) and col not in row['original_row']['formulas']
                for col in patchable)]
            match_input = {**batch, 'rows': eligible}
        base=match_batch(match_input,collected,policy=load_json(config['policy']),defer_name_candidates=True)
        store.checkpoint('name_base_matches',base)
    pool=store.get_checkpoint('name_source_pool')
    if pool is None:
        pool=N.collect(config);store.checkpoint('name_source_pool',pool)
    from .xlsxio import read_book,HEADERS,col_letter
    native_book=read_book(config['input_file']);native_sheet=next(s for s in native_book['sheets']if s['name']==batch['sheet'])
    if native_sheet['rows'][0]['row']==1 and [native_sheet['rows'][0]['values'].get(col_letter(i),'')for i in range(1,25)]==HEADERS:
        for row in base:
            original=row['original_row'];row['native_preserved_fields']=[]
            for field,col in NATIVE_FIELDS.items():
                if col not in original['formulas']and original['values'].get(col,'')=='':continue
                row['values'][field]=original['values'].get(col,'')
                row['evidence'][field]=[{'source_id':'original_workbook','source_sha256':batch['source']['sha256'],'role':'japanese_batch',
                     'sheet':row['sheet'],'row':row['source_row'],'column':col,'value':original['values'].get(col,''),
                     'scope':{'adoption_kind':'preserved_original_cell','not_new_calculation':True}}]
                row['native_preserved_fields'].append(field)
    previous=store.get_checkpoint('name_query_responses')or {}
    if request.get('responses'):
        updated=N.query_responses(job,previous,request['responses'])
        if updated==previous and job.get('step')=='exported':
            verify_evidence(job);return public(job)
        previous=updated;store.checkpoint('name_query_responses',previous)
    from .image_preservation import picture_rows
    from .xlsxio import sheet_info
    member=next(s['path']for s in sheet_info(config['input_file'])if s['name']==batch['sheet'])
    occupied=picture_rows(config['input_file'],member)
    for row in base:row['original_image_preserved']=row['source_row']in occupied
    queries=N.file_queries(config,base)
    for rid,values in previous.items():queries.setdefault(rid,[]).extend(deepcopy(values))
    key=identity(queries)
    cached=store.get_checkpoint('name_completed')
    if cached and cached['queries_sha256']==key:rows=cached['rows']
    else:
        rows=N.apply(base,pool,queries)
        # Provisional display may add candidates but cannot become a new anchor.
        candidate_config={k:v for k,v in config.items()if k!='translation_file'}
        rows=N.display_candidates(rows,candidate_config)
        if config.get('product_library') and not config.get('supplement_source_id'):
            from .local_library import apply_confirmations
            apply_confirmations(config['product_library'],rows)
        store.checkpoint('name_completed',{'queries_sha256':key,'rows':rows})
    expected = [r['row_id'] for r in batch['rows']]
    if config.get('supplement_source_id'):
        selected = {r['row_id'] for r in base}
        expected = [rid for rid in expected if rid in selected]
    if [r['row_id'] for r in rows] != expected:
        raise MvpError('TASK_CONFLICT','Name completion changed shipment identity/order')
    pending=N.requests(rows,job,queries)
    all_requests={r['request_id']:r for r in job.get('name_query_requests',[])}
    all_requests.update({r['request_id']:r for r in pending})
    job.update(requests=pending,name_query_requests=list(all_requests.values()),step='name_completed',
               summary=summarize(rows),semantic_sha256=identity(row_semantics(rows)),error=None)
    wholesale_pending = batch['metadata'].get('wholesale_pending', False)
    if wholesale_pending:
        job['summary']['wholesale_pending'] = True
    if 'scc' in batch['metadata']:
        job['summary']['scc'] = batch['metadata']['scc']
    job['summary']['name_search_routes']={s:sum(r['name_search']['status']==s for r in rows)for s in {'conflict','resolved_with_gaps','candidates_only','not_found'}}
    job['summary']['picture_link_rows']=sum(bool(N.url_value(N.trusted(r,'image_url')))for r in rows)
    job['summary'].update(picture_stage='links_only',original_picture_rows=sum(bool(r.get('original_image_preserved'))for r in rows),new_downloads_or_embeds=0)
    if config.get('product_library'):
        labels={'name':'商品名称','specification':'规格','yd':'YD','purchase_price':'采购价','channel':'渠道','category':'品类'}
        job['summary']['library_missing_fields']={label:count for field,label in labels.items()
            if (count:=sum(N.trusted(row,field) is None for row in rows))}
        job['summary']['material_reference_final_yd_rows'] = sum(
            any(ref.get('scope', {}).get('reference_stage') == 'final_verified_yd'
                for ref in row['evidence'].get('material_reference', []))
            for row in rows)
    save_json(root/'job.json',job)
    store.save_matches(config['batch_id'],rows)
    evidence_suffix = '.json.gz' if config.get('product_library') else '.json'
    save_json(root / ('field-evidence' + evidence_suffix), {'schema': SCHEMA, 'rows': rows})
    save_json(root / 'source-audit.json', {
        'sources': collected['sources'], 'audit': collected['audit'],
        'name_search': {'sources': pool['sources'], 'audit': pool['audit']},
    })
    verify_versions(job)
    export,revision=publish(root,batch,rows,job)
    ev=N.evidence(job,rows,export);ep=root/('name-search-evidence-'+str(revision).zfill(3)+evidence_suffix)
    if ep.exists():
        if load_json(ep)!=ev:raise MvpError('SOURCE_CHANGED','Existing name evidence differs')
    else:save_json(ep,ev)
    job.update(step='exported',status='partial'if wholesale_pending or pending or job['summary']['rows_with_issues']else'completed',
               business_files=[export['file']],output_sha256=export['sha256'],export=export,
               name_export_revision=revision,completed_name_queries=previous,name_search_source={'schema':N.SCHEMA,'path':str(ep),'sha256':digest(ep)},
               database_counts=store.counts())
    job['issue_sample']=[{'row_id':r['row_id'],**i}for r in rows for i in r['issues']][:8]
    save_json(root/'job.json',job)
    return public(job)
