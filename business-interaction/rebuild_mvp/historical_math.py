"""Confirmed historical-layout MVP arithmetic; reference tax sources are user designated."""
from fractions import Fraction as F
from collections import defaultdict
import re,unicodedata
from .quantity_math import number,exact
from .confirmed_pair_math import integer,round0
def norm(x):return re.sub(r'[\s（）():：]','',unicodedata.normalize('NFKC',str(x or'')))
def select_rate(v,historical,catalogue):
 code=str(v.get('C',''));cat=norm(v.get('N'));mat=norm(v.get('O'))
 exacts=[x for x in historical if x['code']==code and norm(x['category'])==cat and norm(x['material'])==mat]
 if exacts:
  values={x['rate']for x in exacts}
  return (next(iter(values)),exacts,'historical_code')if len(values)==1 else(None,exacts,'historical_code_conflict')
 groups=[x for x in historical if norm(x['category'])==cat and norm(x['material'])==mat]
 if groups and len({x['rate']for x in groups})==1:return groups[0]['rate'],groups,'historical_category_material'
 keys={cat,norm(v.get('N','')+'（'+v.get('O','')),mat+cat}
 if mat and mat in cat:keys.update({cat.replace(mat,'')+mat,mat+cat.replace(mat,'')})
 if cat=='收藏卡片'and mat=='纸':keys.add(norm('卡片（纸）'))
 aliases={'贴纸':'装饰贴纸','塑料收藏卡片':'塑料装饰卡片'}
 if cat in aliases:keys.add(norm(aliases[cat]))
 if cat=='徽章'and mat=='PU皮革':keys.add(norm('徽章PU'))
 if cat=='徽章'and mat in {'马口铁','铁','铝','锌合金','金属'}:keys.add(norm('徽章（金属'))
 candidates=[x for x in catalogue if norm(x['label'])in keys]
 if len({x['rate']for x in candidates})==1:return candidates[0]['rate'],candidates,'designated_catalogue'
 return None,candidates or groups,'reference_rate_missing_or_conflicting'
def exact_tail(rows,target):
 base=sum(x['q']*x['base']for x in rows);d=target-base
 out={'base_total':base,'target':target,'difference':d,'adjustments':[],'status':'aligned'if not d else'pending'}
 if not d:return out
 sign=1 if d>0 else-1;goal=abs(d)
 eligible=[(i,x['q'],x['base'],not x['single'],x['row'])for i,x in enumerate(rows)if x['base']>0 and x['base']+sign>0 and 0<x['q']<=goal]
 mask=(1<<(goal+1))-1;reachable=1
 for _,q,*_ in eligible:reachable|=reachable<<q&mask
 if not(reachable>>goal)&1:out['status']='no_exact_solution';return out
 reach=[1]+[0]*40
 for _,q,*_ in eligible:
  for k in range(40,0,-1):reach[k]|=reach[k-1]<<q&mask
 ks=[k for k in range(1,41)if(reach[k]>>goal)&1]
 if not ks:out['status']='solver_cardinality_bound_not_no_solution';return out
 limit=min(ks);group=defaultdict(list)
 for c in eligible:group[c[1]].append(c)
 candidates=[]
 for g in group.values():candidates.extend(sorted(g,key=lambda x:(x[3],F(1,x[2]),x[4]))[:limit])
 candidates.sort(key=lambda x:(-x[1],x[3],F(1,x[2]),x[4]))
 dp={0:(0,0,F(0),(),())}
 for i,q,p,complexity,coord in candidates:
  for value,best in list(dp.items()):
   total=value+q;count=best[0]+1;comp=best[1]+complexity
   if total>goal or count>limit:continue
   previous=dp.get(total)
   if previous and(count,comp)>previous[:2]:continue
   score=(count,comp,best[2]+F(1,p),tuple(sorted(best[3]+(coord,))),best[4]+(i,))
   if previous is None or score[:4]<previous[:4]:dp[total]=score
 if goal not in dp:raise ValueError('Exact solver invariant violated')
 for i in dp[goal][4]:
  x=rows[i];x['final']=x['base']+sign
  out['adjustments'].append({'row':x['row'],'q':x['q'],'base':x['base'],'final':x['final'],'change':sign*x['q']})
 assert sum(x['q']*x['final']for x in rows)==target
 out.update(status='aligned',final_total=target,remaining=0,minimum_adjusted_rows=limit)
 return out
def calculate(items,historical,catalogue,vat):
 result=[]
 for r in items:
  v=r['values'];u=integer(v.get('U'));per=integer(v.get('V'));k=number(v.get('K'));l=number(v.get('L'));m=number(v.get('M'))
  if not u or not per or not k or k<=0 or l is None or m!=k*l:raise ValueError('Confirmed row invalid '+str(r['row']))
  q=u*per
  if v.get('X','')!=''and number(v['X'])!=q:raise ValueError('Existing confirmed X conflicts '+str(r['row']))
  price=m/q;rate,refs,basis=select_rate(v,historical,catalogue);p=round0(price)
  duty=l*rate if rate is not None else None;tax=l*(1+rate)*vat if rate is not None else None
  purchase=number(v.get('H'));delta=None;delta_factor=None
  if purchase is not None:
   if per==1 and str(v.get('T','')).strip()=='本体'and k==u:delta_factor=F(1)
   elif re.search(r'整盒|\bBOX\b',str(v.get('G','')),re.I):delta_factor=k/u
   if delta_factor is not None:delta=purchase-l*delta_factor
  result.append({'row':r['row'],'u':u,'per':per,'q':q,'original_qty':k,'discount':l,'original_amount':m,
    'factor':F(q)/k,'per_box_original_units':k/u,'piece_price':price,'base':p,'final':p,'single':per==1,
    'rate':rate,'vat':vat,'tax_basis':basis,'tax_refs':refs,'duty_per_original_unit':duty,'vat_per_original_unit':tax,
    'tax_per_box':(duty+tax)*k/u if rate is not None else None,'tax_line':(duty+tax)*k if rate is not None else None,'purchase_delta':delta,'purchase_delta_factor':delta_factor})
 return result
