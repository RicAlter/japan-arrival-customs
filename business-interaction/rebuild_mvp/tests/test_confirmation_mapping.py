import copy,unittest
import math
from fractions import Fraction as F
from unittest.mock import patch
from rebuild_mvp.confirmation_mapping import packaging,product_dimensions,map_rows,cost_columns,private_identity_tokens
from rebuild_mvp.confirmation_pair import current,internal_plan
from rebuild_mvp.service import MvpError
from rebuild_mvp.projection_export import author_plan,sum_roundoff

def fixture():
    v={'A':'DA01','B':'JP','C':'1234567890123','F':'内部商品名角色Allen','G':'卡片整盒89','J':'カード(単位/BOX)','K':'1','L':'100','M':'100','N':'收藏卡片','O':'纸','P':'私有渠道','Q':'YD-PRIVATE','T':'卡片旧8枚','U':'1','V':'17','W':'是'}
    a={'A':'DA01','B':'JP','C':v['C'],'I':v['J'],'L':'17','M':'1','N':'100','O':'100','V':'6'}
    b={'C':v['C'],'G':v['J'],'H':'1','I':'1','J':'100','K':'100','L':'收藏卡片','M':'纸','N':'1','O':'0','P':'13','Q':'0','R':'13'}
    row=lambda values,n=2:{'row':n,'values':values,'formulas':{}}
    original={'sheets':[{'rows':[row({},1),row(v),row({},3)]},{'rows':[row({'E':'容積横(CM)','F':'容積幅(CM)','G':'容積高(CM)'},1),row({'A':'DA01','B':'5.5','C':'1','D':'5.5','E':'40','F':'30','G':'20'})]}]}
    return original,{'sheets':[{'rows':[row({},1),row(a),row({},3)]}]},{'sheets':[{'name':'invoice','rows':[row({},1),row(b),row({},3)]}]}

