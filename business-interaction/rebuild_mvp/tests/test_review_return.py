import unittest,tempfile,pathlib,sqlite3,json,zipfile,copy
from contextlib import closing
from test_enrichment import book
from rebuild_mvp.service import digest,handle
from rebuild_mvp.review_return import overlay
from rebuild_mvp.xlsxio import read_book
from rebuild_mvp.storage import Store
from rebuild_mvp.candidate_pipeline import apply_candidates
from unittest.mock import patch

class ReviewReturn(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name);self.src=self.root/'in.xlsx';book(self.src)
  self.req=dict(workflow='rebuild_mvp_v1',action='prepare',mode='review_return',batch_id='B',input_file=str(self.src),output=str(self.root/'job'))
  self.initial=handle(self.req);self.assertNotEqual(self.initial['status'],'failed',self.initial)
 def submit(self,changes,**extra):
  path=self.root/('return'+str(len(list(self.root.glob('return*'))))+'.xlsx');overlay(self.src,path,'invoice (計算)',changes)
  return handle(dict(workflow='rebuild_mvp_v1',action='resume',task_root=self.req['output'],submitted_file=str(path),expected_revision=0,expected_reference_sha256=self.initial['reference_sha256'],**extra)),path
 def test_partial_acceptance_and_durable_receipt(self):
  result,path=self.submit({'F2':'新名称','V2':'错误盒规','R2':'亚克力'})
  self.assertEqual(result['status'],'partial',result);self.assertEqual(result['accepted_cells'],2)
  output=read_book(result['business_files'][0]);self.assertEqual(output['sheets'][0]['rows'][1]['values']['F'],'新名称')
  repeat=handle(dict(workflow='rebuild_mvp_v1',action='resume',task_root=self.req['output'],submitted_file=str(path)))
  self.assertTrue(repeat['idempotent']);self.assertEqual(handle(dict(action='current',task_root=self.req['output']))['revision'],1)
  db=sqlite3.connect(self.root/'job/candidate.sqlite3');self.assertEqual(db.execute('select count(*) from manual_decisions').fetchone()[0],2);db.close()
 def test_stale_return_and_raw_field_change_rejected(self):
  first,path=self.submit({'F2':'新名'});self.assertEqual(first['status'],'saved')
  second,_=self.submit({'G2':'另一规格'});self.assertEqual(second['error']['code'],'TASK_CONFLICT')
 def test_raw_quantity_immutable(self):
  result,_=self.submit({'K2':'999'});self.assertEqual(result['error']['code'],'TASK_CONFLICT')
 def test_blank_preserved_without_explicit_clear(self):
  result,_=self.submit({'F2':''});self.assertEqual(result['accepted_cells'],0)
  self.assertEqual(read_book(result['business_files'][0])['sheets'][0]['rows'][1]['values']['F'],'人工名称')
 def test_explicit_clear(self):
  result,_=self.submit({'F2':''},clear_cells=['F2']);self.assertEqual(result['accepted_cells'],1)
 def test_current_reference_modification_rejected(self):
  self.src.write_bytes(b'changed');result=handle(dict(action='current',task_root=self.req['output']));self.assertEqual(result['error']['code'],'SOURCE_CHANGED')
 def test_second_return_uses_saved_reference(self):
  first,_=self.submit({'F2':'新名'})
  path=self.root/'second.xlsx';overlay(first['business_files'][0],path,'invoice (計算)',{'G2':'第二轮规格'})
  result=handle(dict(action='resume',task_root=self.req['output'],submitted_file=str(path),expected_revision=1,expected_reference_sha256=first['reference_sha256']))
  self.assertEqual(result['revision'],2);self.assertEqual(read_book(result['business_files'][0])['sheets'][0]['rows'][1]['values']['F'],'新名')
 def operator_job(self, name):
  request=dict(self.req, operator_workcopy=True, output=str(self.root/name), batch_id=name)
  return request,handle(request)

 def workcopy_submit(self, request, reference, copy, changes, name):
  path=self.root/(name+'.xlsx')
  overlay(copy,path,'invoice (計算)',changes)
  return handle(dict(action='resume',task_root=request['output'],submitted_file=str(path),
                     expected_revision=reference['revision'],
                     expected_reference_sha256=reference['reference_sha256'])),path

 def test_operator_edit_copy_is_independent_and_late_upload_merges_only_edits(self):
  req,ref=self.operator_job('WORK')
  copy=pathlib.Path(ref['workcopy'])
  self.assertNotEqual(copy,self.src)
  original=self.src.read_bytes()
  first,_=self.workcopy_submit(req,ref,copy,{'F2':'最新人工名'},'首次另存为')
  self.assertEqual(first['status'],'saved',first)
  second,path=self.workcopy_submit(req,first,copy,{'G2':'较早副本新增规格'},'再次改名')
  self.assertEqual(second['status'],'saved',second)
  fields=read_book(second['reviewed_source']['path'])['sheets'][0]['rows'][1]['values']
  self.assertEqual((fields['F'],fields['G']),('最新人工名','较早副本新增规格'))
  retry=handle(dict(action='resume',task_root=req['output'],submitted_file=str(path)))
  self.assertTrue(retry['idempotent'])
  conflict,_=self.workcopy_submit(req,second,copy,{'F2':'冲突值','N2':'独立字段'},'冲突')
  self.assertEqual((conflict['status'],conflict['accepted_cells']),('partial',1),conflict)
  self.assertEqual(self.src.read_bytes(),original)
  self.assertEqual(handle(dict(action='current',task_root=req['output']))['issues'],conflict['issues'])

 def test_operator_marker_and_protected_cells_are_checked(self):
  req,ref=self.operator_job('WORK')
  _,other=self.operator_job('OTHER')
  conflict,_=self.workcopy_submit(req,ref,other['workcopy'],{'F2':'异批'},'错批')
  self.assertEqual(conflict['error']['code'],'TASK_CONFLICT')
  conflict,_=self.workcopy_submit(req,ref,ref['workcopy'],{'K2':'999'},'改数量')
  self.assertEqual(conflict['error']['code'],'TASK_CONFLICT')
  self.src.write_bytes(b'changed')
  self.assertEqual(handle(dict(action='current',task_root=req['output']))['error']['code'],'SOURCE_CHANGED')

 def test_website_reference_becomes_the_editable_baseline_without_manual_decisions(self):
  from material_foundation.service import handle as material

  batch=self.root/'website-batch';batch.mkdir()
  source=self.root/'website-input.xlsx'
  overlay(self.src,source,'invoice (計算)',{'O2':'金属','S2':'本地参考'})
  req=dict(self.req,operator_workcopy=True,output=str(batch/'review'),input_file=str(source))
  ready=handle(req)
  task=batch/'网站材质'/digest(source)[:24]
  context={'task_root':str(task)}
  queued=material({**context,'action':'prepare','input_file':str(source),'sheet':'invoice (計算)',
                   'website_only':True,'official_records':[{'jan':'4571696823571','original':'アクリル',
                                                            'source':'fixture','url':'https://example.com'}]})
  self.assertEqual(queued['counts'].get('found'),1,queued)
  written=material({**context,'action':'writeback'})
  adopted=handle(dict(action='resume',task_root=req['output'],submitted_file=written['business_files'][0],
                       supplemental_sha256=written['output_sha256'],expected_revision=ready['revision'],
                       expected_reference_sha256=ready['reference_sha256']))
  self.assertEqual(adopted['accepted_cells'],1,adopted)
  self.assertFalse(adopted['operator_submission_accepted'])
  returned,_=self.workcopy_submit(req,adopted,adopted['workcopy'],{'F2':'运营确认名'},'另存改名')
  self.assertTrue(returned['operator_submission_accepted'],returned)
  row=read_book(returned['reviewed_source']['path'])['sheets'][0]['rows'][1]['values']
  self.assertEqual((row['O'],row['R'],row['S']),('金属','亚克力','本地参考'))
  with closing(sqlite3.connect(batch/'review/candidate.sqlite3')) as db:
   self.assertEqual(db.execute('SELECT address FROM manual_decisions').fetchall(),[('F2',)])

 def test_confirmed_history_reuses_only_empty_fields_of_the_current_shipment(self):
  batch=self.root/'same-batch';batch.mkdir()
  current_with_ip=self.root/'current-with-ip.xlsx'
  overlay(self.src,current_with_ip,'invoice (計算)',{'AA1':'IP'})
  req=dict(self.req,operator_workcopy=True,output=str(batch/'review'),batch_id='same-batch',input_file=str(current_with_ip))
  ref=handle(req);self.assertEqual(ref['status'],'ready',ref)
  historical=self.root/'history.xlsx';staging=self.root/'history-base.xlsx'
  row=['箱1','JP','4571696823571','','','历史名称','规格','','','日文','4','100','400']
  book(staging,records=[row,['']*12+['400']])
  overlay(staging,historical,'invoice (計算)',{'N2':'已确认品类','O2':'旧材质','U2':'2','V2':'4','W2':'否',
                                            'AA1':'IP','AA2':'已确认作品'})
  folder=batch/'补充来源';folder.mkdir()
  def submit_history(path):
   sha=digest(path);saved=folder/f'confirmed_review-{sha}.xlsx';saved.write_bytes(path.read_bytes())
   (batch/'补充处理中.json').write_text(json.dumps({'path':str(saved),'sha256':sha,'role':'confirmed_review'}),encoding='utf-8')
   return handle(dict(action='resume',task_root=req['output'],submitted_file=str(saved),
                      expected_revision=ref['revision'],expected_reference_sha256=ref['reference_sha256'],
                      supplemental_sha256=sha))
  initial=digest(current_with_ip)
  wrong=self.root/'wrong-shipment.xlsx'
  overlay(historical,wrong,'invoice (計算)',{'C2':'4571696823572'})
  self.assertEqual(submit_history(wrong)['error']['code'],'TASK_CONFLICT')
  result=submit_history(historical)
  self.assertEqual(result['accepted_cells'],5,result)
  self.assertFalse(result['operator_submission_accepted'])
  original=read_book(self.src);updated=read_book(result['reviewed_source']['path'])
  row=updated['sheets'][0]['rows'][1]
  self.assertEqual(tuple(row['values'][c] for c in 'NOUVWX'),('已确认品类','人工O','2','4','否','8'))
  self.assertEqual(row['values']['AA'],'已确认作品')
  self.assertEqual(row['formulas']['X'],'K2*2')
  self.assertEqual(original['sheets'][1],updated['sheets'][1])
  self.assertEqual(digest(current_with_ip),initial)
  self.assertTrue(submit_history(historical)['idempotent'])

 def test_legacy_confirmed_input_gets_empty_ip_in_editor_and_preserves_original(self):
  req=dict(self.req,operator_workcopy=True,allow_missing_ip_column=True)
  job=self.root/'legacy';req.update(output=str(job))
  original=self.src.read_bytes()
  ready=handle(req)
  cells=read_book(ready['workcopy'])['sheets'][0]['rows']
  self.assertEqual(cells[0]['values']['AA'],'IP')
  self.assertNotIn('AA',cells[1]['values'])
  reviewed,_=self.workcopy_submit(req,ready,ready['workcopy'],{'AA2':'历史已核IP'},'已核IP回传')
  self.assertEqual((reviewed['status'],reviewed['accepted_cells']),('saved',1),reviewed)
  cells=read_book(reviewed['reviewed_source']['path'])['sheets'][0]['rows']
  self.assertEqual((cells[0]['values']['AA'],cells[1]['values']['AA']),('IP','历史已核IP'))
  self.assertEqual(self.src.read_bytes(),original)

 def test_excel_weight_roundtrip_compares_equivalent_numbers_only(self):
  from rebuild_mvp.review_return import equal_cell
  reference={'values':{'C':'14.150999999999999'},'types':{'C':'n'}}
  roundtrip={'values':{'C':'14.151'},'types':{'C':'n'}}
  corrected={'values':{'C':'14.15101'},'types':{'C':'n'}}
  self.assertTrue(equal_cell(reference,roundtrip,'C',weight_sheet=True))
  self.assertFalse(equal_cell(reference,corrected,'C',weight_sheet=True))
  self.assertFalse(equal_cell(reference,roundtrip,'C'))

 def test_matching_supplement_prefills_ip_only_before_the_operator_returns_the_batch(self):
  source=self.root/'ip-source.xlsx'
  overlay(self.src,source,'invoice (計算)',{'AA1':'IP'})
  for name,accepted in (('prefill',False),('already_returned',True)):
   req=dict(self.req,operator_workcopy=True,input_file=str(source),output=str(self.root/name),batch_id=name)
   ref=handle(req)
   if accepted:
    ref,_=self.workcopy_submit(req,ref,ref['workcopy'],{'F2':'核对名称'},'saved-before-fill')
   candidate=self.root/(name+'-supplement.xlsx')
   overlay(ref['reviewed_source']['path'],candidate,'invoice (計算)',{'AA2':'候选作品'})
   with patch('rebuild_mvp.review_return.checked_supplement',return_value={'path':str(candidate)}):
    result=handle(dict(action='resume',task_root=req['output'],submitted_file=str(candidate),
                       expected_revision=ref['revision'],expected_reference_sha256=ref['reference_sha256'],
                       supplemental_sha256=digest(candidate)))
   self.assertEqual(result['operator_submission_accepted'],accepted, result)
   self.assertEqual(read_book(result['workcopy'])['sheets'][0]['rows'][1]['values'].get('AA'),
                    None if accepted else '候选作品')

 def test_actual_run_py_accepts_return(self):
  import subprocess,sys
  source=pathlib.Path(__file__).resolve().parents[2]/'run.py';request=self.root/'request.json'
  submitted=self.root/'actual.xlsx';overlay(self.src,submitted,'invoice (計算)',{'R2':'纸、铁'})
  request.write_text(json.dumps(dict(workflow='rebuild_mvp_v1',action='resume',task_root=self.req['output'],submitted_file=str(submitted),expected_revision=0,expected_reference_sha256=self.initial['reference_sha256'])),encoding='utf8')
  result=subprocess.run([sys.executable,'-X','utf8','-B',str(source),'--request',str(request)],capture_output=True,text=True,encoding='utf8')
  self.assertEqual(result.returncode,0,result.stdout+result.stderr);self.assertEqual(json.loads(result.stdout)['accepted_cells'],1)
 def test_formula_and_images_preserved(self):
  from rebuild_mvp.enrichment_export import export
  from rebuild_mvp.purchase_images import image_rows
  from rebuild_mvp.service import digest
  from PIL import Image
  from rebuild_mvp import enrichment as E
  img=self.root/'image.png';Image.new('RGB',(12,12),'red').save(img)
  pictured=self.root/'pictured.xlsx';policy=json.loads((E.HERE/'enrichment_policy.json').read_text(encoding='utf8'))
  export(self.src,pictured,'invoice (計算)',{}, {'2':{'path':str(img),'sha256':digest(img),'width':12,'height':12}},policy)
  job=self.root/'pictured-job';ref=handle(dict(action='prepare',mode='review_return',batch_id='B',input_file=str(pictured),output=str(job)))
  returned=self.root/'pictured-return.xlsx';overlay(pictured,returned,'invoice (計算)',{'N2':'人工品类'})
  result=handle(dict(action='resume',task_root=str(job),submitted_file=str(returned),expected_revision=0,expected_reference_sha256=ref['reference_sha256']))
  self.assertEqual(result['status'],'saved',result);self.assertEqual(image_rows(result['business_files'][0],'invoice (計算)'),{2})
  with zipfile.ZipFile(pictured) as a,zipfile.ZipFile(result['business_files'][0]) as b:
   for name in a.namelist():
    if name!='xl/worksheets/sheet1.xml':self.assertEqual(a.read(name),b.read(name))

