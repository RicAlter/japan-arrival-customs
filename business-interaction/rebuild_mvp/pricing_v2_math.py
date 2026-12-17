"""Purchase cost uses its original unit. Discount/customs prices remain unbound."""
import copy
from fractions import Fraction
from .quantity_v2 import usable_quantity_v2
from .quantity_math import number, exact
from .pricing_math import round0, fraction
from .quote_values import select_quotes, price_text

POLICY='purchase-cost-and-explicit-wholesale/2'


def calculate(original,quantity_row,facts,existing=None):
    existing=existing or {}
    quotes=copy.deepcopy(facts.get('purchase_quotes',[]))
    selection=select_quotes(quotes)
    selected=selection.get('selected')
    rank=(0 if selected.get('confirmed') else 1 if selected['role']=='business_summary' else 2,selected.get('source_priority',100)) if selected else (3,100)
    if any((1,p['source_priority'])<=rank for p in facts.get('primary_pending',[])):
        selection={**selection,'state':'pending','selected':None,'reason':'PRIMARY_QUOTE_BASIS_PENDING'}
    policy_selection=copy.deepcopy(selection)
    issues=[];results={};states={};formulas={}
    if existing.get('H') not in ('',None):
        matches=[q for q in quotes if price_text(existing['H'],q['currency'])==q['value']]
        if matches:
            selection=select_quotes([{**q,'confirmed':True} for q in matches])
            if policy_selection.get('selected') and policy_selection['selected']['value']!=(selection.get('selected') or {}).get('value'):
                issues.append({'code':'PROTECTED_H_CANDIDATES_DIFFER','field':'purchase_unit_price'})
        else:
            selection={**selection,'state':'conflict','selected':None,'reason':'PROTECTED_H_BASIS_CONFLICT'}
        selection['protected_display']=str(existing['H'])
    selected=selection.get('selected')
    def problem(code,field,state='pending'):
        issues.append({'code':code,'field':field});states[field]=state
    def put(field,value,currency=None,unit='line',state='derived',evidence=None,formula=None):
        results[field]={'value':exact(value),'currency':currency,'per_unit':unit,'evidence':copy.deepcopy(evidence or [])}
        states[field]=state
        if formula:formulas[field]=formula
    purchase=usable_quantity_v2(quantity_row,'purchase_quantity')
    if selected:
        p=number(selected['value']);c=selected['currency'];u=selected['unit']
        refs=[r for q in selected['equivalent_quotes'] for r in q['evidence']]
        put('purchase_unit_price',p,c,u,'source_checked',refs)
        if purchase and purchase['unit']==u:
            count=fraction(purchase['value'])
            put('purchase_amount',p*count,c,evidence=refs+purchase['evidence'],formula='purchase_unit_price * purchase_quantity')
        else:problem('PURCHASE_QUANTITY_UNIT_UNAVAILABLE','purchase_amount')
        wholesale=facts.get('wholesale_reference')
        if not wholesale:problem('WHOLESALE_REFERENCE_MISSING','purchase_ratio')
        elif wholesale['currency']!=c or wholesale['unit']!=u or wholesale['packaging_key']!=selected['packaging_key']:
            problem('WHOLESALE_BASIS_NOT_COMPARABLE','purchase_ratio')
        elif number(wholesale['value']) is None or number(wholesale['value'])<=0:
            problem('WHOLESALE_DENOMINATOR_INVALID','purchase_ratio')
        else:
            ratio=p/number(wholesale['value']);ratio_refs=refs+wholesale['evidence']
            put('purchase_ratio',ratio,unit='ratio',evidence=ratio_refs,formula='purchase_unit_price / explicit_wholesale_reference')
            put('purchase_ratio_round0',Fraction(round0(ratio)),unit='ratio',evidence=ratio_refs,formula='ROUND_HALF_AWAY_FROM_ZERO(purchase_ratio, 0)')
            if existing.get('I') not in ('',None) and number(existing['I'])!=round0(ratio):
                problem('EXISTING_RATIO_DIFFERS','purchase_ratio_round0','conflict')
    else:
        problem(selection.get('reason','PURCHASE_QUOTE_UNRESOLVED'),'purchase_unit_price',selection['state'])
        states['purchase_amount']='pending';states['purchase_ratio']='pending'
    # This round never promotes preserved L/UnitPrice to a discounted-price fact.
    for field in ['actual_discount_price','customs_unit_price','customs_amount','reference_tax']:
        states[field]='pending'
    return {'schema':'arrival-pricing-row/2','original':copy.deepcopy(original),
            'quantity_roles':{k:copy.deepcopy(quantity_row['quantity'][k]) for k in ['shipment_quantity','actual_boxes','purchase_quantity','customs_quantity']},
            'selection':selection,'policy_selection':policy_selection,'input_facts':copy.deepcopy(facts),
            'results':results,'field_states':states,'formulas':formulas,'issues':issues,
            'deferred_reason':'ACTUAL_DISCOUNT_PRICE_NOT_BOUND_IN_TASK02','status':'partial' if issues else 'completed',
            'professional_approved':False,'actual_discount_price_bound':False}


def summarize(rows):
    currencies=sorted({r['pricing']['selection']['selected']['currency'] for r in rows if r['pricing']['selection'].get('selected')})
    output={}
    for c in currencies:
        scope=[r for r in rows if (r['pricing']['selection'].get('selected') or {}).get('currency')==c]
        included=[r['pricing']['results']['purchase_amount'] for r in scope if r['pricing']['field_states'].get('purchase_amount')=='derived']
        output[c]={'value':exact(sum((fraction(x['value']) for x in included),Fraction(0))) if included else None,
                   'currency':c,'covered_rows':len(included),'currency_rows':len(scope),'total_rows':len(rows),
                   'scope_complete':len(included)==len(scope),'batch_coverage_complete':sum('purchase_amount' in r['pricing']['results'] for r in rows)==len(rows)}
    return {'purchase_amount_by_currency':output,'total_rows':len(rows),
            'unresolved_price_rows':sum(not r['pricing']['selection'].get('selected') for r in rows)}
