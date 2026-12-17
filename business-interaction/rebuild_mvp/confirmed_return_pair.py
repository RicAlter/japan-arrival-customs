"""Confirmed R2 -> bounded calculation drafts, separate from legacy/v2 result contracts."""
from pathlib import Path
from fractions import Fraction as F
import math
import copy,json,csv,zipfile,os
from .service import MvpError,save_json,load_json,digest,code_version,writer
from .storage import identity
from .quantity_sources import read_upstream
from .quantity_export import export as overlay,compare
from .quantity_math import number,exact
from .xlsxio import read_book,HEADERS
from .confirmed_pair_math import quantity,round0,reconcile_tail,integer
from .logistics_math import expand
from .projection_export import export_customs,excel_number
SCHEMA='arrival-confirmed-return-pair/1'
REQUIRED={'batch_id','review_task_root','reviewed_source','operator_confirmed','discount_binding','target_total','renderer','omit_images'}
def bind(config):
    if config.get('operator_confirmed')is not True:raise MvpError('CONFIG_INVALID','Requires explicit confirmed return')
    if not isinstance(config.get('omit_images'),bool):raise MvpError('CONFIG_INVALID','Explicit omit_images flag required')
    up=read_upstream(config['review_task_root'],config['reviewed_source'])
    if config['batch_id']!=up['batch_id']:raise MvpError('SOURCE_CHANGED','Batch mismatch')
    if config['discount_binding']!={'schema':'confirmed-discount-binding/1','source_sha256':up['sha256'],'price_column':'L','amount_column':'M','currency':'JPY','meaning':'actual_discount_price_confirmed_return'}:
        raise MvpError('CONFIG_INVALID','Missing explicit actual-discount/source/unit binding')
    book=read_book(up['path']);main=next(s for s in book['sheets']if s['name']==up['sheet'])
    if [main['rows'][0]['values'].get(chr(65+i),'')for i in range(24)]!=HEADERS:raise MvpError('INPUT_INVALID','Requires approved24-column layout')
    total=number(config['target_total'])
    if total is None or total<0:raise MvpError('INPUT_INVALID','Target amount invalid')
    rows=[r for r in main['rows'][1:]if r['values'].get('J')and r['values'].get('K')is not None]
    observed=[r for r in main['rows'][1:]if r['formulas'].get('M')==f'SUM(M2:M{rows[-1]["row"]})']
    if len(observed)!=1 or number(observed[0]['values'].get('M'))!=total:raise MvpError('INPUT_INVALID','Invoice total not bound to explicit source total')
    for r in rows:
        k,l,m=[number(r['values'].get(c))for c in 'KLM']
        if k is None or l is None or m is None or k*l!=m:raise MvpError('INPUT_INVALID','Invoice row amount/price conflict '+str(r['row']))
    if sum(number(r['values']['M'])for r in rows)!=total:raise MvpError('INPUT_INVALID','Invoice detail/target mismatch')
    return up,book,rows,total

def weights(book,items):
    result={};catalog={};bad=set();issues=[]
    for r in book['sheets'][1]['rows'][1:]:
        v=r['values'];label=v.get('A')
        if not label:continue
        try:cartons=expand(label)
        except ValueError:issues.append({'source_row':r['row'],'field':'weight','reason':'WEIGHT_CARTON_LABEL_PENDING'});continue
        count=integer(v.get('C'));unit=number(v.get('B'));total=number(v.get('D'))
        if count!=len(cartons)or unit is None or unit<=0 or total is None:
            bad.update(cartons);continue
        calculated=unit*count
        expected_formula=f'B{r["row"]}*C{r["row"]}'
        direct_formula=r['formulas'].get('D')==expected_formula
        if total!=calculated:
            if not direct_formula or abs(float(total)-float(calculated))>math.ulp(float(total)):
                bad.update(cartons);continue
        if direct_formula:
            # Excel serializes some exact 0.001 kg readings one bit away.
            # Remove only machine epsilon around that known precision, for export.
            measured=round(unit,3)
            if measured>0 and abs(unit-measured)<=F.from_float(math.ulp(float(unit))):
                unit=measured
        for c in cartons:
            if c in catalog:bad.add(c)
            catalog[c]=unit
    seen=set()
    for r in items:
        try:cartons=expand(r['values'].get('A',''))
        except ValueError:result[r['row']]={'error':'CARTON_LABEL_PENDING'};continue
        fresh=[c for c in cartons if c not in seen];seen.update(cartons)
        if not fresh:result[r['row']]={};continue
        out={'Q':len(fresh)}
        if any(c not in catalog or c in bad for c in fresh):out['error']='WEIGHT_LINK_OR_SOURCE_CONFLICT'
        else:
            units={catalog[c]for c in fresh};out['S']=sum(catalog[c]for c in fresh)
            if len(units)==1:out['R']=next(iter(units))
        result[r['row']]=out
    return result,{'source_cartons':len(catalog),'shipment_unique_cartons':len(seen),'unmatched_cartons':sorted(seen-set(catalog)),
                   'unused_source_cartons':sorted(set(catalog)-seen),'conflicting_cartons':sorted(bad),'source_issues':issues}

