import unittest,itertools,random
from fractions import Fraction as F
from rebuild_mvp.historical_math import calculate,exact_tail,select_rate
class HistoricalMath(unittest.TestCase):
 def v(self,**kw):return {**dict(C='code',N='徽章',O='马口铁',K='3',L='1392',M='4176',U='3',V='5',T='旧参考3枚'),**kw}
 def calc(self,**kw):return calculate([{'row':6,'values':self.v(**kw)}],[],[],F(13,100))[0]
 def test_confirmed_values_override_old_reference(self):
  r=self.calc();self.assertEqual(r['q'],15);self.assertEqual(r['factor'],5);self.assertEqual(r['piece_price'],F(1392,5))
 def test_body_and_multilayer_roles(self):
  self.assertEqual(self.calc(K='3840',L='62',M='238080',U='192',V='40')['q'],7680)
  self.assertEqual(self.calc(K='1',L='619',M='619',U='1',V='1')['q'],1)
 def test_original_quantity_and_per_box_are_different(self):
  r=self.calc(K='60',L='202',M='12120',U='5',V='36');self.assertEqual(r['factor'],3);self.assertEqual(r['per_box_original_units'],12)
 def test_existing_x_conflict_not_overwritten(self):
  with self.assertRaisesRegex(ValueError,'X conflicts'):self.calc(X='99')
 def test_invalid_physical_values(self):
  for x in ['0','-1','.5']:
   with self.assertRaises(ValueError):self.calc(U=x)
 def test_tax_zero_valid(self):
  v=self.v();h=[dict(code='code',category='徽章',material='马口铁',rate=F(0),source_row=2)]
  r=calculate([dict(row=2,values=v)],h,[],F(13,100))[0];self.assertEqual(r['rate'],0);self.assertEqual(r['duty_per_original_unit'],0)
 def test_history_conflict_not_first(self):
  h=[dict(code='code',category='徽章',material='马口铁',rate=F(x),source_row=i)for i,x in enumerate(['.08','.07'])]
  self.assertIsNone(select_rate(self.v(),h,[])[0])
 def test_catalogue_material_and_duplicate_scope(self):
  c=[dict(label='亚克力徽章',rate=F('.065')),dict(label='徽章亚克力',rate=F('.18'))]
  self.assertIsNone(select_rate(self.v(O='亚克力'),[],c)[0])
 def test_paper_card_catalogue(self):
  self.assertEqual(select_rate(self.v(N='收藏卡片',O='纸'),[],[dict(label='卡片（纸）',rate=F(0))])[0],0)
 def test_tax_per_box_not_line(self):
  h=[dict(code='code',category='徽章',material='马口铁',rate=F('.08'))]
  r=calculate([dict(row=2,values=self.v())],h,[],F('.13'))[0]
  self.assertEqual(r['tax_per_box']*r['u'],r['tax_line'])
 def test_tail_bruteforce_priority_oracle(self):
  rng=random.Random(61)
  for _ in range(60):
   rows=[dict(row=i+2,q=rng.randrange(1,12),base=rng.randrange(2,100),single=bool(rng.randrange(2)))for i in range(7)]
   for r in rows:r['final']=r['base']
   delta=rng.randrange(-20,21);target=sum(r['q']*r['base']for r in rows)+delta
   combos=[]
   for mask in range(1<<len(rows)):
    selected=[r for i,r in enumerate(rows)if mask>>i&1]
    if sum(r['q']for r in selected)==abs(delta):
     score=(len(selected),sum(not r['single']for r in selected),sum((F(1,r['base'])for r in selected),F()),tuple(r['row']for r in selected))
     combos.append((score,[r['row']for r in selected]))
   out=exact_tail(rows,target)
   if combos:
    self.assertEqual(sorted(x['row']for x in out['adjustments']),min(combos)[1])
    self.assertEqual(sum(r['q']*r['final']for r in rows),target)
   else:self.assertEqual(out['status'],'no_exact_solution')

class ReferenceMappings(unittest.TestCase):
 def test_catalogue_explicit_synonyms(self):
  for cat,mat,label,rate in [('贴纸','纸、PP','装饰贴纸','0'),('塑料收藏卡片','PP、PET','塑料装饰卡片','.065'),('徽章','PU皮革','徽章PU','.18')]:
   self.assertEqual(select_rate({'C':'x','N':cat,'O':mat},[],[{'label':label,'rate':F(rate)}])[0],F(rate))
 def test_comparable_reference_difference(self):
  v=dict(C='x',N='立牌',O='亚克力',K='2',L='100',M='200',U='2',V='1',T='本体',G='单品',H='150')
  self.assertEqual(calculate([{'row':2,'values':v}],[],[],F('.13'))[0]['purchase_delta'],50)
 def test_cross_currency_not_subtracted(self):
  v=dict(C='x',N='立牌',O='亚克力',K='2',L='100',M='200',U='2',V='1',T='本体',G='单品',H='39元')
  self.assertIsNone(calculate([{'row':2,'values':v}],[],[],F('.13'))[0]['purchase_delta'])

class JobBinding(unittest.TestCase):
 def test_changed_frozen_configuration_rejected(self):
  from rebuild_mvp.historical_pair import verify_job
  from rebuild_mvp.service import code_version,MvpError
  from rebuild_mvp.storage import identity
  j=dict(mode='historical_pair',code=code_version(),config={'vat_rate':'.13'},upstream={'sha256':'bound'})
  j['task_id']=identity(j);verify_job(j)
  j['config']['vat_rate']='.18'
  with self.assertRaises(MvpError):verify_job(j)
