"""Bound historical sheets -> tax-bearing internal and mapped customs confirmation pair."""
from pathlib import Path
from fractions import Fraction as F
import copy,csv,subprocess,zipfile,xml.etree.ElementTree as ET
from .service import MvpError,code_version,digest,save_json,load_json,writer
from .storage import identity
from .quantity_sources import read_upstream
from .quantity_math import number,exact
from .xlsxio import read_book,sheet_info,Q,_merge_styles,col_letter,col_number
from .confirmation_mapping import map_rows,cost_columns,private_identity_tokens,POLICY
from .projection_export import export_customs

SCHEMA='arrival-confirmation-pair/1'
KEYS={'batch_id','review_task_root','reviewed_source','air_source','box_source','source_no_images','vat_reference','target_total','renderer'}

def bind(c):
    up=read_upstream(c['review_task_root'],c['reviewed_source'])
    if c['batch_id']!=up['batch_id']:raise MvpError('SOURCE_CHANGED','Batch drift')
    for key in ['air_source','box_source','source_no_images']:
        if digest(c[key]['path'])!=c[key]['sha256']:raise MvpError('SOURCE_CHANGED','Bound source changed: '+key)
    air,box,original=[read_book(c[k]['path'])for k in ['air_source','box_source','source_no_images']]
    if original['sheets']!=read_book(up['path'])['sheets']:raise MvpError('SOURCE_CHANGED','Image-free source differs from saved R2 cells')
    if len(air['sheets'])!=2 or len(box['sheets'])!=2:raise MvpError('INPUT_INVALID','Historical pair must include weight page')
    expected={ 'C':'JAN','G':'日文名称','H':'确认盒装数','I':'原Qty','J':'实际卸价（JPY）','K':'货单原金额（JPY）','O':'参考关税率','R':'每盒合计税额（JPY）'}
    if any(box['sheets'][0]['rows'][0]['values'].get(k)!=v for k,v in expected.items()):raise MvpError('INPUT_INVALID','Wrong tax-bearing internal template')
    vat=F(c['vat_reference'])
    if not 0<=vat<=1:raise MvpError('CONFIG_INVALID','Invalid reference VAT')
    return up,original,air,box

def internal_plan(box,cost,missing,root,renderer,vat=F('0.13')):
    sheet=box['sheets'][0];matrix=[];forms={};caches={};pending=[]
    for r in sheet['rows']:
        n=r['row'];v=r['values'];line=[]
        for i in range(1,25):
            col=col_letter(i);x=v.get(col)
            line.append(float(number(x))if col not in {'A','B','C','D','E','F','G','L','M','S','T'}and number(x)is not None else x)
        matrix.append(line)
        for col,f in r['formulas'].items():forms[col+str(n)]=f
        if n==1:matrix[-1][20:24]=['本行参考税额（JPY）','每原单位含税参考价（JPY）','每盒含税参考价（JPY）','本行含税参考成本（JPY）']
        elif n in cost or n in missing:
            for col,f in [('U',f'R{n}*H{n}'),('V',f'J{n}+P{n}+Q{n}'),('W',f'V{n}*N{n}'),('X',f'K{n}+U{n}')]:
                forms[col+str(n)]=f'IF(ISNUMBER(O{n}),{f},"")'
                if n in cost:
                    val=cost[n][col];matrix[-1][ord(col)-65]=float(val);caches[col+str(n)]=float(val)
            if n in missing:
                pending.extend(col+str(n)for col in 'UVWX')
                for col,f in [('P',f'J{n}*(1+O{n})*({vat.numerator}/{vat.denominator})'),('Q',f'J{n}*O{n}'),('R',f'(P{n}+Q{n})*N{n}')]:forms[col+str(n)]=f'IF(ISNUMBER(O{n}),{f},"")'
    footer=len(matrix)
    for col in ['U','X']:
        val=sum((v[col]for v in cost.values()),F());matrix[-1][ord(col)-65]=float(val);forms[col+str(footer)]=f'SUM({col}2:{col}{footer-1})';caches[col+str(footer)]=float(val)
    # A brief scope label in the appended columns, without moving any source row.
    matrix.append([None]*20+[f'含税成本合计覆盖{len(cost)}行；{len(missing)}行缺税率',None,None,None])
    forms['U'+str(footer+1)]=f'"含税成本合计覆盖"&COUNT(O2:O{footer-1})&"行；缺税率"&({footer-2}-COUNT(O2:O{footer-1}))&"行"'
    return {'sheet':sheet['name'],'node_modules':renderer['node_modules'],'views':[{'kind':'box','matrix':matrix,'formulas':forms,'caches':caches,'pending':pending,'blank_tax_formulas':[col+str(n)for n in missing for col in ['P','Q','R']],'widths':[{'min':21,'max':24,'width':24}], 'money_cols':['U','V','W','X'],'authored':str(root/'internal-columns.authored.xlsx'),'inspect':str(root/'internal-columns.inspection.json'),'preview':str(root/'internal-cost-preview.png'),'preview_range':'U1:X6'}]}