def calculate(config,up,book,items,target):
    data=[];pending=[];changes={};weight,w_audit=weights(book,items)
    for row in items:
        n=row['row'];v=row['values'];q=quantity(v,row['formulas'])
        r={'source_row':n,'row_id':identity([up['initial_sha256'],up['sheet'],n]),'quantity':q,'pieces':q['pieces'],'single':q['single'],'price':None,'amount':None}
        r['source_cells']={c:{'row':n,'column':c,'value':v.get(c,'')}for c in ['K','L','M','T','U','V','X']}
        if row['types'].get('I')=='e':pending.append({'row':n,'column':'I','reason':'ORIGINAL_FORMULA_ERROR_PRESERVED'})
        m=number(v['M'])
        if q['pieces']:
            r['exact_price']=exact(m/q['pieces']);r['price']=round0(m/q['pieces']);r['amount']=r['price']*q['pieces']
            if v.get('X','')==''and'X'not in row['formulas']:changes['X'+str(n)]=str(q['pieces'])
        else:pending.append({'row':n,'column':'X','reason':q['issue']})
        data.append(r)
    tail=reconcile_tail(data,target,all(r['amount']is not None for r in data))
    out=[]
    for row,r in zip(items,data):
        v=row['values'];n=r['source_row'];on=len(out)+2;vals={'A':v.get('A',''),'B':v.get('C',''),'D':v.get('B','')}
        states={};formula=None
        for c,f in [('E',r['quantity']['boxes']),('F',r['pieces']),('G',r['price']),('P',r['amount'])]:
            if f is not None:vals[c]=f
        if all(c in vals for c in ['F','G','P']):formula=f'IF(AND(ISNUMBER(G{on}),ISNUMBER(F{on})),G{on}*F{on},"")'
        for c,source in [('J','N'),('K','W'),('M','O')]:
            if v.get(source,'')!='':vals[c]=v[source]
        for c,value in weight.get(n,{}).items():
            if c!='error':vals[c]=excel_number(exact(value))if isinstance(value,F)else value
        if weight.get(n,{}).get('error'):pending.append({'row':n,'column':'Q:S','reason':weight[n]['error']})
        # Missing public names/brand/specification are not guessed from F/P/Q.
        for c in ['C','H','I','L','N','O','T','Y','Z']:
            states[c]={'state':'pending'}
        if r['pieces']is None:
            for c in ['F','G','P']:states[c]={'state':'pending'}
        for c in ['C','H','I','L','N','O']:pending.append({'row':n,'column':c,'reason':'PUBLIC_FIELD_NOT_EXPLICITLY_BOUND'})
        out.append({'source_row':n,'output_row':on,'values':vals,'cells':states,'formula':formula})
    totals={}
    for col in ['E','F','P','Q','S']:
        numbers=[x['values'][col]for x in out if col in x['values']]
        value=excel_number(exact(sum((F(str(x))for x in numbers),F())))if numbers else None
        complete=(all(x['pieces']is not None for x in data)if col in ['F','P']else not w_audit['unmatched_cartons']and not w_audit['conflicting_cartons']if col in ['Q','S']else all(r['quantity']['boxes']is not None for r in data))
        totals[col]={'excel_value':value,'complete':complete}
    return {'rows':data,'projection':out,'totals':totals,'pending':pending,'changes':changes,'tail':tail,'weights':w_audit}

def current(job):
    if job['code']!=code_version()or job['task_id']!=identity([job['config'],job['upstream'],job['code']]):raise MvpError('SOURCE_CHANGED','Program or job config changed')
    up,*_=bind(job['config'])
    if up!=job['upstream']:raise MvpError('SOURCE_CHANGED','Saved R2 version changed')
    for a in job.get('artifacts',[]):
        if digest(a['path'])!=a['sha256']:raise MvpError('SOURCE_CHANGED','Published file changed')
    return job['response']

