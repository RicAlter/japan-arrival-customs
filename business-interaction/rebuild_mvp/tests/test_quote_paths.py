import copy
import unittest
from rebuild_mvp.quote_values import group_display
from rebuild_mvp.candidate_pipeline import apply_candidates
from rebuild_mvp.candidate_display import export_marks
from rebuild_mvp.reviewed import enrich_reviewed
from test_matching import run,record
from test_strict_flow import run as strict,record as rec
from test_reviewed import row as reviewed_row,item


class QuotePaths(unittest.TestCase):
    def test_main_jpy_same_numeric_no_false_conflict(self):
        records=[rec('business_summary',i+1,code='4573643350147',price=p,currency='JPY',unit='包')for i,p in enumerate(['32','32.00'])]
        r=strict(records);self.assertEqual(r['values']['purchase_price'],'32日元');self.assertEqual(len(r['evidence']['purchase_price']),2)

    def test_main_different_price_stays_conflict(self):
        r=strict([rec('business_summary',i+1,code='4573643350147',price=p,currency='JPY',unit='包')for i,p in enumerate(['32','35'])])
        self.assertNotIn('purchase_price',r['values'])

    def test_invalid_main_quote_not_compared_with_valid_quote(self):
        r=strict([rec('business_summary',1,code='4573643350147',price='32',currency='JPY',unit='包',status='作废'),
                  rec('business_summary',2,code='4573643350147',price='35',currency='JPY',unit='包',status='有效')])
        self.assertEqual(r['values']['purchase_price'],'35日元');self.assertEqual(len(r['evidence']['purchase_price']),1)
        self.assertEqual(len(r['inactive_main_price_candidates']),1)

    def test_procurement_jpy_same_price_different_channel_not_price_conflict(self):
        r=run([record('purchase_list',i+1,code='1234567890123',price=p,currency='JPY',unit='个',channel=c)for i,(p,c)in enumerate([('32','A'),('32.00','B')])])
        self.assertEqual(r['values']['purchase_price'],'32日元');self.assertEqual(len(r['evidence']['purchase_price']),2)
        self.assertNotIn('channel',r['values'])

    def test_procurement_unknown_packaging_not_merged(self):
        r=run([record('purchase_list',i+1,code='1234567890123',price=p,currency='CNY',unit='包')for i,p in enumerate(['31','35'])])
        self.assertNotIn('purchase_price',r['values'])

    def test_procurement_source_priority_before_cny_max(self):
        a=record('purchase_list',1,code='1234567890123',price='31',currency='CNY',unit='个');b=record('purchase_list',2,code='1234567890123',price='99',currency='CNY',unit='个')
        a['scope']['priority']=1;b['scope']['priority']=2;r=run([a,b]);self.assertEqual(r['values']['purchase_price'],'31元')

    def test_reviewed_jpy_precision_not_conflict(self):
        r=reviewed_row();enrich_reviewed(r,[item(reviewed_price='32日元'),item(reviewed_price='32.00日元')],preserve_confirmed=True)
        self.assertEqual(r['values']['purchase_price'],'32日元');self.assertEqual(len(r['evidence']['purchase_price']),2)

    def test_reviewed_unlabelled_same_original_field_numeric(self):
        r=reviewed_row();enrich_reviewed(r,[item(reviewed_price='32'),item(reviewed_price='32.00')],preserve_confirmed=True)
        self.assertEqual(r['values']['purchase_price'],'32')

    def test_reviewed_currency_difference_not_deduplicated(self):
        r=reviewed_row();enrich_reviewed(r,[item(reviewed_price='32元'),item(reviewed_price='32日元')],preserve_confirmed=True)
        self.assertNotIn('purchase_price',r['values'])

    def test_candidate_jpy_same_numeric_merges_all_evidence(self):
        r={'row_id':'r','source_row':2,'raw':{'code':'1','ja':'商品'},'matching':{'path':'unresolved'},'values':{},'evidence':{},'issues':[{'field':'purchase_price','code':'PROCUREMENT_CONFLICT','candidates':[{'value':v,'currency':'JPY','unit':'个','sources':[{'source_id':'s','sheet':'采购','row':i+1,'column':'H'}]}for i,v in enumerate(['32','32.00'])]}]}
        apply_candidates([r],{'candidate_review':{'enabled':True},'sources':[]})
        self.assertEqual(len(r['review_candidates']['purchase_price']['options']),1);self.assertEqual(len(r['evidence']['purchase_price']),2)

    def test_other_currency_display_exact_evidence_preserved(self):
        choices=[(p,{'currency':'EUR','unit':'pack','packaging_unit':'same','source_id':'s','row':i})for i,p in enumerate(['32EUR','32.00EUR'])]
        r=group_display(choices);self.assertEqual(len(r),1);self.assertEqual(len(r[0][1]),2)

    def test_same_number_different_currency_unit_not_deduplicated(self):
        a=('32JPY',{'currency':'JPY','unit':'pack'})
        for b in [('32CNY',{'currency':'CNY','unit':'pack'}),('32JPY',{'currency':'JPY','unit':'box'})]:self.assertEqual(len(group_display([a,b])),2)

    def test_long_equal_quote_values_not_context_rounded(self):
        value='123456789012345678901234567890123456789'
        r=run([record('purchase_list',i+1,code='1234567890123',price=p,currency='JPY',unit='个')for i,p in enumerate([value,value+'.0'])])
        self.assertEqual(r['values']['purchase_price'],value+'日元')

    def test_explicit_zero_quote_not_missing(self):
        r=run([record('purchase_list',code='1234567890123',price='0',currency='CNY',unit='个')])
        self.assertEqual(r['values']['purchase_price'],'0元')

    def test_explicit_actual_zero_not_replaced_by_regular_quote(self):
        r=run([record('purchase_list',code='1234567890123',actual_price='0',price='99',currency='CNY',unit='个')])
        self.assertEqual(r['values']['purchase_price'],'0元')


if __name__=='__main__':unittest.main()