class ConfirmationMappingTests(unittest.TestCase):
    def test_existing_fields_are_used_not_blanket_pending(self):
        o,a,b=fixture();rows,trace,issues,_=map_rows(o,a,b);v=rows[0]['values']
        self.assertEqual((v['C'],v['I'],v['M'],v['O']),('カード(単位/BOX)','收藏卡片','纸','17件/盒'))
        self.assertEqual(v['P'],6*17);self.assertEqual({x['column']for x in issues},{'H','L','N'})
        self.assertNotIn('YD-PRIVATE',str(v));self.assertNotIn('内部商品名',str(v));self.assertNotIn('私有渠道',str(v))

    def test_packaging_preserves_confirmation_not_spec_suffix(self):
        self.assertEqual(packaging({'G':'整盒89','V':'17'}),'17件/盒')
        self.assertEqual(packaging({'J':'缶バッジ5個セット','G':'套组3','V':'5'}),'5件/套')
        self.assertEqual(packaging({'T':'本体','V':'1'}),'单件')
        self.assertEqual(packaging({'G':'角色Allen10','V':'2'}),'2件/确认到货单位')

    def test_only_explicit_product_size(self):
        self.assertIsNone(product_dimensions('特典カード NO COMMERCIAL VALUE 2026'))
        self.assertEqual(product_dimensions('カード サイズ：H80×W50mm'),'H80×W50mm')

    def test_partial_size_reference_not_promoted(self):
        o,a,b=fixture();o['sheets'][0]['rows'][1]['values']['R']='主体:亚克力(3mm厚)/夹子:黄铜'
        rows,_,issues,_=map_rows(o,a,b);self.assertEqual(rows[0]['values']['N'],'厚3mm（仅厚度参考）')
        self.assertEqual(rows[0]['cells']['N']['state'],'reference');self.assertTrue(any(x['column']=='N'for x in issues))

    def test_carton_dimensions_and_no_double_count(self):
        o,a,b=fixture()
        for bk in [o,a,b]:
            row=copy.deepcopy(bk['sheets'][0]['rows'][1]);row['row']=3;bk['sheets'][0]['rows'].insert(2,row);bk['sheets'][0]['rows'][-1]['row']=4
        rows,*_=map_rows(o,a,b)
        self.assertEqual(rows[0]['values']['T'],'0.4 / 0.3 / 0.2');self.assertEqual(rows[0]['values']['Z'],.024)
        self.assertNotIn('Q',rows[1]['values']);self.assertNotIn('T',rows[1]['values']);self.assertNotIn('Z',rows[1]['values'])

    def test_unknown_dimension_unit_rejected(self):
        o,a,b=fixture();o['sheets'][1]['rows'][0]['values']['E']='Length'
        with self.assertRaisesRegex(ValueError,'unit'):map_rows(o,a,b)

    def test_identity_and_quantity_drift(self):
        o,a,b=fixture();a['sheets'][0]['rows'][1]['values']['C']='OTHER'
        with self.assertRaisesRegex(ValueError,'identity'):map_rows(o,a,b)
        o,a,b=fixture();a['sheets'][0]['rows'][1]['values']['L']='18'
        with self.assertRaisesRegex(ValueError,'quantity'):map_rows(o,a,b)

    def test_zero_rate_cost_and_purchase_role_separate(self):
        o,a,b=fixture();o['sheets'][0]['rows'][1]['values']['H']='920元'
        cost,missing=cost_columns(b,F('0.13'));self.assertFalse(missing)
        self.assertEqual(cost[2],{'U':F(13),'V':F(113),'W':F(113),'X':F(113)})
        self.assertEqual(map_rows(o,a,b)[0][0]['values']['G'],6)

    def test_missing_tax_not_zero_cost(self):
        _,_,b=fixture();b['sheets'][0]['rows'][1]['values']['O']=''
        cost,missing=cost_columns(b,F('.13'));self.assertEqual(cost,{});self.assertEqual(missing,[2])

    def test_tax_cache_conflict_rejected(self):
        _,_,b=fixture();b['sheets'][0]['rows'][1]['values']['R']='14'
        with self.assertRaisesRegex(ValueError,'cache'):cost_columns(b,F('.13'))

    def test_no_input_mutation(self):
        o,a,b=fixture();old=copy.deepcopy([o,a,b]);map_rows(o,a,b);cost_columns(b,F('.13'));self.assertEqual([o,a,b],old)

    def test_generic_short_word_is_not_private_identity(self):
        o,a,b=fixture();self.assertIn('内部商品名角色Allen',private_identity_tokens(o['sheets'][0]['rows'][1:-1]))
        o['sheets'][0]['rows'][1]['values']['F']='特典'
        tokens=private_identity_tokens(o['sheets'][0]['rows'][1:-1]);self.assertNotIn('特典',tokens);self.assertIn('YD-PRIVATE',tokens)
        o['sheets'][0]['rows'][1]['values']['Q']='特典';self.assertNotIn('特典',private_identity_tokens(o['sheets'][0]['rows'][1:-1]))
        o['sheets'][0]['rows'][1]['values']['Q']='YD1';self.assertIn('YD1',private_identity_tokens(o['sheets'][0]['rows'][1:-1]))

    def test_cost_formulas_keep_original_price_tax_basis(self):
        _,_,b=fixture();cost,missing=cost_columns(b,F('.13'))
        plan=internal_plan(b,cost,missing,__import__('pathlib').Path('unused'),{'node_modules':'unused'})['views'][0]
        self.assertEqual(plan['formulas']['U2'],'IF(ISNUMBER(O2),R2*H2,"")');self.assertEqual(plan['formulas']['V2'],'IF(ISNUMBER(O2),J2+P2+Q2,"")')
        self.assertEqual(plan['formulas']['X2'],'IF(ISNUMBER(O2),K2+U2,"")')

    def test_missing_tax_receives_blank_guarded_future_formulas(self):
        _,_,b=fixture();b['sheets'][0]['rows'][1]['values']['O']=''
        cost,missing=cost_columns(b,F('.13'));plan=internal_plan(b,cost,missing,__import__('pathlib').Path('unused'),{'node_modules':'unused'})['views'][0]
        self.assertEqual(plan['blank_tax_formulas'],['P2','Q2','R2']);self.assertIn('ISNUMBER(O2)',plan['formulas']['X2'])

    def test_task_config_tamper_rejected_before_business(self):
        with self.assertRaises(MvpError):current({'mode':'confirmation_pair','config':{},'code':{},'task_id':'tampered'})

    def test_dimension_display_merge_does_not_overwrite_fields(self):
        o,a,b=fixture();rows,*_=map_rows(o,a,b)
        plan=author_plan(rows,{},__import__('pathlib').Path('unused.xlsx'),{'node_modules':'unused'},[2])
        self.assertIn('T2:X2',plan['merges'])
        rows[0]['values']['C']='日方完整描述'*100
        fitted=author_plan(rows,{},__import__('pathlib').Path('unused.xlsx'),{'node_modules':'unused'},[2],True)
        self.assertGreater(fitted['row_heights']['2'],plan['layout']['data_height']);rows[0]['values']['U']='actual field'
        with self.assertRaises(MvpError):author_plan(rows,{},__import__('pathlib').Path('unused.xlsx'),{'node_modules':'unused'},[2])

    def test_volume_cache_tolerance_is_bounded_and_not_money(self):
        term=.1;total=16.;plan={'footer_row':162,'formulas':{'Z162':'SUM(Z2:Z161)','P162':'SUM(P2:P161)'},'matrix':[[None]*26]+[[None]*15+[term]+[None]*9+[term]for _ in range(160)]}
        residue=total+7*math.ulp(total)
        self.assertIsNotNone(sum_roundoff(plan,162,26,total,str(residue)))
        self.assertIsNone(sum_roundoff(plan,162,26,total,str(total+9*math.ulp(total))))
        self.assertIsNone(sum_roundoff(plan,162,16,total,str(residue)))

if __name__=='__main__':unittest.main()
