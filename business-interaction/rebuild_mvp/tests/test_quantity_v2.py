import copy
import json
import sqlite3
import tempfile
import unittest
import zipfile
import subprocess
import sys
from pathlib import Path
from fractions import Fraction
from unittest.mock import patch
from xml.etree import ElementTree as ET

from test_enrichment import book
from rebuild_mvp.service import handle, digest
from rebuild_mvp.quantity_sources import read_upstream, extract_reviewed
from rebuild_mvp.quantity_units import parse_packaging, check_packaging, POLICY
from rebuild_mvp.quantity_v2 import calculate, usable_quantity_v2
from rebuild_mvp.quantity_math import exact
from rebuild_mvp.quantity_conversion_v2 import read_quantity_source_v2
from rebuild_mvp.quantity_conversion import read_quantity_source
from rebuild_mvp.review_return import overlay
from rebuild_mvp.xlsxio import read_book, Q


def facts(unit='box', text='10包/盒、2张/包', purchase='pack', **extra):
    result = {'qty_unit': {'unit': unit, 'evidence': [{'value': unit}]},
              'relations': parse_packaging(text) if text else [], 'observations': {}}
    if purchase:
        result['purchase_unit'] = {'unit': purchase, 'evidence': [{'value': purchase}]}
    result.update(extra)
    return result


class UnitMath(unittest.TestCase):
    def test_box_pack_sheet_separate_roles(self):
        r = calculate(1, facts())
        self.assertEqual(r['actual_boxes']['value'], exact(Fraction(1)))
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(20)))
        self.assertEqual(r['purchase_quantity']['value'], exact(Fraction(10)))
        self.assertEqual(r['packaging']['display'], '10包/盒、2张/包')

    def test_pack_does_not_create_box_even_exact_multiple(self):
        r = calculate(10, facts('pack'))
        self.assertIsNone(r['actual_boxes']['value'])
        self.assertNotIn('box', r['results'])
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(20)))

    def test_pack_only_no_box_problem(self):
        r = calculate(10, facts('pack', '2张/包'))
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(20)))
        self.assertFalse(any(i['code'] == 'BOX_RULE_MISSING' for i in r['issues']))

    def test_single_eight_factor_one(self):
        r = calculate(8, facts('piece', '', 'piece'))
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(8)))
        self.assertEqual(r['conversion_factor'], exact(Fraction(1)))
        self.assertIsNone(r['actual_boxes']['value'])

    def test_actual_carton_contains_boxes(self):
        r = calculate(2, facts('carton', '每运输箱4盒、1盒10包、每包2枚'))
        self.assertEqual(r['actual_boxes']['value'], exact(Fraction(8)))

    def test_conflict_blocks_dependent_quantity(self):
        r = calculate(1, facts(text='10包/盒、12包/盒、2张/包'))
        self.assertIsNone(r['customs_quantity']['value'])
        self.assertIsNone(r['purchase_quantity']['value'])
        self.assertEqual(r['actual_boxes']['value'],exact(Fraction(1)))

    def test_independent_piece_survives_unrelated_conflict(self):
        r = calculate(8, facts('piece', '每运输箱4盒、每运输箱5盒', 'piece'))
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(8)))

    def test_direct_piece_survives_conflicting_box_rule(self):
        r=calculate(8,facts('piece','10张/盒、12张/盒','piece'))
        self.assertEqual(r['customs_quantity']['value'],exact(Fraction(8)))
        self.assertEqual(r['purchase_quantity']['value'],exact(Fraction(8)))

    def test_missing_purchase_unit_does_not_block_customs(self):
        r = calculate(1, facts(purchase=None))
        self.assertIsNone(r['purchase_quantity']['value'])
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(20)))

    def test_missing_raw_unit_does_not_guess(self):
        f = facts(); f.pop('qty_unit')
        self.assertIsNone(calculate(1, f)['customs_quantity']['value'])

    def test_no_zero_fraction_or_nonfinite_adoption(self):
        for n in [0, -1, '.5', 'NaN', 'Infinity', True, None]:
            self.assertIsNone(calculate(n, facts())['customs_quantity']['value'])

    def test_explicit_existing_split_evidence_still_works(self):
        r = calculate('.5', facts(allow_split_quantity=[{'value': 'explicit'}]))
        self.assertEqual(r['customs_quantity']['value'], exact(Fraction(10)))
        self.assertIsNone(r['actual_boxes']['value'])

    def test_protected_total_conflict(self):
        self.assertIsNone(calculate(1, facts(), {'X': '99'})['customs_quantity']['value'])

    def test_protected_unknown_v_does_not_get_bypassed(self):
        r = calculate(1, facts(protected_v_unusable=True), {'V': '99'})
        self.assertIsNone(r['customs_quantity']['value'])

    def test_purchase_box_cannot_use_equivalent(self):
        self.assertIsNone(calculate(10, facts('pack', purchase='box'))['purchase_quantity']['value'])

    def test_parser_all_units_and_spelling(self):
        for text in ['１０包／盒、２張/包', '每盒10包，1包2枚', '1BOX10パック、1パック2個']:
            # Traditional 張 is not silently normalized to 张.
            if '張' in text:
                with self.assertRaises(ValueError): check_packaging(text)
            else:
                self.assertEqual(len(check_packaging(text)), 2)

    def test_parser_never_ignores_unrecognized_suffix(self):
        for text in ['10包/盒、未知', '全10种', '10', '1盒0包', '2张/张', '10包/盒、', '10包/盒、12包/盒']:
            with self.assertRaises(ValueError): check_packaging(text)

    def test_role_accessor_is_explicit_and_copied(self):
        row = {'quantity': calculate(1, facts())}
        v = usable_quantity_v2(row, 'customs_quantity');v['value']['numerator'] = '99'
        self.assertEqual(row['quantity']['customs_quantity']['value']['numerator'], '20')
        with self.assertRaises(ValueError): usable_quantity_v2(row, 'box')

    def test_actual_observation_conflict_is_not_hidden(self):
        r=calculate(1,facts(observations={'box_count':{'value':'2','evidence':[{'value':'2'}]}}))
        self.assertEqual(r['actual_boxes']['state'],'conflict');self.assertIsNone(r['actual_boxes']['value'])


