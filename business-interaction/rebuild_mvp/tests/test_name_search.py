"""Deterministic name-completion behavior, not business/Agent approval."""
from copy import deepcopy
from pathlib import Path
import json,tempfile,unittest
from rebuild_mvp import name_search as N
from rebuild_mvp.service import MvpError
from test_strict_flow import record,batch

def row(code='',ja='商品 朱雀野Allen24'):
    r=batch(code=code,ja=ja)['rows'][0];r['row_id']='row-one'
    return r
def rec(n=1,role='purchase_list',**fields):
    return record(role,n,**fields)
def run(records,r=None,queries=None):return N.apply([r or row()],{'records':records},queries)[0]
def value(r,f):return r['values'].get(f)
def item(n=1,**extra):
    f=dict(scope={'packaging_unit':'explicit-same-sku-pack'},name='商品',sku_name='朱雀野Allen',yd='YD1',sku='SKU1',image_url='https://example.com/a.png')
    f.update(extra);return rec(n,**f)

class Names(unittest.TestCase):
    def test_complete_suffix_preserved(self):
        for a,b in [('朱雀野Allen24','朱雀野Allen'),('枣Ryu10','枣Ryu'),('贞德〔Alter〕2','贞德〔Alter〕'),('文件夹A16','文件夹A'),('2B','2B'),('9S','9S')]:
            self.assertEqual(N.key(a),b)
    def test_version_markers_and_middle_digits_preserved(self):
        for text in ['商品 ver2','角色2B','商品 第2','商品 V2']:self.assertEqual(N.key(text),text)
    def test_both_name_parts_can_remove_terminal_digits(self):
        r=run([item(name='商品10',sku_name='朱雀野Allen2')],row(ja='商品24 朱雀野Allen16'))
        self.assertEqual(value(r,'yd'),'YD1')
    def test_empty_jan_complete_pair(self):
        r=run([item()]);self.assertEqual(value(r,'sku'),'SKU1');self.assertEqual(value(r,'image_url'),'https://example.com/a.png')
        self.assertEqual(r['raw']['code'],'')
    def test_wrong_jan_still_searches_original_name(self):self.assertEqual(value(run([item()],row(code='WRONG')),'yd'),'YD1')
    def test_prefix_is_not_complete_identity(self):
        self.assertIsNone(value(run([item()],row(ja='商品 朱雀野')),'yd'))
    def test_product_group_without_spec_not_unique_identity(self):
        self.assertIsNone(value(run([item()],row(ja='商品')),'yd'))
    def test_full_original_alias_can_identify(self):
        r=run([item(ja='日本商品 アレン')],row(ja='日本商品 アレン'));self.assertEqual(value(r,'yd'),'YD1')
    def test_main_japanese_name_fills_basic_fields(self):
        r=run([rec(role='business_summary',ja='日本原名',name='中文主表名',specification='规格',category='摆件',yd='YD1')],row(ja='日本原名'))
        self.assertEqual(value(r,'name'),'中文主表名');self.assertEqual(value(r,'category'),'摆件')
    def test_known_code_has_picture_priority(self):
        r=run([item(code='123',image_url='https://example.com/code.png'),item(2,image_url='https://example.com/name.png')],row(code='123'))
        self.assertEqual(value(r,'image_url'),'https://example.com/code.png')
        self.assertTrue(r.get('name_search_conflicts'))
    def test_code_record_without_picture_can_fill_from_proven_name(self):
        r=run([item(code='123',image_url=''),item(2,image_url='https://example.com/name.png')],row(code='123'))
        self.assertEqual(value(r,'image_url'),'https://example.com/name.png')
    def test_existing_confirmed_values_kept(self):
        r=row();r['values']={'name':'人工名称','yd':'YDMAN','image_url':'https://example.com/manual.png'}
        r['evidence']={f:[{'source_id':'manual','row':5,'column':'Q'}]for f in r['values']}
        out=run([item()],r);self.assertEqual(out['values'],r['values'])
    def test_existing_matched_record_only_missing_fields(self):
        r=row();r['values']={'name':'商品','specification':'朱雀野Allen'}
        r['evidence']={f:[{'source_id':'master','row':5,'column':'F'}]for f in r['values']}
        out=run([item()],r);self.assertEqual(value(out,'sku'),'SKU1');self.assertEqual(value(out,'name'),'商品')
    def test_main_price_wins(self):
        main=rec(role='business_summary',ja='日本原名',name='商品',specification='朱雀野Allen',price='31',currency='JPY',unit='包')
        purchase=item(ja='日本原名',price='35',currency='CNY',unit='包')
        r=run([main,purchase],row(ja='日本原名'));self.assertEqual(value(r,'purchase_price'),'31日元')
    def test_cny_exact_dedup_highest(self):
        r=run([item(1,price='31',currency='CNY',unit='包'),item(2,price='31.0',currency='CNY',unit='包'),item(3,price='35',currency='CNY',unit='包')])
        self.assertEqual(value(r,'purchase_price'),'35元');self.assertGreaterEqual(len(r['evidence']['purchase_price']),1)
    def test_yen_equal_numeric_dedup(self):
        r=run([item(1,price='32',currency='JPY',unit='包'),item(2,price='32.00',currency='JPY',unit='包')])
        self.assertIsNotNone(value(r,'purchase_price'))
    def test_yen_different_prices_not_highest(self):
        self.assertIsNone(value(run([item(1,price='32',currency='JPY',unit='包'),item(2,price='35',currency='JPY',unit='包')]),'purchase_price'))
    def test_currency_unit_groups_not_mixed(self):
        for currency,unit in [('JPY','包'),('CNY','盒')]:
            self.assertIsNone(value(run([item(1,price='31',currency='CNY',unit='包'),item(2,price='35',currency=currency,unit=unit)]),'purchase_price'))
    def test_missing_packaging_scope_is_not_same_scope(self):
        r=run([item(1,price='31',currency='CNY',unit='包',scope={}),item(2,price='35',currency='CNY',unit='包',scope={})])
        self.assertIsNone(value(r,'purchase_price'))
    def test_no_price_does_not_block_url(self):
        r=run([item()]);self.assertIsNone(value(r,'purchase_price'));self.assertIsNotNone(value(r,'image_url'))
    def test_invalid_quote_does_not_supply_price(self):
        self.assertIsNone(value(run([item(price='35',currency='CNY',unit='包',status='已取消')]),'purchase_price'))
    def test_price_does_not_select_channel_or_yd(self):
        r=run([item(1,price='31',currency='CNY',unit='包',channel='A',yd='YD1'),item(2,price='35',currency='CNY',unit='包',channel='B',yd='YD2')])
        self.assertEqual(value(r,'purchase_price'),'35元');self.assertIsNone(value(r,'yd'));self.assertIsNone(value(r,'channel'))
    def test_multiple_urls_not_first(self):
        self.assertIsNone(value(run([item(),item(2,image_url='https://example.com/b.png')]),'image_url'))
    def test_duplicate_records_all_evidence_preserved(self):
        r=run([item(),item(2)]);self.assertEqual(len(r['evidence']['image_url']),2)
    def test_no_image_does_not_block_sku(self):
        r=run([item(image_url='')]);self.assertEqual(value(r,'sku'),'SKU1');self.assertIsNone(value(r,'image_url'))
    def test_cross_spec_form_not_adopted(self):
        for spec in ['朱雀野Allen立牌','朱雀野Allen金色','朱雀野Allen〔Alter〕']:
            self.assertIsNone(value(run([item(sku_name=spec)]),'yd'))
    def test_code_spec_conflict_not_bypassed(self):
        r=run([item(code='123'),item(2,code='123',sku_name='其他规格')],row(code='123'))
        self.assertIsNone(value(r,'yd'));self.assertTrue(any(i['code']=='NAME_IDENTITY_CONFLICT'for i in r['issues']))
    def test_translation_only_unique_hit_stays_candidate(self):
        r=run([item()],row(ja='日本語 アレン'),{'row-one':[{'query_zh':'商品 朱雀野Allen','source':'model'}]})
        self.assertIsNone(value(r,'yd'));self.assertFalse(r['name_search']['selected_records'])
    def test_translated_query_retrieves_evidence_not_facts(self):
        r=run([item()],row(ja='日本語 アレン'),{'row-one':[{'query_zh':'商品','source':'model'}]})
        self.assertTrue(r['name_search']['candidate_records']);self.assertIsNone(value(r,'sku'))
    def test_translation_with_original_alias_can_adopt(self):
        r=run([item(ja='日本語 アレン')],row(ja='日本語 アレン'),{'row-one':[{'query_zh':'商品','source':'model'}]})
        self.assertEqual(value(r,'sku'),'SKU1')
    def test_unexplained_extra_text_not_dropped(self):
        self.assertIsNone(value(run([item()],row(ja='商品 朱雀野Allen24（特殊版）')),'yd'))
    def test_raw_data_original_cells_order_immutable(self):
        r=row();original=deepcopy(r);out=run([item()],r)
        for f in ['raw','raw_cells','row_id','source_row']:self.assertEqual(out[f],original[f])
        self.assertEqual(r,original)
    def test_main_material_stays_reference_not_formal(self):
        r=run([rec(role='business_summary',ja='日本原名',name='中文名',material='ABS')],row(ja='日本原名'))
        self.assertEqual(value(r,'material_reference'),'ABS');self.assertIsNone(value(r,'material'))
    def test_same_original_alias_cross_product_is_conflict(self):
        r=run([item(1,ja='日本原名',name='商品A'),item(2,ja='日本原名',name='商品B',sku='SKU2')],row(ja='日本原名'))
        self.assertEqual(r['name_search']['status'],'conflict');self.assertIsNone(value(r,'yd'))
    def test_master_partial_price_cannot_be_hidden(self):
        a=rec(role='business_summary',ja='日本原名',name='商品',price='31',currency='JPY',unit='包')
        b=rec(2,role='business_summary',ja='日本原名',name='商品')
        r=run([a,b],row(ja='日本原名'));self.assertIsNone(value(r,'purchase_price'))
    def test_new_display_is_candidate_only_no_cross_spec_highest(self):
        r=run([item(1,price='31',currency='CNY',unit='包'),item(2,sku_name='其他',price='35',currency='CNY',unit='包')],row(ja='日本原名'),{'row-one':[{'query_zh':'商品','source':'model'}]})
        N.display_candidates([r],{'candidate_review':{'enabled':True}})
        self.assertIn('31',value(r,'purchase_price'));self.assertIn('35',value(r,'purchase_price'))
        self.assertIn('purchase_price',r['review_candidates']);self.assertIsNone(N.trusted(r,'purchase_price'))
    def test_dg_plus_confirmed_yd_retains_picture_only_scope(self):
        r=row(code='123',ja='不对应的原文');r['values']['yd']='YD1';r['evidence']['yd']=[{'source_id':'manual','column':'Q','row':2}]
        out=run([item(sku='DG123',price='35',currency='CNY',unit='包')],r)
        self.assertIsNotNone(value(out,'image_url'));self.assertIsNone(value(out,'purchase_price'))
    def test_dg_without_confirmed_yd_does_not_supply_picture(self):
        out=run([item(sku='DG123')],row(code='123',ja='不对应的原文'))
        self.assertIsNone(value(out,'image_url'))
    def test_new_name_match_can_bridge_explicit_sku_for_missing_fields(self):
        a=rec(role='business_summary',ja='日本原名12',name='商品',specification='朱雀野Allen',code='ACTUAL')
        b=item(code='ACTUAL',price='35',currency='CNY',unit='包')
        out=run([a,b],row(code='WRONG',ja='日本原名24'))
        self.assertEqual(value(out,'sku'),'SKU1');self.assertEqual(value(out,'purchase_price'),'35元');self.assertIsNotNone(value(out,'image_url'))
    def test_new_name_match_cannot_bridge_by_yd_alone(self):
        a=rec(role='business_summary',ja='日本原名12',name='商品',specification='朱雀野Allen',code='ACTUAL',yd='YD1')
        b=item(code='OTHER',price='35',currency='CNY',unit='包')
        out=run([a,b],row(code='WRONG',ja='日本原名24'))
        self.assertIsNone(value(out,'sku'));self.assertIsNone(value(out,'purchase_price'))
    def test_main_mixed_lookup_ascii_complete_title(self):
        r=run([rec(role='business_summary',code='Paradox Live Allen12',name='中文商品',specification='Allen')],row(ja='Paradox Live Allen24'))
        self.assertEqual(value(r,'name'),'中文商品')
    def test_original_partial_name_is_candidate_only_in_unified_pool(self):
        r=run([item(ja='日本商品 アレン 特殊版')],row(ja='日本商品 アレン'))
        self.assertTrue(r['name_search']['candidate_records']);self.assertIsNone(value(r,'yd'))
    def test_empty_key_does_not_become_wildcard(self):
        self.assertEqual(N.key('123'),'123');self.assertIsNone(value(run([item()],row(ja='')),'yd'))
    def test_no_field_can_have_adoption_without_source(self):
        r=run([item(price='31',currency='CNY',unit='包')])
        for f,v in r['values'].items():self.assertTrue(r['evidence'][f],f)

