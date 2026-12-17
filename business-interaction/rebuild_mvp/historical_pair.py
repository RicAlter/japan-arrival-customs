"""Historical air/box layouts using explicitly confirmed U/V; no legacy runtime fallback."""
from pathlib import Path
from fractions import Fraction as F
import json,zipfile,subprocess,copy,csv,os,math
import xml.etree.ElementTree as ET
from .service import MvpError,code_version,digest,save_json,load_json,writer
from .quantity_sources import read_upstream
from .xlsxio import read_book,sheet_info,Q,_merge_styles,HEADERS
from .storage import identity
from .image_removal import without_images
from .historical_math import calculate,exact_tail
from .quantity_math import number
SCHEMA='arrival-historical-pair-mvp/1'
KEYS={'batch_id','review_task_root','reviewed_source','operator_confirmed','quantity_basis','target_total','tax_history','tax_catalogue','vat_rate','templates','renderer'}
def safe(x):
 if isinstance(x,F):return {'numerator':str(x.numerator),'denominator':str(x.denominator)}
 if isinstance(x,dict):return {k:safe(v)for k,v in x.items()}
 if isinstance(x,list):return [safe(v)for v in x]
 return x
def excel(x):
 if isinstance(x,F):return int(x)if x.denominator==1 else float(x)
 return x
def source_bind(c):
 if c['operator_confirmed']is not True or c['quantity_basis']!='operator_confirmed_U_times_V':raise MvpError('CONFIG_INVALID','Confirmed U/V interpretation required')
 up=read_upstream(c['review_task_root'],c['reviewed_source'])
 if c['batch_id']!=up['batch_id']:raise MvpError('SOURCE_CHANGED','Batch drift')
 refs=[c['tax_history'],c['tax_catalogue']]+list(c['templates'].values())
 for r in refs:
  if digest(r['path'])!=r['sha256']:raise MvpError('SOURCE_CHANGED','Tax/template source drift')
 b=read_book(up['path'])
 if [b['sheets'][0]['rows'][0]['values'].get(chr(65+i),'')for i in range(24)]!=HEADERS:raise MvpError('INPUT_INVALID','Approved24-column confirmed source required')
 if not 0<=F(c['vat_rate'])<=1:raise MvpError('INPUT_INVALID','Reference VAT rate invalid')
 items=[r for r in b['sheets'][0]['rows'][1:]if r['values'].get('J')and r['values'].get('K')]
 target=F(c['target_total']);footer=b['sheets'][0]['rows'][-1]
 if sum(F(r['values']['M'])for r in items)!=target or F(footer['values']['M'])!=target:raise MvpError('INPUT_INVALID','Confirmed invoice total mismatch')
 hist,cat=tax_sources(c['tax_history']['path'],c['tax_catalogue']['path'])
 return up,b,items,target,hist,cat
def tax_sources(history_path,catalogue_path):
 hist=[]
 for r in read_book(history_path)['sheets'][0]['rows'][1:]:
  v=r['values']
  if v.get('C')and number(v.get('O'))is not None:
   hist.append({'code':v['C'],'category':v.get('L',''),'material':v.get('M',''),'rate':F(v['O']),'source_row':r['row'],'source':'history'})
 cat=[]
 for r in read_book(catalogue_path)['sheets'][0]['rows'][1:]:
  v=r['values']
  if v.get('A')and number(v.get('B'))is not None:cat.append({'label':v['A'],'rate':F(v['B']),'source_row':r['row'],'source':'catalogue'})
 return hist,cat
def widths(path,limit):
 with zipfile.ZipFile(path)as z:
  t=ET.fromstring(z.read(sheet_info(path)[0]['path']))
  return [{'min':int(x.get('min')),'max':int(x.get('max')),'width':float(x.get('width','12'))}for x in t.findall(Q+'cols/'+Q+'col')if int(x.get('min'))<=limit]
