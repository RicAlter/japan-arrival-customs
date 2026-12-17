import copy,json,tempfile,unittest,zipfile
from pathlib import Path
from fractions import Fraction as F
from unittest.mock import patch
from xml.etree import ElementTree as ET
from rebuild_mvp.confirmed_pair_math import quantity,round0,reconcile_tail
from rebuild_mvp.service import handle,digest
from rebuild_mvp.xlsxio import Q,read_book
from test_enrichment import book
from test_projection import fake_author

class ConfirmedMath(unittest.TestCase):
 def vals(self,**kw):return {'K':'10','U':'1','V':'10','T':'整盒10枚入',**kw}
 def row(self,q,p=100,single=True,locked=False,n=2):return dict(pieces=q,price=p,amount=q*p,single=single,locked=locked,source_row=n)
 def test_numeric_alone_pending(self):self.assertIsNone(quantity(self.vals(T=''))['pieces'])
 def test_main_item(self):self.assertEqual(quantity(self.vals(K='8',U='8',V='1',T='本体'))['pieces'],8)
 def test_physical_boxes_not_original_qty(self):self.assertEqual(quantity(self.vals(K='60',U='5',V='12',T='吧唧整盒12个入'))['pieces'],60)
 def test_multi_product_and_unknown_clause_pending(self):
  for t in ['吧唧整盒10枚入，相卡整盒6枚入','整盒10枚入、未知包装']:self.assertIsNone(quantity(self.vals(T=t))['pieces'])
 def test_v_conflict(self):self.assertIsNone(quantity(self.vals(V='8'))['pieces'])
 def test_set(self):self.assertEqual(quantity(self.vals(K='3',U='3',V='2',T='卡片2枚套组'))['pieces'],6)
 def test_existing_x_preserved(self):self.assertEqual(quantity(self.vals(T='',X='17'))['pieces'],17)
 def test_existing_x_conflict_and_formula(self):
  self.assertIsNone(quantity(self.vals(X='17'))['pieces']);self.assertIsNone(quantity(self.vals(X='10'),{'X':'K2'})['pieces'])
 def test_invalid_boxes(self):
  for x in ['0','-1','.5','NaN']:self.assertIsNone(quantity(self.vals(U=x))['pieces'])
 def test_round_half_away(self):self.assertEqual(round0(F(7,2)),4);self.assertEqual(round0(F(-7,2)),-4)
 def test_tail_zero(self):self.assertEqual(reconcile_tail([self.row(2)],200,True)['adjustments'],[])
 def test_historical_tail(self):
  r=[self.row(16,851,n=704),self.row(200,1021,n=1917)];target=sum(x['amount']for x in r)-216
  self.assertEqual(reconcile_tail(r,target,True)['status'],'aligned');self.assertEqual([x['price']for x in r],[850,1020])
 def test_minimum_rows(self):
  r=[self.row(16,n=2),self.row(200,n=3),self.row(216,n=4)]
  self.assertEqual(reconcile_tail(r,43416,True)['adjustments'][0]['source_row'],4)
 def test_priority_single(self):
  r=[self.row(2,single=False,n=2),self.row(2,n=3)]
  self.assertEqual(reconcile_tail(r,402,True)['adjustments'][0]['source_row'],3)
 def test_priority_relative_then_order(self):
  r=[self.row(2,100,n=2),self.row(2,200,n=3),self.row(2,200,n=4)]
  self.assertEqual(reconcile_tail(r,1002,True)['adjustments'][0]['source_row'],3)
 def test_no_solution_and_noninteger(self):
  r=[self.row(20)]
  self.assertEqual(reconcile_tail(copy.deepcopy(r),2001,True)['status'],'pending_no_exact_solution')
  self.assertEqual(reconcile_tail(copy.deepcopy(r),F(4001,2),True)['status'],'pending_noninteger_target')
 def test_locked_and_zero(self):self.assertEqual(reconcile_tail([self.row(1,locked=True),self.row(2,p=0)],101,True)['status'],'pending_no_exact_solution')
 def test_partial_no_adjustment(self):
  r=[self.row(1)];self.assertEqual(reconcile_tail(r,101,False)['status'],'pending_incomplete_coverage');self.assertEqual(r[0]['price'],100)