class QueryProtocol(unittest.TestCase):
    def setUp(self):
        self.rows=[row(ja='日本商品')];self.job={'task_id':'fixed'}
        self.reqs=N.requests(self.rows,self.job,{})
        self.job['name_query_requests']=self.reqs;self.req=self.reqs[0]
        self.response={k:self.req[k]for k in ['request_id','row_id','original_japanese']}
        self.response.update(query_zh='中文检索词',source='model translation; retrieval only')
    def test_request_id_deterministic(self):self.assertEqual(self.reqs,N.requests(self.rows,self.job,{}))
    def test_same_response_reuses(self):
        result=N.query_responses(self.job,{},[self.response])
        self.assertEqual(result,N.query_responses(self.job,result,[self.response]))
    def test_changed_response_refused(self):
        prior=N.query_responses(self.job,{},[self.response]);changed={**self.response,'query_zh':'另一译名'}
        with self.assertRaises(MvpError):N.query_responses(self.job,prior,[changed])
    def test_wrong_request_row_or_original_refused(self):
        for f in ['request_id','row_id','original_japanese']:
            with self.subTest(field=f),self.assertRaises(MvpError):N.query_responses(self.job,{},[{**self.response,f:'wrong'}])
    def test_provenance_required(self):
        with self.assertRaises(MvpError):N.query_responses(self.job,{},[{**self.response,'source':''}])
    def test_cannot_submit_price_or_adopted_field(self):
        with self.assertRaises(MvpError):N.query_responses(self.job,{},[{**self.response,'purchase_price':'35'}])
    def test_valid_response_stops_duplicate_requests(self):
        q=N.query_responses(self.job,{},[self.response])
        self.assertFalse(N.requests(self.rows,self.job,q))
    def test_all_responses_validate_before_persistence(self):
        original={}
        with self.assertRaises(MvpError):N.query_responses(self.job,original,[self.response,{**self.response,'row_id':'other'}])
        self.assertEqual(original,{})