def append_internal(source,view,dest):
    """Missing generic-editor capability: append authored U:X, preserve source A:T/cache/weight."""
    with zipfile.ZipFile(source)as s,zipfile.ZipFile(view['authored'])as a:
        main=sheet_info(source)[0]['path'];tree=ET.fromstring(s.read(main));data=tree.find(Q+'sheetData');byrow={int(x.get('r')):x for x in data}
        styles,offset,_=_merge_styles(s.read('xl/styles.xml'),a.read('xl/styles.xml'))
        new=ET.fromstring(a.read(sheet_info(view['authored'])[0]['path']));strings=[]
        if 'xl/sharedStrings.xml'in a.namelist():strings=[''.join(x.itertext())for x in ET.fromstring(a.read('xl/sharedStrings.xml'))]
        for row in new.findall(Q+'sheetData/'+Q+'row'):
            n=int(row.get('r'));target=byrow.get(n)
            if target is None:target=ET.SubElement(data,Q+'row',{'r':str(n),'ht':'30','customHeight':'1'});byrow[n]=target
            for cell in row:
                address=cell.get('r');col=''.join(x for x in address if x.isalpha())
                blank_tax=address in view['blank_tax_formulas']
                if col_number(col)<21 and not blank_tax:continue
                if blank_tax:
                    existing=next((c for c in target if c.get('r')==address),None)
                    if existing is not None:
                        if existing.find(Q+'f')is not None or ''.join(existing.itertext()).strip():raise MvpError('TASK_CONFLICT','Tax target is not blank')
                        target.remove(existing)
                cell=copy.deepcopy(cell);cell.set('s',str(int(cell.get('s','0'))+offset))
                if cell.get('t')=='s':
                    text=strings[int(cell.findtext(Q+'v'))];cell.remove(cell.find(Q+'v'));cell.set('t','inlineStr');ET.SubElement(ET.SubElement(cell,Q+'is'),Q+'t').text=text
                if address in view['caches']:
                    expected=F(str(view['caches'][address]));actual=number(cell.findtext(Q+'v'))
                    if actual is None or abs(actual-expected)>max(F(1,10**7),abs(expected)*F(1,10**12)):raise MvpError('RUNTIME_FAILURE','Cost formula engine mismatch '+address)
                    cell.find(Q+'v').text=str(view['caches'][address])
                target.append(cell)
            target[:]=sorted(target,key=lambda c:col_number(''.join(x for x in c.get('r')if x.isalpha())))
        dimension=tree.find(Q+'dimension')
        if dimension is not None:dimension.set('ref',f'A1:X{max(byrow)}')
        cols=tree.find(Q+'cols')
        if cols is None:cols=ET.Element(Q+'cols');tree.insert(list(tree).index(data),cols)
        ET.SubElement(cols,Q+'col',{'min':'21','max':'24','width':'24','customWidth':'1'})
        if dest.exists():raise MvpError('TASK_CONFLICT','Output exists')
        with zipfile.ZipFile(dest,'x')as out:
            for item in s.infolist():out.writestr(item,ET.tostring(tree,encoding='utf-8',xml_declaration=True)if item.filename==main else styles if item.filename=='xl/styles.xml'else s.read(item.filename))
    before=read_book(source);after=read_book(dest)
    for old,new in zip(before['sheets'][0]['rows'],after['sheets'][0]['rows']):
        for key in ['values','formulas','types']:
            permitted={c for c in ['P','Q','R']if c+str(old['row'])in view['blank_tax_formulas']}
            if {c:v for c,v in old[key].items()if c not in permitted}!={c:v for c,v in new[key].items()if col_number(c)<=20 and c not in permitted}:raise MvpError('RUNTIME_FAILURE','Internal original cells changed')
    with zipfile.ZipFile(source)as s,zipfile.ZipFile(dest)as d:
        for n in s.namelist():
            if n not in {main,'xl/styles.xml'}and s.read(n)!=d.read(n):raise MvpError('RUNTIME_FAILURE','Original non-target part changed')
    return {'original_existing_A_to_T_cells_formulas_caches_preserved':True,'blank_tax_cells_given_guarded_formulas':len(view['blank_tax_formulas']),'weight_page_byte_equal':True}

def current(job):
    base={k:job[k]for k in ['mode','config','code']}
    if job['code']!=code_version()or job['task_id']!=identity(base):raise MvpError('SOURCE_CHANGED','Program or task config changed')
    bind(job['config'])
    if not job.get('response'):raise MvpError('TASK_CONFLICT','Unfinished export retained; retry in a new directory')
    for a in job['artifacts']:
        if digest(a['path'])!=a['sha256']:raise MvpError('SOURCE_CHANGED','Output changed')
    return job['response']