def make_views(items,rows,root,config,sheet):
 airhead=['箱号','产地','JAN','JC','商品名称','规格','采购参考价（原单位）','采购比值（确认值）','日文名称','单个价（未取整）','拆分倍数','总单个数','原Qty','实际卸价（JPY）','货单原金额（JPY）','品类','材质','渠道','YD','备注','采购价差（单位可比才算）','报关单个价（调整后）']
 boxhead=['箱号','产地','JAN','JC','商品名称','规格','日文名称','确认盒装数','原Qty','实际卸价（JPY）','货单原金额（JPY）','品类','材质','原单位/盒','参考关税率','单位增值税（JPY）','单位关税（JPY）','每盒合计税额（JPY）','YD','备注']
 air=[airhead];box=[boxhead];af={};bf={};ap=[];bp=[];cachesA={};cachesB={}
 def form(f,caches,cell,formula,value):
  f[cell]=formula;caches[cell]=excel(value)
 for source,x in zip(items,rows):
  n=len(air)+1;v=source['values'];ratio=number(v.get('I'))
  a=[v.get('A',''),v.get('B',''),v.get('C',''),v.get('D',v.get('C','')),v.get('F',''),v.get('G',''),number(v.get('H'))if number(v.get('H'))is not None else v.get('H',''),ratio,v['J'],x['piece_price'],x['factor'],x['q'],x['original_qty'],x['discount'],x['original_amount'],v.get('N',''),v.get('O',''),v.get('P',''),v.get('Q',''),v.get('T',''),x['purchase_delta'],x['final']]
  b=[v.get('A',''),v.get('B',''),v.get('C',''),v.get('D',v.get('C','')),v.get('F',''),v.get('G',''),v['J'],x['u'],x['original_qty'],x['discount'],x['original_amount'],v.get('N',''),v.get('O',''),x['per_box_original_units'],x['rate'],x['vat_per_original_unit'],x['duty_per_original_unit'],x['tax_per_box'],v.get('Q',''),v.get('T','')]
  air.append([excel(z)for z in a]);box.append([excel(z)for z in b])
  for c,f,value in [('J',f'N{n}/K{n}',x['piece_price']),('K',f'L{n}/M{n}',x['factor']),('O',f'M{n}*N{n}',x['original_amount']),('V',f'ROUND(J{n},0)'+(f'+{x["final"]-x["base"]}'if x['final']!=x['base']else''),x['final'])]:form(af,cachesA,c+str(n),f,value)
  form(bf,cachesB,'K'+str(n),f'I{n}*J{n}',x['original_amount']);form(bf,cachesB,'N'+str(n),f'I{n}/H{n}',x['per_box_original_units'])
  if x['rate']is not None:
   form(bf,cachesB,'P'+str(n),f'J{n}*(1+O{n})*{config["vat_rate"]}',x['vat_per_original_unit'])
   form(bf,cachesB,'Q'+str(n),f'O{n}*J{n}',x['duty_per_original_unit']);form(bf,cachesB,'R'+str(n),f'(P{n}+Q{n})*N{n}',x['tax_per_box'])
  else:bp.extend(c+str(n)for c in ['O','P','Q','R'])
  if ratio is None:ap.append('H'+str(n))
  if x['purchase_delta']is None:ap.append('U'+str(n))
  else:form(af,cachesA,'U'+str(n),f'G{n}-N{n}*({x["purchase_delta_factor"].numerator}/{x["purchase_delta_factor"].denominator})',x['purchase_delta'])
 footer=len(air)+1;a=[None]*22;b=[None]*20;a[0]=b[0]='货单原金额合计'
 a[14]=sum(x['original_amount']for x in rows);b[10]=a[14];air.append([excel(z)for z in a]);box.append([excel(z)for z in b])
 form(af,cachesA,'O'+str(footer),f'SUM(O2:O{footer-1})',a[14]);form(bf,cachesB,'K'+str(footer),f'SUM(K2:K{footer-1})',a[14])
 views=[]
 for kind,matrix,forms,cache,pend,mon in [('air',air,af,cachesA,ap,['G','J','N','O','U','V']),('box',box,bf,cachesB,bp,['J','K','P','Q','R'])]:
  stem=root/('空运原始表'if kind=='air'else'共箱数表')
  views.append({'kind':kind,'matrix':matrix,'formulas':forms,'caches':cache,'pending':pend,'widths':widths(config['templates'][kind]['path'],len(matrix[0])),'money_cols':mon,
                'authored':str(stem.with_suffix('.authored.xlsx')),'inspect':str(stem.with_suffix('.inspection.json')),'preview':str(stem.with_suffix('.png')),
                'preview_range':'J1:V5'if kind=='air'else'H1:T5'})
 return views
