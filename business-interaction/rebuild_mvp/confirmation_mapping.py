"""Historical calculation views -> business confirmation views, with field provenance."""
from fractions import Fraction as F
import re
from collections import defaultdict
from .quantity_math import number, exact
from .confirmed_return_pair import weights
from .logistics_math import expand

POLICY='historical-confirmation-map/1'

def private_identity_tokens(items):
    # Match the established privacy policy: generic short product words are not
    # private identities; full internal names and every YD stay prohibited.
    return sorted({str(r['values'][c])for r in items for c in ['F','Q']
                   if r['values'].get(c)and not(c=='Q'and str(r['values'][c]).strip()=='特典')
                   and(c=='Q'or len(str(r['values'][c]))>=4)},key=lambda x:-len(x))

def packaging(v):
    """Extract a unit relationship, never publish a procurement option/name."""
    count=number(v.get('V'))
    if count is None or count<=0 or count.denominator!=1:return None
    ja=str(v.get('J','')); spec=str(v.get('G','')); note=str(v.get('T',''))
    if re.search(r'単位\s*[/／]\s*BOX|\bBOX\b|整盒',ja+' '+spec,re.I):unit='盒'
    elif re.search(r'セット|套组|套裝',ja+' '+spec):unit='套'
    elif re.search(r'単位\s*[/／]\s*(?:PACK|袋)|每包|/包|／包',ja+' '+note,re.I):unit='包'
    elif count==1:return '单件'
    else:return f'{int(count)}件/确认到货单位'
    return f'{int(count)}件/{unit}'

def product_dimensions(ja):
    # Only explicit product-size clauses. Never take carton size or a version number.
    found=re.findall(r'(?:サイズ|尺寸)\s*[:：]\s*([^\n;；]{1,70}?(?:mm|cm|ｍｍ|ｃｍ))',str(ja),re.I)
    found=[x.strip()for x in found if re.search(r'\d',x)]
    return found[0]if len(set(found))==1 else None

def carton_dimensions(book,items):
    headers=book['sheets'][1]['rows'][0]['values']
    if not all('CM'in str(headers.get(c,'')).upper()for c in 'EFG'):
        raise ValueError('Carton dimension unit is not explicitly CM')
    catalog={}
    for r in book['sheets'][1]['rows'][1:]:
        v=r['values']
        if not v.get('A'):continue
        ids=expand(v['A']);dims=tuple(number(v.get(c))for c in 'EFG')
        if any(x is None or x<=0 for x in dims):raise ValueError('Carton dimensions missing')
        if number(v.get('C'))!=len(ids):raise ValueError('Dimension carton scope conflict')
        for box in ids:
            if box in catalog:raise ValueError('Repeated carton dimension source')
            catalog[box]=dims
    seen=set();out={}
    for r in items:
        ids=expand(r['values'].get('A',''));fresh=[x for x in ids if x not in seen];seen.update(ids)
        if not fresh:out[r['row']]={};continue
        groups=defaultdict(int)
        for box in fresh:groups[catalog[box]]+=1
        text=[];volume=F(0)
        for dims,count in groups.items():
            triple=' / '.join(format(float(x/100),'.12g')for x in dims)
            text.append(triple+(f'（{count}箱）'if len(groups)>1 else''))
            volume+=dims[0]*dims[1]*dims[2]*count/1000000
        out[r['row']]={'T':'；'.join(text),'Z':volume}
    if seen!=set(catalog):raise ValueError('Carton dimension coverage conflict')
    return out