def handle(req):
    action=req.get('action');rawroot=req.get('output')if action=='prepare'else req.get('task_root')
    if action not in {'prepare','current','resume'}or not rawroot:raise MvpError('INPUT_INVALID','Action or task root missing')
    root=Path(rawroot).resolve()
    if action=='current':return current(load_json(root/'job.json'))
    if action=='prepare'and set(req)-REQUIRED-{'mode','workflow','action','output'}:raise MvpError('CONFIG_INVALID','Unsupported fields')
    root.mkdir(parents=True,exist_ok=True)
    with writer(root):
        jf=root/'job.json'
        if jf.exists():
            job=load_json(jf)
            if action=='prepare'and job['config']!={k:req[k]for k in REQUIRED}:raise MvpError('TASK_CONFLICT','Task config mismatch')
            if job.get('response'):return current(job)
            if job['code']!=code_version()or job['task_id']!=identity([job['config'],job['upstream'],job['code']]):raise MvpError('SOURCE_CHANGED','Program or job config changed')
            up,book,items,target=bind(job['config'])
            if up!=job['upstream']:raise MvpError('SOURCE_CHANGED','R2 drift')
        else:
            if action!='prepare'or any(p.name!='.writer.lock'for p in root.iterdir()):raise MvpError('TASK_CONFLICT','New task directory required')
            if not REQUIRED<=set(req):raise MvpError('CONFIG_INVALID','Missing source/confirmation/binding')
            config={k:copy.deepcopy(req[k])for k in REQUIRED}
            up,book,items,target=bind(config)
            if Path(up['path']).is_relative_to(root)or root.is_relative_to(Path(config['review_task_root'])):raise MvpError('CONFIG_INVALID','Output overlaps upstream')
            job={'mode':'confirmed_return_pair','schema':SCHEMA,'config':config,'upstream':up,'code':code_version(),'task_id':identity([config,up,code_version()])}
            save_json(jf,job)
        plan=root/'calculation-plan.json'
        computed=calculate(job['config'],up,book,items,target)
        if plan.exists():
            if load_json(plan)!=json.loads(json.dumps(computed)):raise MvpError('SOURCE_CHANGED','Plan changed or corrupted')
        else:save_json(plan,computed)
        internal=root/(job['config']['batch_id']+'_内部结果_待核.xlsx')
        overlay_source=up['path'];image_removal=None
        if job['config']['omit_images']:
            from .image_removal import without_images
            image_removal=without_images(up['path'],root/'confirmed-source-without-images.xlsx')
            overlay_source=image_removal['path']
        if not internal.exists():overlay(overlay_source,internal,up['sheet'],computed['changes'])
        preservation=compare(overlay_source,internal,up['sheet'],computed['changes'])
        preservation['image_removal']=image_removal
        customs=root/(job['config']['batch_id']+'_海关结果_待核.xlsx')
        # No internal text fallback; allow confirmed category/material strings only.
        public_permitted={str(v)for r in computed['projection']for v in r['values'].values()}
        tokens=sorted({str(r['values'].get(c,''))for r in items for c in ['F','P','Q']if r['values'].get(c)and(c=='Q'or len(str(r['values'][c]))>=4)and str(r['values'][c])not in public_permitted},key=lambda x:-len(x))
        customs_receipt=export_customs(computed['projection'],computed['totals'],customs,job['config']['renderer'],tokens)
        pending=root/'待核明细.csv'
        with pending.open('w',encoding='utf-8-sig',newline='')as f:
            w=csv.DictWriter(f,fieldnames=['row','column','reason']);w.writeheader();w.writerows(computed['pending'])
        bind(job['config'])
        if job['code']!=code_version():raise MvpError('SOURCE_CHANGED','Program changed during export')
        artifacts=[{'path':str(p),'sha256':digest(p)}for p in [internal,customs,plan,pending]]
        result={'schema':SCHEMA,'task_id':job['task_id'],'status':'draft_with_gaps','step':'saved','business_files':[str(internal),str(customs)],
                'summary':{'rows':len(items),'quantity_calculated_rows':sum(r['pieces']is not None for r in computed['rows']),'quantity_pending_rows':sum(r['pieces']is None for r in computed['rows']),'input_amount_jpy':str(target),'tail':computed['tail'],'customs_totals':computed['totals'],'weight_audit':computed['weights']},
                'pair_source':{'schema':SCHEMA,'path':str(root/'pair-results.json'),'sha256':None},
                'acceptance':{'operator_confirmed':True,'calculation_complete':False,'formal_output':False,'professional_approved':False},
                'pending_file':str(pending),'preservation':preservation,'customs_receipt':customs_receipt}
        contract={'schema':SCHEMA,'task_id':job['task_id'],'upstream':up,'policy':'bounded-confirmed-return-draft/1','artifacts':artifacts,'calculation':computed,'operator_confirmed':True,'formal_output':False}
        resultfile=root/'pair-results.json'
        if resultfile.exists():
            if load_json(resultfile)!=json.loads(json.dumps(contract)):raise MvpError('TASK_CONFLICT','Existing pair contract differs')
        else:save_json(resultfile,contract)
        result['pair_source']['sha256']=digest(resultfile)
        receipt=root/'pair-save-receipt.json';content={'schema':SCHEMA,'task_id':job['task_id'],'committed':True,'artifacts':artifacts,'contract_sha256':digest(resultfile)}
        if receipt.exists():
            if load_json(receipt)!=content:raise MvpError('TASK_CONFLICT','Receipt differs')
        else:save_json(receipt,content)
        job.update(artifacts=artifacts+[{'path':str(p),'sha256':digest(p)}for p in [resultfile,receipt]],response=result)
        save_json(jf,job);return result