def merge(source,view,destination):
 main=sheet_info(source)[0]['path']
 with zipfile.ZipFile(view['authored'])as a:
  doc=ET.fromstring(a.read(sheet_info(view['authored'])[0]['path']))
  ss=[]
  if 'xl/sharedStrings.xml'in a.namelist():ss=[''.join(e.itertext())for e in ET.fromstring(a.read('xl/sharedStrings.xml'))]
  with zipfile.ZipFile(source)as s:
   styles,offset,dxf=_merge_styles(s.read('xl/styles.xml'),a.read('xl/styles.xml'))
   for cell in doc.findall(Q+'sheetData/'+Q+'row/'+Q+'c'):
    cell.set('s',str(int(cell.get('s','0'))+offset))
    if cell.get('t')=='s':
     value=ss[int(cell.find(Q+'v').text)];cell.remove(cell.find(Q+'v'));cell.set('t','inlineStr');ET.SubElement(ET.SubElement(cell,Q+'is'),Q+'t').text=value
    address=cell.get('r')
    if address in view['caches']:
     observed=number(cell.findtext(Q+'v'));expected=F(str(view['caches'][address]))
     if observed is None or abs(observed-expected)>max(F(1,10**9),abs(expected)*F(1,10**13)):raise MvpError('RUNTIME_FAILURE','Formula engine mismatch '+address)
     # Cache is the independently calculated same formula, preserving exact integer money/counts.
     cell.find(Q+'v').text=str(view['caches'][address])
   if destination.exists():raise MvpError('TASK_CONFLICT','New historical output required')
   with zipfile.ZipFile(destination,'x')as out:
    for info in s.infolist():
     body=ET.tostring(doc,encoding='utf-8',xml_declaration=True)if info.filename==main else styles if info.filename=='xl/styles.xml'else s.read(info.filename)
     out.writestr(info,body)
def verify_job(job):
 expected={k:job[k]for k in ['mode','code','config','upstream']}
 if job.get('task_id')!=identity(expected)or job['code']!=code_version():raise MvpError('SOURCE_CHANGED','Program or frozen task configuration drift')