def map_rows(original,air,box):
    items=original['sheets'][0]['rows'][1:-1]
    ar=air['sheets'][0]['rows'][1:-1];br=box['sheets'][0]['rows'][1:-1]
    if not items or len(items)!=len(ar)or len(items)!=len(br):raise ValueError('Row coverage conflict')
    weight,audit=weights(original,items);dims=carton_dimensions(original,items)
    if any(audit[k]for k in ['unmatched_cartons','unused_source_cartons','conflicting_cartons','source_issues']):raise ValueError('Carton weight conflict')
    rows=[];trace=[];issues=[]
    for s,a,b in zip(items,ar,br):
        v,av,bv=s['values'],a['values'],b['values'];n=s['row']
        if n!=a['row']or n!=b['row']or v.get('C')!=av.get('C')or v.get('C')!=bv.get('C'):raise ValueError('Stable shipment identity conflict')
        q=number(av.get('L'));price=number(av.get('V'))
        if q is None or price is None or q<=0 or q.denominator!=1 or price.denominator!=1:raise ValueError('Quantity or integer price invalid')
        if q!=number(v.get('U'))*number(v.get('V')):raise ValueError('Confirmed quantity drift')
        for ac,bc,sc in [('M','I','K'),('N','J','L'),('O','K','M')]:
            if number(av[ac])!=number(bv[bc])or number(av[ac])!=number(v[sc]):raise ValueError('Original invoice role drift')
        values={'A':av.get('A',''),'B':av['C'],'D':av.get('B',''),'F':int(q),'G':int(price),'P':int(q*price)}
        states={};fields={}
        def put(col,value,basis):
            if value not in ('',None):values[col]=value;fields[col]=basis
        # Historical tested mapping: supplier description is C; reviewed category is generic I/J.
        put('C',av.get('I'),'air:I supplier original description')
        put('I',bv.get('L'),'box:L reviewed category as generic product name')
        put('J',bv.get('L'),'box:L reviewed category')
        put('M',bv.get('M'),'box:M reviewed material')
        put('K',v.get('W'),'saved R2:W reviewed blind flag')
        pack=packaging(v);put('O',pack,'saved R2:J/G/T explicit container kind plus confirmed V count')
        put('N',product_dimensions(av.get('I')),'air:I explicit product-size clause')
        if 'N'not in values:
            thickness=[]
            for col in ['R','S']:
                for value in re.findall(r'(\d+(?:\.\d+)?\s*(?:mm|cm))\s*厚',str(v.get(col,'')),re.I):thickness.append(value)
            if len(set(thickness))==1:
                put('N','厚'+thickness[0]+'（仅厚度参考）','saved R2:R/S material reference; partial thickness only')
                states['N']={'state':'reference'}
                issues.append({'row':n,'column':'N','kind':'source_evidence_missing','reason':'已有厚度参考，缺完整商品尺寸；未将材质参考升级为确认尺寸'})
        if pack and(pack.endswith('/盒')):values['E']=int(number(v['U']));fields['E']='saved R2:U with explicit box scope'
        for col,value in weight.get(n,{}).items():
            if col=='error':raise ValueError('Weight mapping conflict')
            values[col]=float(value)if isinstance(value,F)and value.denominator!=1 else int(value);fields[col]='original weight page, unique first carton ownership'
        for col,value in dims[n].items():
            values[col]=float(value)if isinstance(value,F)else value;fields[col]='original E:G centimetres, converted to metres; volume m3, first ownership'
        reasons={'H':'来源未提供独立申报品牌；采购渠道不是品牌','L':'来源未提供是否需要打标签的依据','N':'来源未提供明确商品尺寸；外箱尺寸不能替代','O':'已有数量，但缺少明确包装单位或可采用的对外规格'}
        for col in ['C','H','I','J','K','L','M','N','O']:
            if not values.get(col):
                states[col]={'state':'pending'};issues.append({'row':n,'column':col,'kind':'source_evidence_missing','reason':reasons.get(col,'本行来源字段为空')})
        # Y has no verified definition. It is intentionally unused, not operator work.
        states['G']=states['P']={'state':'reference'}
        rows.append({'source_row':n,'output_row':n,'values':values,'cells':states,'formula':f'IF(AND(ISNUMBER(G{n}),ISNUMBER(F{n})),G{n}*F{n},"")'})
        trace.append({'row':n,'code':v['C'],'fields':fields,'carton_dimensions':{k:str(x)for k,x in dims[n].items()}})
    return rows,trace,issues,audit

def cost_columns(box,vat):
    """Original invoice JPY + historical reference taxes, not procurement-H/FX."""
    out={};missing=[]
    for row in box['sheets'][0]['rows'][1:-1]:
        v=row['values'];n=row['row'];j,i,h,k=[number(v.get(c))for c in 'JIHK'];rate=number(v.get('O'))
        if None in (j,i,h,k)or min(i,h)<=0 or k!=i*j:raise ValueError('Internal cost source role conflict')
        if rate is None:missing.append(n);continue
        if not 0<=rate<=1:raise ValueError('Tax rate invalid')
        duty=j*rate;tax=j*(1+rate)*vat
        if any(number(v.get(c))is None or abs(float(number(v[c])-x))>max(1e-8,abs(float(x))*1e-12)for c,x in [('P',tax),('Q',duty),('R',(tax+duty)*i/h)]):raise ValueError('Reference tax source/cache conflict')
        out[n]={'U':(tax+duty)*i,'V':j+tax+duty,'W':(j+tax+duty)*i/h,'X':k+(tax+duty)*i}
    return out,missing