def handle(req):
    root=Path(req.get('output')or req.get('task_root','')).resolve();action=req.get('action');jf=root/'job.json'
    if action in {'current','resume'}and jf.exists():return current(load_json(jf))
    if action!='prepare'or not KEYS<=set(req):raise MvpError('CONFIG_INVALID','Explicit confirmation sources required')
    root.mkdir(parents=True,exist_ok=True)
    with writer(root):
        config={k:copy.deepcopy(req[k])for k in KEYS}
        if jf.exists():
            job=load_json(jf)
            if job['config']!=config:raise MvpError('TASK_CONFLICT','Different inputs')
            return current(job)
        if any(p.name!='.writer.lock'for p in root.iterdir()):raise MvpError('TASK_CONFLICT','New output directory required')
        up,original,air,box=bind(config)
        job={'mode':'confirmation_pair','config':config,'code':code_version()};job['task_id']=identity(job);save_json(jf,job)
        try:rows,trace,issues,audit=map_rows(original,air,box);cost,missing=cost_columns(box,F(config['vat_reference']))
        except ValueError as ex:raise MvpError('INPUT_INVALID',str(ex))from ex
        total={}
        for col in ['E','F','P','Q','S','Z']:
            value=sum((F(str(r['values'][col]))for r in rows if col in r['values']),F());total[col]={'excel_value':int(value)if value.denominator==1 else float(value),'complete':True}
        target=F(config['target_total'])
        if F(str(total['P']['excel_value']))!=target or sum(number(r['values']['M'])for r in original['sheets'][0]['rows'][1:-1])!=target:raise MvpError('INPUT_INVALID','Final amount no longer matches confirmed invoice')
        plan=internal_plan(box,cost,missing,root,config['renderer'],F(config['vat_reference']));save_json(root/'internal-author-plan.json',plan)
        p=subprocess.run([config['renderer']['node'],str(Path(__file__).with_name('historical_author.mjs')),str(root/'internal-author-plan.json')],capture_output=True,text=True,encoding='utf-8',timeout=300)
        save_json(root/'internal-author-process.json',{'returncode':p.returncode,'stdout':p.stdout,'stderr':p.stderr})
        if p.returncode:raise MvpError('RUNTIME_FAILURE','Internal cost author failed')
        internal=root/(config['batch_id']+'_内部确认表_含税成本_无图.xlsx');customs=root/(config['batch_id']+'_海关确认单_映射修复_无图.xlsx')
        preservation=append_internal(config['box_source']['path'],plan['views'][0],internal)
        tokens=private_identity_tokens(original['sheets'][0]['rows'][1:-1])
        proof=export_customs(rows,total,customs,config['renderer'],tokens,dimension_rows=[r['output_row']for r in rows if'T'in r['values']],fit_descriptions=True)
        for r in missing:issues.append({'row':r,'column':'internal O/P/Q/R/U:X','kind':'tax_evidence_missing','reason':'历史/指定税率表未形成唯一适用参考率；不填0'})
        pending=root/'真正缺依据明细.csv'
        with pending.open('x',encoding='utf-8-sig',newline='')as f:
            w=csv.DictWriter(f,fieldnames=['row','column','kind','reason']);w.writeheader();w.writerows(issues)
        save_json(root/'field-provenance.json',{'policy':POLICY,'upstream':{k:config[k]for k in ['air_source','box_source','reviewed_source']},'rows':trace,'unused_template_field':{'Y':'Meas.(M) has no unambiguous definition; T contains m dimensions and Z total m3; not operator unconfirmed'}})
        for f in [internal,customs]:
            with zipfile.ZipFile(f)as z:
                if any(n.startswith('xl/media/')for n in z.namelist()):raise MvpError('RUNTIME_FAILURE','Unexpected image')
        bind(config)
        coverage={c:sum(c in r['values']for r in rows)for c in ['C','H','I','J','K','L','M','N','O','T','Z']}
        result={'schema':SCHEMA,'step':'saved','status':'confirmation_with_source_gaps','business_files':[str(internal),str(customs)],'summary':{'rows':len(rows),'pieces':total['F']['excel_value'],'amount_jpy':total['P']['excel_value'],'cartons':total['Q']['excel_value'],'weight_kg':total['S']['excel_value'],'volume_m3':total['Z']['excel_value'],'field_coverage':coverage,'cost_rows':len(cost),'tax_pending_rows':len(missing),'cost_currency':'JPY reference invoice plus historical tax, not procurement H cost'},'preservation':preservation,'customs_receipt':proof,'missing_evidence_file':str(pending),'formal_output':False,'images':0}
        artifacts=[{'path':str(p),'sha256':digest(p)}for p in [internal,customs,pending,root/'field-provenance.json']]
        save_json(root/'pair-save-receipt.json',{'schema':SCHEMA,'committed':True,'files':artifacts,'summary':result['summary']})
        job.update(response=result,artifacts=artifacts+[{'path':str(root/'pair-save-receipt.json'),'sha256':digest(root/'pair-save-receipt.json')}]);save_json(jf,job)
        return result