def handle(req):
 action=req.get('action');root=Path(req.get('output')or req.get('task_root','')).resolve();jf=root/'job.json'
 if action in {'current','resume'}and jf.exists():
  job=load_json(jf)
  verify_job(job)
  up,*_=source_bind(job['config'])
  if up!=job['upstream']:raise MvpError('SOURCE_CHANGED','R2 drift')
  if job.get('response'):
   for x in job['artifacts']:
    if digest(x['path'])!=x['sha256']:raise MvpError('SOURCE_CHANGED','Output drift')
   return job['response']
 if action!='prepare':raise MvpError('INPUT_INVALID','Prepare a new historical run')
 if not KEYS<=set(req):raise MvpError('CONFIG_INVALID','Missing historical/confirmed inputs')
 root.mkdir(parents=True,exist_ok=True)
 with writer(root):
  if jf.exists():raise MvpError('TASK_CONFLICT','Existing unfinished task; preserve it and use a new directory')
  c={k:copy.deepcopy(req[k])for k in KEYS};up,b,items,target,hist,cat=source_bind(c)
  job={'mode':'historical_pair','code':code_version(),'config':c,'upstream':up};job['task_id']=identity(job);save_json(jf,job)
  rows=calculate(items,hist,cat,F(c['vat_rate']));tail=exact_tail(rows,int(target))
  plan={'schema':SCHEMA,'rows':safe(rows),'tail':tail};save_json(root/'calculation.json',plan)
  strip=without_images(up['path'],root/'confirmed-no-images.xlsx')
  views=make_views(items,rows,root,c,b['sheets'][0]['name'])
  save_json(root/'author-plan.json',{'sheet':b['sheets'][0]['name'],'views':views,'node_modules':c['renderer']['node_modules']})
  p=subprocess.run([c['renderer']['node'],str(Path(__file__).with_name('historical_author.mjs')),str(root/'author-plan.json')],capture_output=True,text=True,encoding='utf-8')
  save_json(root/'author-process.json',{'returncode':p.returncode,'stdout':p.stdout,'stderr':p.stderr})
  if p.returncode:raise MvpError('RUNTIME_FAILURE','Historical author failed')
  from .confirmed_return_pair import weights
  _,weight_audit=weights(b,items)
  carton_count=weight_audit['source_cartons']
  volume=sum((F(r['values']['C'])*F(r['values']['E'])*F(r['values']['F'])*F(r['values']['G'])/1000000 for r in b['sheets'][1]['rows'][1:]if r['values'].get('A')and all(number(r['values'].get(c))is not None for c in ['C','E','F','G'])),F())
  outputs=[]
  for v in views:
   output=root/(c['batch_id']+('_空运原始表_无图.xlsx'if v['kind']=='air'else f'_共{carton_count}箱表_无图.xlsx'))
   merge(strip['path'],v,output);outputs.append(output)
   with zipfile.ZipFile(up['path'])as original,zipfile.ZipFile(output)as delivered:
    assert original.read(sheet_info(up['path'])[1]['path'])==delivered.read(sheet_info(output)[1]['path'])
    assert not any(n.startswith('xl/media/')for n in delivered.namelist())
  if source_bind(c)[0]!=up:raise MvpError('SOURCE_CHANGED','Source changed during historical export')
  tax_count=sum(x['rate']is not None for x in rows)
  audit=root/'价额与税率明细.csv'
  with audit.open('w',encoding='utf-8-sig',newline='')as f:
   w=csv.writer(f);w.writerow(['原行','总单个数','拆分倍数','原单位/盒','原金额JPY','基础整数单价','最终单价','最终报关金额','税率','税率来源','每盒参考税额','整行参考税额'])
   for x in rows:w.writerow([x['row'],x['q'],str(x['factor']),str(x['per_box_original_units']),str(x['original_amount']),x['base'],x['final'],x['final']*x['q'],str(x['rate'])if x['rate']is not None else'',x['tax_basis'],str(x['tax_per_box'])if x['rate']is not None else'',str(x['tax_line'])if x['rate']is not None else''])
  files=[{'path':str(p),'sha256':digest(p)}for p in outputs]
  result={'schema':SCHEMA,'step':'saved','status':'draft_reference_tax','business_files':[str(p)for p in outputs],
   'summary':{'rows':len(rows),'quantity_rows':len(rows),'pieces':sum(x['q']for x in rows),'invoice_target_jpy':int(target),'customs_final_total_jpy':sum(x['final']*x['q']for x in rows),'tail':tail,'tax_matched_rows':tax_count,'tax_pending_rows':len(rows)-tax_count,'vat_reference':c['vat_rate'],'purchase_delta_calculated_rows':sum(x['purchase_delta']is not None for x in rows),'weight_audit':weight_audit,'volume_m3':str(volume)},
   'detail_csv':str(audit),'formal_output':False,'operator_confirmed':True,'images':0}
  save_json(root/'pair-save-receipt.json',{'schema':SCHEMA,'committed':True,'files':files,'summary':result['summary']})
  job.update(response=result,artifacts=files+[{'path':str(p),'sha256':digest(p)}for p in [root/'calculation.json',audit,root/'pair-save-receipt.json']]);save_json(jf,job)
  return result