class UnitEntry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.source = self.root/'original.xlsx'
        self.make_input()

    def make_input(self, qty='1', unit='box', packaging='10包/盒、2张/包', purchase='pack', manual=None):
        labels = {'box': '盒', 'pack': '包', 'piece': '件'}
        record = ['箱1','JP','code','','','人工名称',f'到货单位{labels[unit]}；采购单位{labels[purchase]}','','999','日文原文',qty,'100','100','','','','YD1','','',packaging]
        book(self.source, records=[record, record])
        with zipfile.ZipFile(self.source) as z: parts = {n:z.read(n) for n in z.namelist()}
        tree = ET.fromstring(parts['xl/worksheets/sheet1.xml'])
        for row in tree.find(Q+'sheetData')[1:]:
            for c in list(row):
                if c.get('r').startswith('X'): row.remove(c)
        parts['xl/worksheets/sheet1.xml'] = ET.tostring(tree)
        parts['xl/media/existing.png'] = b'preserved-original-image-part'
        with zipfile.ZipFile(self.source,'w') as z:
            for n,data in parts.items(): z.writestr(n,data)
        self.r2 = self.root/'r2'
        prepared = handle(dict(action='prepare', mode='review_return', batch_id='B', input_file=str(self.source), output=str(self.r2)))
        self.submitted = self.root/'submitted.xlsx'
        overlay(self.source, self.submitted, 'invoice (計算)', manual or {'F2':'人工已保存'})
        saved = handle(dict(action='resume', task_root=str(self.r2), submitted_file=str(self.submitted), expected_revision=0, expected_reference_sha256=prepared['reference_sha256']))
        self.assertTrue(saved['operator_submission_accepted'], saved)
        self.ref = saved['reviewed_source']; self.saved = saved
        rows = extract_reviewed(read_upstream(self.r2, self.ref))
        self.data = {'schema':'arrival-quantity-evidence/2', 'sources':[{'source_id':'s','path':str(self.source),'sha256':digest(self.source),'role':'reviewed_basics','version':'synthetic-v1'}], 'rows':[]}
        for row in rows:
            ref = lambda col: {'source_id':'s','sheet':row['sheet'],'row':row['row'],'column':col,'value':record[ord(col)-65]}
            r = {'sheet':row['sheet'],'row':row['row'],'scope':row['scope'],
                 'qty_unit':{'unit':unit,'label':labels[unit],'basis':'explicit source unit','evidence':[ref('G')]},
                 'purchase_unit':{'unit':purchase,'basis':'explicit purchase unit','evidence':[ref('G')]},
                 'packaging': [{'excerpt':packaging,'scope':'exact_sku','evidence':[ref('T')]}] if packaging else []}
            self.data['rows'].append(r)
        self.binding = self.root/'evidence.json';self.write()
        self.req = dict(action='prepare', mode='quantity_conversion', batch_id='B', review_task_root=str(self.r2), reviewed_source=self.ref, quantity_binding=str(self.binding), output=str(self.root/'quantity'))

    def write(self): self.binding.write_text(json.dumps(self.data,ensure_ascii=False), encoding='utf-8')

    def run_quantity(self):
        result = handle(self.req);self.assertEqual(result.get('step'),'exported',result)
        return result, read_quantity_source_v2(result['quantity_source'])

    def test_box_example_full_entry(self):
        r,d = self.run_quantity();q=d['rows'][0]['quantity']
        self.assertEqual([q[k]['value']['numerator'] for k in ['actual_boxes','purchase_quantity','customs_quantity']],['1','10','20'])
        cells=read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']
        self.assertEqual((cells['U'],cells['V'],cells['X']),('1','10包/盒、2张/包','20'))

    def test_pack_example_full_entry(self):
        self.setUp_case('10','pack','2张/包','pack')
        r,d=self.run_quantity();cells=read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']
        self.assertEqual(cells.get('U',''),'');self.assertEqual(cells['X'],'20')

    def setUp_case(self,*args,**kw):
        # A fresh independent fixture; never reset or overwrite an R2 task.
        self.root=self.root/'case';self.root.mkdir();self.source=self.root/'original.xlsx';self.make_input(*args,**kw)

    def test_single_example_full_entry(self):
        self.setUp_case('8','piece','','piece');r,d=self.run_quantity()
        self.assertEqual(d['rows'][0]['quantity']['conversion_factor'],exact(Fraction(1)))
        self.assertEqual(d['rows'][0]['quantity']['customs_quantity']['value'],exact(Fraction(8)))

    def test_duplicate_shipments_not_merged(self):
        _,d=self.run_quantity();self.assertEqual(len(d['rows']),2);self.assertNotEqual(d['rows'][0]['row_id'],d['rows'][1]['row_id'])

    def test_all_non_target_parts_and_cells_preserved(self):
        before={p:digest(p) for p in [self.source,self.submitted,Path(self.ref['path']),self.r2/'candidate.sqlite3',self.r2/'job.json']}
        r,d=self.run_quantity();proof=json.loads((Path(self.req['output'])/'job.json').read_text('utf-8'))['export']['preservation']
        self.assertEqual(proof['non_target_cell_changes'],0);self.assertTrue(proof['formulas_and_caches_preserved'])
        self.assertEqual(before,{p:digest(p) for p in before})
        with zipfile.ZipFile(self.ref['path']) as a,zipfile.ZipFile(r['business_files'][0]) as b:
            for n in a.namelist():
                if n!='xl/worksheets/sheet1.xml':self.assertEqual(a.read(n),b.read(n))

    def test_formula_cache_manual_error_and_layout_preserved(self):
        pictured=self.root/'formula.xlsx'
        with zipfile.ZipFile(self.ref['path']) as z:parts={n:z.read(n) for n in z.namelist()}
        tree=ET.fromstring(parts['xl/worksheets/sheet1.xml']);row=tree.find(Q+'sheetData')[1]
        for col,value,typ in [('U','11','n'),('V','#N/A','e')]:
            c=ET.SubElement(row,Q+'c',{'r':col+'2','t':typ});ET.SubElement(c,Q+'v').text=value
        c=ET.SubElement(row,Q+'c',{'r':'X2'});ET.SubElement(c,Q+'f').text='K2*20';ET.SubElement(c,Q+'v').text='20'
        parts['xl/worksheets/sheet1.xml']=ET.tostring(tree)
        with zipfile.ZipFile(pictured,'w')as z:
            for n,data in parts.items():z.writestr(n,data)
        other=self.root/'formula-r2';p=handle(dict(action='prepare',mode='review_return',batch_id='B',input_file=str(pictured),output=str(other)))
        saved=handle(dict(action='resume',task_root=str(other),submitted_file=str(pictured),expected_revision=0,expected_reference_sha256=p['reference_sha256']))
        self.req.update(review_task_root=str(other),reviewed_source=saved['reviewed_source'])
        r,_=self.run_quantity();row=read_book(r['business_files'][0])['sheets'][0]['rows'][1]
        self.assertEqual((row['values']['U'],row['values']['V'],row['values']['X']),('11','#N/A','20'))
        self.assertEqual(row['formulas']['X'],'K2*20')

    def test_actual_observation_requires_v2_physical_basis(self):
        record=self.data['rows'][0]
        record['observations']={'box_count':{'value':'1','evidence':[{'source_id':'s','sheet':record['sheet'],'row':2,'column':'K','value':'1'}]}}
        self.write();_,d=self.run_quantity()
        self.assertTrue(any(i['code']=='ACTUAL_BOX_BASIS_MISSING' for i in d['rows'][0]['quantity']['issues']))

    def test_r2_structured_decision_tampering_not_bypassed(self):
        self.setUp_case(manual={'V2':'10包/盒、2张/包'})
        db=sqlite3.connect(self.r2/'candidate.sqlite3')
        try:
            e=json.loads(db.execute("select evidence from manual_decisions where address='V2'").fetchone()[0]);e['packaging_relations'][0]['count']='99'
            with db:db.execute("update manual_decisions set evidence=? where address='V2'",(json.dumps(e),))
        finally:db.close()
        _,d=self.run_quantity();self.assertIsNone(d['rows'][0]['quantity']['customs_quantity']['value'])

    def test_legacy_reader_refuses_v2(self):
        r,_=self.run_quantity()
        with self.assertRaises(ValueError):read_quantity_source(r['quantity_source'])
        from rebuild_mvp.pricing_sources import quantity_delivery
        with self.assertRaises(ValueError):quantity_delivery(r['quantity_source'])

    def test_r2_unit_text_saved_structured_then_read(self):
        self.setUp_case(manual={'V2':'10包/盒、2张/包','U2':'1'})
        db=sqlite3.connect(self.r2/'candidate.sqlite3')
        try:e=json.loads(db.execute("select evidence from manual_decisions where address='V2'").fetchone()[0])
        finally:db.close()
        self.assertEqual(len(e['packaging_relations']),2);self.assertEqual(e['quantity_policy'],POLICY)
        self.data['rows'][0]['packaging']=[];self.write();_,d=self.run_quantity()
        self.assertEqual(d['rows'][0]['quantity']['customs_quantity']['value'],exact(Fraction(20)))

    def test_bad_v_return_partially_rejected(self):
        self.setUp_case(manual={'F2':'有效编辑','V2':'10包/盒、未知'})
        self.assertEqual(self.saved['status'],'partial')
        self.assertTrue(any(x['cell']=='V2' for x in self.saved['issues']))

    def test_v_fraction_expression_does_not_extend_legacy_input_rules(self):
        self.setUp_case(manual={'V2':'10/2'})
        self.assertEqual(self.saved['status'],'partial')
        self.assertTrue(any(x['cell']=='V2' for x in self.saved['issues']))

    def test_zero_and_fraction_return_conservative(self):
        self.setUp_case(manual={'U2':'0','X2':'0.5','V2':'0.5'})
        self.assertTrue(any(x['cell']=='U2' for x in self.saved['issues']))
        _,d=self.run_quantity();self.assertIsNone(d['rows'][0]['quantity']['customs_quantity']['value'])

    def test_protected_v_without_unit_not_bypassed(self):
        self.setUp_case(manual={'V2':'999'});_,d=self.run_quantity()
        self.assertIsNone(d['rows'][0]['quantity']['customs_quantity']['value'])

    def test_legacy_u_display_not_actual(self):
        self.setUp_case('10','pack','10包/盒、2张/包','pack')
        # Existing numeric cells without current-policy manual provenance.
        row=extract_reviewed(read_upstream(self.r2,self.ref))[0]
        row['inherited']['U']={'value':'1','decisions':[],'source':{'column':'U'}}
        from rebuild_mvp.quantity_v2 import Evidence
        f,issues,_=Evidence(self.binding).facts(row)
        self.assertNotIn('box_count',f['observations'])
        self.assertTrue(any(i['code']=='LEGACY_BOX_MEANING_UNCONFIRMED' for i in issues))

    def test_missing_source_local(self):
        self.data['rows'][0]['packaging'][0]['evidence'][0]['value']='fake';self.write();_,d=self.run_quantity()
        self.assertIsNone(d['rows'][0]['quantity']['customs_quantity']['value'])
        self.assertIsNotNone(d['rows'][1]['quantity']['customs_quantity']['value'])

    def test_missing_purchase_unit_local(self):
        self.data['rows'][0].pop('purchase_unit');self.write();_,d=self.run_quantity()
        self.assertIsNone(d['rows'][0]['quantity']['purchase_quantity']['value'])
        self.assertIsNotNone(d['rows'][0]['quantity']['customs_quantity']['value'])

    def test_scope_mismatch_not_adopted(self):
        self.data['rows'][0]['scope']['specification']='other';self.write();_,d=self.run_quantity()
        self.assertIsNone(d['rows'][0]['quantity']['customs_quantity']['value'])

    def test_repeated_current_resume_consistent(self):
        r,_=self.run_quantity()
        for req in [self.req,dict(action='current',task_root=self.req['output']),dict(action='resume',task_root=self.req['output'])]:self.assertEqual(handle(req),r)

    def test_r2_version_drift_refused(self):
        r,_=self.run_quantity();p=self.root/'next.xlsx';overlay(self.ref['path'],p,'invoice (計算)',{'F2':'next'})
        saved=handle(dict(action='resume',task_root=str(self.r2),submitted_file=str(p),expected_revision=1,expected_reference_sha256=self.ref['sha256']))
        self.assertTrue(saved['operator_submission_accepted'])
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')
        with self.assertRaises(ValueError):read_quantity_source_v2(r['quantity_source'])

    def test_interrupted_rows_resume(self):
        from rebuild_mvp.quantity_conversion_v2 import calculate as original
        count=0
        def fail(*a,**k):
            nonlocal count
            count+=1
            if count==2:raise RuntimeError('injected interruption')
            return original(*a,**k)
        with patch('rebuild_mvp.quantity_conversion_v2.calculate',side_effect=fail):self.assertEqual(handle(self.req)['status'],'failed')
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['step'],'exported')

    def test_interrupted_export_resume(self):
        from rebuild_mvp.quantity_conversion_v2 import export as original
        def fail(*a,**k):original(*a,**k);raise RuntimeError('after export')
        with patch('rebuild_mvp.quantity_conversion_v2.export',side_effect=fail):self.assertEqual(handle(self.req)['status'],'failed')
        p=Path(self.req['output'])/'数量与包装换算.xlsx';before=digest(p)
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['step'],'exported');self.assertEqual(digest(p),before)

    def test_checkpoint_tampering_refused(self):
        with patch('rebuild_mvp.quantity_conversion_v2.export',side_effect=RuntimeError('stop')):handle(self.req)
        db=sqlite3.connect(Path(self.req['output'])/'candidate.sqlite3')
        try:
            with db:db.execute("update quantity_rows set payload='{}'")
        finally:db.close()
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'TASK_CONFLICT')

    def test_binding_change_refused(self):
        self.run_quantity();self.binding.write_text('{}',encoding='utf-8')
        self.assertEqual(handle(dict(action='current',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')

    def test_code_change_refused(self):
        self.run_quantity()
        with patch('rebuild_mvp.quantity_conversion_v2.code_version',return_value={}):self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')

    def test_semantic_tampering_refused(self):
        r,_=self.run_quantity();ref=r['quantity_source'];p=Path(ref['path']);d=json.loads(p.read_text('utf-8'));d['rows'][0]['quantity']['customs_quantity']['value']['numerator']='999';p.write_text(json.dumps(d),encoding='utf-8')
        with self.assertRaises(ValueError):read_quantity_source_v2({**ref,'sha256':digest(p)})

    def test_actual_run_py(self):
        p=self.root/'request.json';p.write_text(json.dumps({'workflow':'rebuild_mvp_v1',**self.req}),encoding='utf-8')
        r=subprocess.run([sys.executable,'-X','utf8','-B',str(Path(__file__).resolve().parents[2]/'run.py'),'--request',str(p)],capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(r.returncode,0,r.stdout+r.stderr);self.assertEqual(json.loads(r.stdout)['schema'],'arrival-quantity/2')


if __name__=='__main__':unittest.main()
