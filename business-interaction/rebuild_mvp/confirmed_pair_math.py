"""Exact, bounded draft calculations for explicitly confirmed returns."""
from fractions import Fraction as F
import re
from .quantity_math import number,exact
from .quantity_units import parse_packaging
from .quantity_v2 import calculate

def integer(v):
    n=number(v)
    return int(n) if n is not None and n>0 and n.denominator==1 else None

def quantity(values,formulas=None):
    """A legacy numeric V alone never establishes a unit or packaging layer."""
    formulas=formulas or {};k=integer(values.get('K'));u=integer(values.get('U'));v=integer(values.get('V'))
    t=str(values.get('T','')).strip();proof=None;q=None;boxes=None;single=False
    if k and v==1 and t=='本体':
        q=k;proof='T_explicit_main_item_factor1';single=True
    elif u and v:
        # Only a single explicit box->contents relation. Multi-product reference
        # clauses are not disambiguated just because one count equals manual V.
        matches=re.findall(r'^[^0-9,，;；、/]*?(?:每盒|整盒|1盒)\s*(\d+)\s*(?:个|件|枚|张)\s*(?:入|装)?$',t)
        if len(matches)==1 and int(matches[0])==v:
            q=u*v;boxes=u;proof='confirmed_U_plus_explicit_T_box_contents_corrob_V'
        else:
            sets=re.findall(r'^[^0-9,，;；、/]*?(\d+)\s*(?:枚|张|件|个)\s*(?:一|1)?(?:套组|套装|组装)$',t)
            if k and len(sets)==1 and int(sets[0])==v and v>1:
                q=k*v;proof='T_explicit_purchase_set_contents_corrob_V'
            else:
                try:
                    relations=parse_packaging(t)
                    if relations and u:
                        facts={'qty_unit':{'unit':'box','evidence':[{'value':t}]},'relations':relations,'observations':{}}
                        candidate=calculate(u,facts)
                        n=candidate['customs_quantity']['value']
                        if n and n['denominator']=='1' and int(n['numerator'])//u==v and int(n['numerator'])%u==0:
                            q=int(n['numerator']);boxes=u;proof='T_complete_explicit_relations_corrob_V'
                except ValueError:pass
    manual=values.get('X','')
    if manual!='':
        existing=integer(manual)
        if not existing or 'X'in formulas or q is not None and q!=existing:
            return {'pieces':None,'boxes':boxes,'single':single,'basis':None,'issue':'CONFIRMED_X_CONFLICT_OR_UNUSABLE'}
        return {'pieces':existing,'boxes':boxes,'single':single,'basis':'confirmed_existing_X','issue':None}
    return {'pieces':q,'boxes':boxes,'single':single,'basis':proof,'issue':None if q is not None else'QUANTITY_UNIT_OR_SKU_PACKAGING_PENDING'}

def round0(n):
    n=F(n)
    return (1 if n>=0 else-1)*((2*abs(n.numerator)+n.denominator)//(2*n.denominator))

def reconcile_tail(rows,target,complete):
    """Exact 0/1 DP; min row count, converted rows, relative impact, then order."""
    initial=sum((r.get('amount')or 0 for r in rows))
    result={'target':exact(F(target)),'base_total':exact(F(initial)),'final_total':exact(F(initial)),
            'adjustments':[],'status':'pending_incomplete_coverage','remaining':exact(F(target-initial))}
    if not complete:
        result.update(final_total=None,remaining=None,base_total_scope='partial')
        return result
    if F(target).denominator!=1:
        result['status']='pending_noninteger_target';return result
    difference=int(target)-initial
    if not difference:result['status']='aligned';return result
    sign=1 if difference>0 else-1;goal=abs(difference)
    candidates=[]
    for i,r in enumerate(rows):
        q,p=r.get('pieces'),r.get('price')
        if q and p and p>0 and not r.get('locked')and p+sign>0 and q<=goal:
            candidates.append((i,q,p,0 if r.get('single')else 1,r['source_row']))
    import math,functools
    if not candidates or sum(x[1]for x in candidates)<goal or goal%functools.reduce(math.gcd,[x[1]for x in candidates]):
        result['status']='pending_no_exact_solution';return result
    # DP may be resource bounded; this is not a proof of no mathematical solution.
    if len(candidates)*goal>20_000_000:
        result['status']='pending_solver_resource_bound';return result
    dp={0:(0,0,F(0),(),())}
    for i,q,p,complexity,coord in candidates:
        for amount,best in list(dp.items()):
            total=amount+q
            if total>goal:continue
            option=(best[0]+1,best[1]+complexity,best[2]+F(1,p),best[3]+(coord,),best[4]+(i,))
            if total not in dp or option[:4]<dp[total][:4]:dp[total]=option
    if goal not in dp:result['status']='pending_no_exact_solution';return result
    for i in dp[goal][4]:
        r=rows[i];before=r['price'];r['price']+=sign;r['amount']=r['pieces']*r['price']
        result['adjustments'].append({'source_row':r['source_row'],'quantity':r['pieces'],'base_price':before,'final_price':r['price'],'delta_amount':sign*r['pieces']})
    final=sum(r['amount']for r in rows)
    assert F(final)==F(target)
    result.update(status='aligned',final_total=exact(F(final)),remaining=exact(F(0)))
    return result
