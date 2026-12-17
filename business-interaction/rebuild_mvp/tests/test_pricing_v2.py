import copy
import json
import sqlite3
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from fractions import Fraction
from unittest.mock import patch
import test_quantity_v2 as QTest
from test_enrichment import book
from rebuild_mvp.service import handle,digest
from rebuild_mvp.xlsxio import read_book,Q
from rebuild_mvp.review_return import overlay
from rebuild_mvp.quantity_math import exact
from rebuild_mvp.quote_values import numeric_text,select_quotes
from rebuild_mvp.pricing_conversion_v2 import read_pricing_source_v2
from rebuild_mvp.pricing_conversion import read_pricing_source
from rebuild_mvp.pricing_v2_math import calculate


def quote(value='35',currency='CNY',unit='pack',role='purchase_list',**extra):
    return {'value':numeric_text(value),'currency':currency,'unit':unit,'role':role,'source_priority':100,
            'identity_scope':'shipment1','packaging_key':'same','evidence':[{'value':value}],**extra}


class QuoteMath(unittest.TestCase):
    def test_exact_long_price_no_context_rounding(self):
        self.assertEqual(numeric_text('123456789012345678901234567890.1200'),'123456789012345678901234567890.12')

    def test_cny_numeric_dedup_and_highest(self):
        r=select_quotes([quote(v) for v in ['31','31.0','35']])
        self.assertEqual(r['selected']['value'],'35');self.assertEqual(len(r['groups']),2);self.assertEqual(len(r['candidates']),3)

    def test_jpy_equal_not_highest(self):
        r=select_quotes([quote(v,'JPY') for v in ['32','32.00']])
        self.assertEqual(len(r['groups']),1);self.assertEqual(r['selected']['value'],'32');self.assertNotIn('highest',r['rule'])

    def test_non_cny_distinct_prices_conflict(self):
        for c in ['JPY','USD','EUR']:
            self.assertIsNone(select_quotes([quote('32',c),quote('35',c)])['selected'])

    def test_currency_unit_packaging_identity_are_separate(self):
        for change in [{'currency':'JPY'},{'unit':'box'},{'packaging_key':'other'},{'identity_scope':'other'}]:
            self.assertIsNone(select_quotes([quote(),quote('99',**change)])['selected'])

    def test_unknown_scope_is_not_a_wildcard(self):
        self.assertIsNone(select_quotes([quote(),quote('99',packaging_key=None)])['selected'])

    def test_main_before_procurement(self):
        r=select_quotes([quote('31',role='business_summary'),quote('99')]);self.assertEqual(r['selected']['value'],'31')

    def test_priority_before_highest(self):
        r=select_quotes([quote('31',source_priority=1),quote('99',source_priority=2)]);self.assertEqual(r['selected']['value'],'31')

    def test_confirmed_before_main(self):
        r=select_quotes([quote('31',confirmed=True,role='reviewed_basics'),quote('99',role='business_summary')]);self.assertEqual(r['selected']['value'],'31')

    def test_price_selection_not_channel_selection(self):
        r=select_quotes([quote('32','JPY',channel='A'),quote('32.00','JPY',channel='B')])
        self.assertEqual(len(r['selected']['equivalent_quotes']),2)

    def quantity(self):return {'quantity':QTest.calculate(1,QTest.facts())}

    def test_cost_not_customs_count(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote('35')]})
        self.assertEqual(r['results']['purchase_amount']['value'],exact(Fraction(350)))
        self.assertEqual(r['quantity_roles']['customs_quantity']['value'],exact(Fraction(20)))

    def test_protected_h_chooses_confirmed_matching_quote(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote('31'),quote('35')]},{'H':'31元'})
        self.assertEqual(r['results']['purchase_amount']['value'],exact(Fraction(310)))
        self.assertEqual(r['selection']['selected']['value'],'31')

    def test_protected_h_without_basis_blocks_cost(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote('35')]},{'H':'31元'})
        self.assertNotIn('purchase_amount',r['results'])

    def test_explicit_comparable_wholesale_ratio(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote('35')],'wholesale_reference':quote('10')})
        self.assertEqual(r['results']['purchase_ratio']['value'],exact(Fraction(7,2)))
        self.assertEqual(r['results']['purchase_ratio_round0']['value'],exact(Fraction(4)))

    def test_missing_zero_cross_currency_wholesale_no_ratio(self):
        for w in [None,quote('0'),quote('10','JPY'),quote('10',unit='box')]:
            f={'purchase_quotes':[quote()]}
            if w:f['wholesale_reference']=w
            self.assertNotIn('purchase_ratio',calculate({},self.quantity(),f)['results'])

    def test_preserved_l_not_actual_or_wholesale(self):
        r=calculate({'price':'100','currency':None},self.quantity(),{'purchase_quotes':[quote()]})
        self.assertNotIn('purchase_ratio',r['results']);self.assertFalse(r['actual_discount_price_bound'])
        for name in ['actual_discount_price','customs_unit_price','customs_amount','reference_tax']:self.assertEqual(r['field_states'][name],'pending')

    def test_i_manual_conflict_kept(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote()],'wholesale_reference':quote('10')},{'I':'99'})
        self.assertEqual(r['field_states']['purchase_ratio_round0'],'conflict')

    def test_math_does_not_mutate_inputs(self):
        q=self.quantity();f={'purchase_quotes':[quote()]};before=copy.deepcopy([q,f]);calculate({},q,f);self.assertEqual([q,f],before)

    def test_missing_cost_quantity_does_not_use_customs_quantity(self):
        q=self.quantity();q['quantity']['purchase_quantity'].update(state='pending',value=None)
        r=calculate({},q,{'purchase_quotes':[quote()]});self.assertNotIn('purchase_amount',r['results'])

    def test_valid_zero_quote_has_zero_cost_not_missing(self):
        r=calculate({},self.quantity(),{'purchase_quotes':[quote('0')]})
        self.assertEqual(r['results']['purchase_amount']['value'],exact(Fraction(0)))