class ConfirmedEntry(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);self.source=self.root/'source.xlsx'
  records=[['DA01','JP','code','','','内部商品','规格','100','','日文','2','100','200','品类','纸','A3','YD1','','','本体','2','1','否'],
           ['DA01','JP','code','','','内部商品','规格','100','','日文','1','100','100','品类','纸','A3','YD1','','','整盒2枚入','1','2','是']]
  book(self.source,records=records)
  with zipfile.ZipFile(self.source)as z:parts={n:z.read(n)for n in z.namelist()}
  tree=ET.fromstring(parts['xl/worksheets/sheet1.xml']);data=tree.find(Q+'sheetData')
  for r in list(data)[1:]:
   for c in list(r):
    if c.get('r').startswith('X'):r.remove(c)
  c=ET.SubElement(ET.SubElement(data,Q+'row',r='4'),Q+'c',r='M4')
  ET.SubElement(c,Q+'f').text='SUM(M2:M3)';ET.SubElement(c,Q+'v').text='300'
  parts['xl/worksheets/sheet1.xml']=ET.tostring(tree)
  with zipfile.ZipFile(self.source,'w')as z:
   for n,b in parts.items():z.writestr(n,b)
  p=handle(dict(action='prepare',mode='review_return',batch_id='SYN',input_file=str(self.source),output=str(self.root/'r2')))
  saved=handle(dict(action='resume',task_root=str(self.root/'r2'),submitted_file=str(self.source),expected_revision=0,expected_reference_sha256=p['reference_sha256']))
  self.ref=saved['reviewed_source']
  self.req=dict(action='prepare',mode='confirmed_return_pair',batch_id='SYN',review_task_root=str(self.root/'r2'),reviewed_source=self.ref,operator_confirmed=True,omit_images=False,
   discount_binding=dict(schema='confirmed-discount-binding/1',source_sha256=self.ref['sha256'],price_column='L',amount_column='M',currency='JPY',meaning='actual_discount_price_confirmed_return'),
   target_total='300',renderer={'node':'mocked','node_modules':'mocked'},output=str(self.root/'pair'))
  self.p=patch('rebuild_mvp.projection_export.run_author',side_effect=fake_author);self.p.start();self.addCleanup(self.p.stop)
 def run_pair(self):
  r=handle(self.req);self.assertEqual(r.get('step'),'saved',r);return r
 def test_pair_fields_and_public_boundary(self):
  r=self.run_pair();self.assertEqual(len(r['business_files']),2);self.assertEqual(r['summary']['quantity_calculated_rows'],2)
  self.assertEqual(read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']['X'],'2')
  rows=read_book(r['business_files'][1])['sheets'][0]['rows'];self.assertEqual(rows[2]['values']['G'],'50')
  self.assertNotIn('C',rows[1]['values']);self.assertNotIn('I',rows[1]['values'])
 def test_explicit_no_image_output(self):
  self.req['omit_images']=True
  r=self.run_pair()
  with zipfile.ZipFile(r['business_files'][0])as z:self.assertFalse(any(n.startswith('xl/media/')for n in z.namelist()))
  self.assertIsNotNone(r['preservation']['image_removal'])
 def test_repeat(self):
  r=self.run_pair()
  for a in ['current','resume']:self.assertEqual(handle(dict(action=a,task_root=self.req['output'])),r)
 def test_preservation(self):
  before=digest(self.source);r=self.run_pair();self.assertEqual(digest(self.source),before)
  with zipfile.ZipFile(self.ref['path'])as a,zipfile.ZipFile(r['business_files'][0])as b:
   for n in a.namelist():
    if n!='xl/worksheets/sheet1.xml':self.assertEqual(a.read(n),b.read(n))
 def test_binding_and_target_rejected(self):
  self.req['discount_binding']['price_column']='H';self.assertEqual(handle(self.req)['error']['code'],'CONFIG_INVALID')
  self.req['discount_binding']['price_column']='L';self.req['output']=str(self.root/'other');self.req['target_total']='301'
  self.assertEqual(handle(self.req)['error']['code'],'INPUT_INVALID')
 def test_unrelated_xml_namespace_does_not_change_style_bytes(self):
  ET.register_namespace('','urn:unrelated')
  r=self.run_pair()
  with zipfile.ZipFile(r['business_files'][1])as z:self.assertIn(b'<styleSheet xmlns=',z.read('xl/styles.xml'))
 def test_output_tamper_preserved(self):
  r=self.run_pair();p=Path(r['business_files'][1]);p.write_bytes(b'operator edit')
  self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED');self.assertEqual(p.read_bytes(),b'operator edit')
 def test_plan_tamper(self):
  self.run_pair();(self.root/'pair/calculation-plan.json').write_text('{}')
  self.assertEqual(handle(dict(action='current',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')