class CandidateBoundary(unittest.TestCase):
 def test_candidates_not_adopted_as_facts(self):
  with tempfile.TemporaryDirectory() as tmp:
   s=Store(pathlib.Path(tmp)/'db.sqlite3');row={'row_id':'r','source_row':2,'sheet':'invoice','raw':{'code':'1'},'values':{'yd':'YD（待确认）'},'evidence':{'yd':[{'source':'test'}]},'issues':[],'review_candidates':{'yd':{'confirmed':False,'options':[{'value':'YD','evidence':{'source':'test'}}]}}}
   try:
    s.save_batch('B',{'source':{'path':'input.xlsx','sha256':'a'*64},'rows':[copy.deepcopy(row)]});s.save_matches('B',[row]);self.assertEqual(s.db.execute('select count(*) from adopted_fields').fetchone()[0],0);self.assertEqual(s.db.execute('select count(*) from candidate_fields').fetchone()[0],1)
   finally:s.close()
 def test_versioned_translation_requires_exact_japanese_identity(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=pathlib.Path(tmp)/'translations.json';p.write_text(json.dumps({'schema':'arrival-translations/1','records':[{'code':'1','japanese_name':'日本原文','source':'user translation','fields':{'name':'中文译名'}}]}),encoding='utf8')
   rows=[{'row_id':'r','raw':{'code':'1','ja':'日本原文'},'matching':{'path':'unresolved'},'values':{},'evidence':{},'issues':[]}]
   apply_candidates(rows,{'candidate_review':{'enabled':True},'sources':[],'translation_file':str(p)})
   self.assertIn('译名待确认',rows[0]['values']['name']);self.assertFalse(rows[0]['review_candidates']['name']['confirmed'])
 def test_name_scan_keeps_provenance_and_existing_value(self):
  rows=[{'row_id':'r','raw':{'code':'1','ja':'日本原文'},'matching':{'path':'unresolved'},'values':{'name':'人工值'},'evidence':{},'issues':[]}]
  rec={'role':'purchase_list','source_id':'s','source_sha256':'a'*64,'sheet':'采购','row':8,'columns':{'yd':'B'},'fields':{'name':'日本原文','yd':'YD2026010101'},'scope':{}}
  with patch('rebuild_mvp.candidate_pipeline.digest',return_value='a'*64),patch('rebuild_mvp.candidate_pipeline._iter_records',return_value=iter([rec])):
   apply_candidates(rows,{'candidate_review':{'enabled':True},'sources':[{'role':'purchase_list','path':'test'}]})
  self.assertEqual(rows[0]['values']['name'],'人工值');self.assertEqual(rows[0]['values']['yd'],'YD2026010101');self.assertEqual(rows[0]['review_candidates']['yd']['options'][0]['evidence'][0]['row'],8)
 def test_cancelled_name_quote_does_not_enter_candidates(self):
  rows=[{'row_id':'r','raw':{'code':'1','ja':'日本原文'},'matching':{'path':'unresolved'},'values':{},'evidence':{},'issues':[]}]
  rec={'role':'purchase_list','source_id':'s','source_sha256':'a'*64,'sheet':'采购','row':8,'columns':{'yd':'B'},'fields':{'name':'日本原文','yd':'YD2026010101','status':'取消'},'scope':{}}
  with patch('rebuild_mvp.candidate_pipeline.digest',return_value='a'*64),patch('rebuild_mvp.candidate_pipeline._iter_records',return_value=iter([rec])):
   apply_candidates(rows,{'candidate_review':{'enabled':True},'sources':[{'role':'purchase_list','path':'test'}]})
  self.assertNotIn('yd',rows[0]['values'])
 def test_main_missing_price_only_adds_purchase_candidate(self):
  rows=[{'row_id':'r','raw':{'code':'1','ja':'日本原文'},'matching':{'path':'business_code'},'values':{'name':'主表名称','specification':'主表规格','channel':'主表渠道','yd':'YDKEEP'},'evidence':{},'issues':[]}]
  rec={'role':'purchase_list','source_id':'s','source_sha256':'a'*64,'sheet':'采购','row':8,'columns':{'price':'P'},'fields':{'name':'日本原文','price':'99','currency':'CNY','unit':'原SKU单位'},'scope':{}}
  with patch('rebuild_mvp.candidate_pipeline.digest',return_value='a'*64),patch('rebuild_mvp.candidate_pipeline._iter_records',return_value=iter([rec])):
   apply_candidates(rows,{'candidate_review':{'enabled':True},'sources':[{'role':'purchase_list','path':'test'}]})
  self.assertEqual(rows[0]['values']['name'],'主表名称');self.assertEqual(rows[0]['values']['yd'],'YDKEEP');self.assertIn('99元',rows[0]['values']['purchase_price'])

if __name__=='__main__':unittest.main()