class PricingV2Entry(unittest.TestCase):
    def setUp(self):
        fixture=QTest.UnitEntry('test_box_example_full_entry');fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.f=fixture;self.root=fixture.root
        quantity,contract=fixture.run_quantity();self.quantity=quantity;self.contract=contract
        self.prices=self.root/'prices.xlsx'
        self.records=[['code','CNY','包','31','有效','10包/盒、2张/包','10'],
                      ['code','CNY','包','31.0','有效','10包/盒、2张/包','10'],
                      ['code','CNY','包','35','有效','10包/盒、2张/包','10']]
        self.headers=['商品','币种','计价单位','报价','状态','包装范围','批发价']
        self.write_prices()
        self.binding=self.root/'pricing.json';self.data={'schema':'arrival-price-tax-evidence/2','quantity_source_sha256':quantity['quantity_source']['sha256'],
            'sources':[{'source_id':'p','path':str(self.prices),'sha256':digest(self.prices),'role':'purchase_list','version':'synthetic-v1'}], 'rows':[]}
        for row in contract['rows']:
            self.data['rows'].append({'sheet':row['sheet'],'row':row['row'],'scope':row['scope'],
                'purchase_quotes':[self.fact(n) for n in range(2,5)],'wholesale_reference':self.fact(2,wholesale=True)})
        self.write();self.req=dict(action='prepare',mode='price_tax',batch_id='B',quantity_source=quantity['quantity_source'],pricing_binding=str(self.binding),output=str(self.root/'pricing'))

    def write_prices(self):book(self.prices,headers=self.headers,records=self.records)
    def ref(self,n,col,value=None):
        return {'source_id':'p','sheet':'invoice (計算)','row':n,'column':col,'value':value if value is not None else self.records[n-2][ord(col)-65]}
    def fact(self,n,wholesale=False):
        r=self.records[n-2];col='G' if wholesale else 'D'
        f={'value':r[6] if wholesale else r[3],'currency':r[1],'unit':'pack','unit_basis':'explicit quote unit',
           'evidence':[self.ref(n,col)],'currency_evidence':[self.ref(n,'B')],'unit_evidence':[self.ref(n,'C')],
           'identity_evidence':[{**self.ref(n,'A'),'field':'code'}],'record_state':'effective','status_evidence':[self.ref(n,'E')],
           'packaging_scope':{'value':r[5],'evidence':[self.ref(n,'F')]}}
        if wholesale:f.update(basis='explicit_wholesale_price',meaning_evidence=[self.ref(1,'G',self.headers[6])])
        return f
    def write(self):self.binding.write_text(json.dumps(self.data,ensure_ascii=False),encoding='utf-8')
    def run_price(self):
        r=handle(self.req);self.assertEqual(r.get('step'),'exported',r);return r,read_pricing_source_v2(r['pricing_source'])
    def sync_quotes(self):
        self.write_prices();self.data['sources'][0]['sha256']=digest(self.prices)
        for r in self.data['rows']:r.update(purchase_quotes=[self.fact(n)for n in range(2,len(self.records)+2)],wholesale_reference=self.fact(2,True))
        self.write()

    def test_core_entry_cost_and_h_preservation(self):
        r,d=self.run_price();p=d['rows'][0]['pricing']
        self.assertEqual(p['results']['purchase_amount']['value'],exact(Fraction(350)))
        self.assertEqual(p['quantity_roles']['purchase_quantity']['value'],exact(Fraction(10)))
        self.assertEqual(p['quantity_roles']['customs_quantity']['value'],exact(Fraction(20)))
        self.assertEqual(len(p['selection']['groups']),2);self.assertEqual(len(p['selection']['candidates']),3)
        row=read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values'];self.assertEqual(row.get('H',''),'');self.assertEqual(row['I'],'999')

    def test_cny_totals_not_mixed(self):
        _,d=self.run_price();self.assertEqual(d['totals']['purchase_amount_by_currency']['CNY']['value'],exact(Fraction(700)))

    def test_two_currencies_have_separate_totals(self):
        self.records[1][1]='JPY';self.records[1][3]='32';self.sync_quotes()
        self.data['rows'][0]['purchase_quotes']=[self.fact(2)];self.data['rows'][1]['purchase_quotes']=[self.fact(3)];self.write()
        _,d=self.run_price();totals=d['totals']['purchase_amount_by_currency']
        self.assertEqual(totals['CNY']['value'],exact(Fraction(310)));self.assertEqual(totals['JPY']['value'],exact(Fraction(320)))
        self.assertEqual(totals['CNY']['covered_rows'],1)

    def test_invalid_negative_and_nonfinite_quote_never_cost(self):
        for r in self.data['rows']:
            r['purchase_quotes']=[{**self.fact(2),'value':'NaN'}]
        self.write();_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_jpy_32_and_32_00_no_false_conflict(self):
        self.records=[['code','JPY','包','32','有效','10包/盒、2张/包','10'],['code','JPY','包','32.00','有效','10包/盒、2张/包','10']];self.sync_quotes()
        _,d=self.run_price();self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'32')

    def test_jpy_unequal_no_highest(self):
        self.records[0][1]='JPY';self.records[1][1]='JPY';self.records[2][1]='JPY';self.sync_quotes()
        _,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_cancelled_high_quote_not_used(self):
        self.records[2][4]='作废';self.sync_quotes();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'31')
        self.assertTrue(d['rows'][0]['pricing']['rejected_candidates'])

    def test_borrowed_other_row_status_rejected(self):
        self.data['rows'][0]['purchase_quotes']=[self.fact(4)];self.data['rows'][0]['purchase_quotes'][0]['status_evidence']=[self.ref(2,'E')];self.write()
        _,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_wrong_identity_isolated(self):
        self.records[2][0]='other';self.sync_quotes();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'31')

    def test_wrong_packaging_isolated(self):
        self.records[2][5]='12包/盒、2张/包';self.sync_quotes();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'31')

    def test_missing_packaging_is_not_same_scope(self):
        for r in self.data['rows']:
            for q in r['purchase_quotes']:q.pop('packaging_scope')
        self.write();_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_different_currency_not_added(self):
        self.records[2][1]='JPY';self.sync_quotes();_,d=self.run_price();self.assertEqual(d['totals']['purchase_amount_by_currency'],{})

    def test_mixed_other_currency_label_not_proof(self):
        self.records[0][1]='EUR/GBP';self.sync_quotes()
        for r in self.data['rows']:
            r['purchase_quotes']=[{**self.fact(2),'currency':'EUR'}]
        self.write();_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_actual_discount_binding_field_not_accepted_this_round(self):
        self.data['rows'][0]['invoice_evidence']={'basis':'actual_discount_price'};self.write()
        self.assertEqual(handle(self.req)['error']['code'],'CONFIG_INVALID')

    def test_different_unit_no_direct_cost(self):
        self.records[2][2]='盒';self.sync_quotes()
        for record in self.data['rows']:record['purchase_quotes'][2]['unit']='box'
        self.write();_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_missing_wholesale_no_l_fallback(self):
        for r in self.data['rows']:r.pop('wholesale_reference')
        self.write();_,d=self.run_price();p=d['rows'][0]['pricing'];self.assertIn('purchase_amount',p['results']);self.assertNotIn('purchase_ratio',p['results'])

    def test_unitprice_header_cannot_prove_wholesale(self):
        self.headers[6]='UnitPrice';self.sync_quotes();_,d=self.run_price();self.assertNotIn('purchase_ratio',d['rows'][0]['pricing']['results'])

    def test_legacy_pricing_reader_refuses_v2(self):
        r,_=self.run_price()
        with self.assertRaises(ValueError):read_pricing_source(r['pricing_source'])

    def test_repeat_current_resume_identical(self):
        r,_=self.run_price()
        for req in [self.req,dict(action='current',task_root=self.req['output']),dict(action='resume',task_root=self.req['output'])]:self.assertEqual(handle(req),r)

    def test_upstream_and_non_target_zip_parts_unchanged(self):
        paths=[self.f.source,Path(self.quantity['business_files'][0]),Path(self.quantity['quantity_source']['path']),self.f.r2/'candidate.sqlite3',self.prices]
        before={p:digest(p) for p in paths};r,_=self.run_price();self.assertEqual(before,{p:digest(p) for p in paths})
        with zipfile.ZipFile(self.quantity['business_files'][0])as a,zipfile.ZipFile(r['business_files'][0])as b:
            self.assertEqual(a.namelist(),b.namelist())
            for n in a.namelist():self.assertEqual(a.read(n),b.read(n))

    def test_changed_source_sha_refused(self):
        self.run_price();self.prices.write_bytes(b'changed');self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')

    def test_changed_quantity_output_refused(self):
        self.run_price();Path(self.quantity['business_files'][0]).write_bytes(b'changed');self.assertEqual(handle(dict(action='current',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')

    def test_wrong_quantity_binding_sha_refused(self):
        self.data['quantity_source_sha256']='0'*64;self.write();self.assertEqual(handle(self.req)['error']['code'],'SOURCE_CHANGED')

    def test_interrupted_rows_resume(self):
        from rebuild_mvp.pricing_conversion_v2 import calculate as original
        count=0
        def fail(*a,**k):
            nonlocal count
            count+=1
            if count==2:raise RuntimeError('injected stop')
            return original(*a,**k)
        with patch('rebuild_mvp.pricing_conversion_v2.calculate',side_effect=fail):self.assertEqual(handle(self.req)['status'],'failed')
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['step'],'exported')

    def test_interrupted_export_resume(self):
        from rebuild_mvp.pricing_conversion_v2 import export as original
        def fail(*a,**k):original(*a,**k);raise RuntimeError('after export')
        with patch('rebuild_mvp.pricing_conversion_v2.export',side_effect=fail):self.assertEqual(handle(self.req)['status'],'failed')
        output=Path(self.req['output'])/'价格金额与税金核对.xlsx';before=digest(output)
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['step'],'exported');self.assertEqual(before,digest(output))

    def test_checkpoint_tampering_refused(self):
        with patch('rebuild_mvp.pricing_conversion_v2.export',side_effect=RuntimeError('stop')):handle(self.req)
        db=sqlite3.connect(Path(self.req['output'])/'candidate.sqlite3')
        try:
            with db:db.execute("update pricing_rows set payload='{}'")
        finally:db.close()
        self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'TASK_CONFLICT')

    def test_semantic_tampering_refused(self):
        r,_=self.run_price();ref=r['pricing_source'];p=Path(ref['path']);d=json.loads(p.read_text('utf-8'));d['rows'][0]['pricing']['results']['purchase_amount']['value']['numerator']='999';p.write_text(json.dumps(d),encoding='utf-8')
        with self.assertRaises(ValueError):read_pricing_source_v2({**ref,'sha256':digest(p)})

    def test_actual_run_py(self):
        p=self.root/'request.json';p.write_text(json.dumps({'workflow':'rebuild_mvp_v1',**self.req}),encoding='utf-8')
        r=subprocess.run([sys.executable,'-X','utf8','-B',str(Path(__file__).resolve().parents[2]/'run.py'),'--request',str(p)],capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(r.returncode,0,r.stdout+r.stderr);self.assertEqual(json.loads(r.stdout)['schema'],'arrival-price-tax/2')

    def rebind_original(self,changes=None):
        from xml.etree import ElementTree as ET
        changes=dict(changes or {});i_value=changes.pop('I2',None)
        original=self.root/'rebound.xlsx'
        with zipfile.ZipFile(self.f.source)as z:parts={n:z.read(n) for n in z.namelist()}
        tree=ET.fromstring(parts['xl/worksheets/sheet1.xml'])
        for row in tree.find(Q+'sheetData')[1:]:
            cell=next(c for c in row if c.get('r')=='I'+row.get('r'));row.remove(cell)
            if row.get('r')=='2' and i_value is not None:
                c=ET.SubElement(row,Q+'c',{'r':'I2'});ET.SubElement(c,Q+'f').text='H2/10';ET.SubElement(c,Q+'v').text=i_value
        parts['xl/worksheets/sheet1.xml']=ET.tostring(tree)
        with zipfile.ZipFile(original,'w')as z:
            for n,data in parts.items():z.writestr(n,data)
        r2=self.root/'new-r2';p=handle(dict(action='prepare',mode='review_return',batch_id='B',input_file=str(original),output=str(r2)))
        submitted=self.root/'new-submitted.xlsx';overlay(original,submitted,'invoice (計算)',{'F2':'人工已保存',**changes})
        saved=handle(dict(action='resume',task_root=str(r2),submitted_file=str(submitted),expected_revision=0,expected_reference_sha256=p['reference_sha256']))
        q=handle({**self.f.req,'review_task_root':str(r2),'reviewed_source':saved['reviewed_source'],'output':str(self.root/'new-quantity')})
        self.assertEqual(q['step'],'exported',q);self.quantity=q;self.req['quantity_source']=q['quantity_source']
        self.data['quantity_source_sha256']=q['quantity_source']['sha256'];self.write()

    def test_new_i_only_when_blank_and_wholesale_proved(self):
        self.rebind_original();r,d=self.run_price();cells=read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']
        self.assertEqual(cells['I'],'4');self.assertEqual(cells.get('H',''),'')
        self.assertEqual(d['rows'][0]['pricing']['results']['purchase_ratio']['value'],exact(Fraction(7,2)))

    def test_manual_h_overrides_automatic_highest_with_evidence(self):
        self.rebind_original({'H2':'31元'});r,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['results']['purchase_amount']['value'],exact(Fraction(310)))
        self.assertEqual(read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']['H'],'31元')

    def test_manual_h_conflict_cannot_be_bypassed(self):
        self.rebind_original({'H2':'99元'});_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_original_formulas_errors_and_image_parts_preserved(self):
        from xml.etree import ElementTree as ET
        self.rebind_original({'H2':'31元','I2':'99'})
        r,d=self.run_price();self.assertEqual(read_book(r['business_files'][0])['sheets'][0]['rows'][1]['values']['I'],'99')
        self.assertEqual(read_book(r['business_files'][0])['sheets'][0]['rows'][1]['formulas']['I'],'H2/10')
        self.assertEqual(d['rows'][0]['pricing']['field_states']['purchase_ratio_round0'],'conflict')

    def test_changed_program_refused(self):
        self.run_price()
        with patch('rebuild_mvp.pricing_conversion_v2.code_version',return_value={}):self.assertEqual(handle(dict(action='resume',task_root=self.req['output']))['error']['code'],'SOURCE_CHANGED')

    def test_same_order_other_item_is_not_order_header(self):
        self.records[0].append('PO1');self.records[2].append('PO1');self.headers.append('订单ID');self.sync_quotes()
        fact=self.data['rows'][0]['purchase_quotes'][2]
        fact['status_evidence']=[self.ref(2,'E')];fact['status_order_link']={'quote_order':self.ref(4,'H'),'status_order':self.ref(2,'H')}
        self.data['rows'][0]['purchase_quotes']=[fact];self.write();_,d=self.run_price();self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])

    def test_explicit_order_header_status_join_accepted(self):
        self.records[2].append('PO1');self.headers.append('订单ID');self.sync_quotes()
        header=self.root/'orders.xlsx';book(header,headers=['订单ID','状态'],records=[['PO1','有效']])
        self.data['sources'].append({'source_id':'o','path':str(header),'sha256':digest(header),'role':'purchase_order','version':'synthetic-order-v1'})
        status={'source_id':'o','sheet':'invoice (計算)','row':2,'column':'B','value':'有效'}
        order={**status,'column':'A','value':'PO1'}
        fact=self.fact(4);fact['status_evidence']=[status];fact['status_order_link']={'quote_order':self.ref(4,'H'),'status_order':order}
        self.data['rows'][0]['purchase_quotes']=[fact];self.write();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['results']['purchase_amount']['value'],exact(Fraction(350)))

    def test_main_quote_priority_full_entry(self):
        source={**self.data['sources'][0],'source_id':'m','role':'business_summary'};self.data['sources'].append(source)
        quote=self.fact(2)
        def change(v):
            if isinstance(v,dict):return {k:('m' if k=='source_id' and x=='p' else change(x)) for k,x in v.items()}
            if isinstance(v,list):return [change(x) for x in v]
            return v
        self.data['rows'][0]['purchase_quotes']=[change(quote),self.fact(4)];self.write();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'31')

    def test_main_price_missing_unit_not_replaced_by_other_price(self):
        source={**self.data['sources'][0],'source_id':'m','role':'business_summary'};self.data['sources'].append(source)
        quote=self.fact(2)
        def change(v):
            if isinstance(v,dict):return {k:('m' if k=='source_id' and x=='p' else change(x)) for k,x in v.items()}
            if isinstance(v,list):return [change(x) for x in v]
            return v
        quote=change(quote);quote.pop('unit_evidence')
        self.data['rows'][0]['purchase_quotes']=[quote,self.fact(4)];self.write();_,d=self.run_price()
        self.assertNotIn('purchase_amount',d['rows'][0]['pricing']['results'])
        self.assertEqual(d['rows'][0]['pricing']['selection']['reason'],'PRIMARY_QUOTE_BASIS_PENDING')

    def test_explicitly_cancelled_main_quote_is_not_adopted(self):
        self.records[0][4]='作废';self.sync_quotes()
        self.data['sources'].append({**self.data['sources'][0],'source_id':'m','role':'business_summary'})
        q=self.fact(2)
        def change(v):
            if isinstance(v,dict):return {k:('m' if k=='source_id' and x=='p' else change(x)) for k,x in v.items()}
            if isinstance(v,list):return [change(x) for x in v]
            return v
        self.data['rows'][0]['purchase_quotes']=[change(q),self.fact(4)];self.write();_,d=self.run_price()
        self.assertEqual(d['rows'][0]['pricing']['selection']['selected']['value'],'35')
        self.assertTrue(d['rows'][0]['pricing']['rejected_candidates'])

    def test_quantity_v2_binding_v1_rejected(self):
        self.data['schema']='arrival-price-tax-evidence/1';self.write();self.assertEqual(handle(self.req)['error']['code'],'CONFIG_INVALID')

    def test_quantity_v1_binding_v2_rejected(self):
        binding=self.root/'legacy-quantity.json';data=copy.deepcopy(self.f.data);data['schema']='arrival-quantity-evidence/1';binding.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        q=handle({**self.f.req,'quantity_binding':str(binding),'output':str(self.root/'legacy-quantity')})
        self.assertEqual(q['quantity_source']['schema'],'arrival-quantity/1')
        self.req['quantity_source']=q['quantity_source'];self.assertEqual(handle(self.req)['error']['code'],'CONFIG_INVALID')


if __name__=='__main__':unittest.main()
