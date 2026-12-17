"""Exact purchase quote keys. No exchange rates or physical-unit conversion."""
from decimal import Decimal, InvalidOperation
import re
import unicodedata

ALIASES = {'RMB':'CNY','人民币':'CNY','元':'CNY','日元':'JPY','日币':'JPY','円':'JPY','美元':'USD'}
UNITS = {'个':'piece','件':'piece','枚':'piece','张':'piece','piece':'piece',
         '包':'pack','袋':'pack','pack':'pack','盒':'box','BOX':'box','box':'box',
         '套':'set','set':'set','运输箱':'carton','外箱':'carton','carton':'carton',
         '個':'piece','单个':'piece','単品':'piece','单包':'pack','整包':'pack','パック':'pack',
         '整盒':'box','盒装':'box','ボックス':'box','セット':'set','カートン':'carton'}


def currency(value):
    value = unicodedata.normalize('NFKC', str(value or '')).strip().upper()
    value = ALIASES.get(value, value)
    return value if re.fullmatch('[A-Z]{3}', value) else None


def unit(value):
    value = str(value or '').strip()
    return UNITS.get(value, value)


def numeric_text(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not n.is_finite() or n < 0:
        return None
    # format('f') is exact; Decimal.normalize() can round at the context precision.
    text = format(n, 'f')
    text = text.rstrip('0').rstrip('.') if '.' in text else text
    return '0' if n == 0 else text


def price_text(value, declared_currency):
    """Accept only numeric text or a matching explicit currency suffix."""
    text = unicodedata.normalize('NFKC', str(value)).strip()
    suffix = re.search(r'(人民币|日元|日币|美元|[A-Za-z]{3}|元|円)$', text)
    if suffix:
        if currency(suffix[1]) != currency(declared_currency):
            return None
        text = text[:suffix.start()].strip()
    return numeric_text(text)


def display_key(value, refs):
    """Compare candidate price fields without equating their channels."""
    currencies = {currency(r.get('currency')) for r in refs}
    units = {unit(r.get('unit')) for r in refs}
    packages = {str(r.get('packaging_unit') or '') for r in refs}
    if len(currencies) != 1 or None in currencies or len(units) != 1 or '' in units or len(packages) != 1:
        return ('untyped', str(value).strip())
    text = str(value).split(' / ', 1)[0].strip()
    text = re.sub(r'[（(](?:待选|采购候选|待确认)[）)]$', '', text).strip()
    c = next(iter(currencies)); n = price_text(text, c)
    return ('price', c, next(iter(units)), next(iter(packages)), n) if n is not None else ('untyped', str(value).strip())


def group_display(choices):
    groups = {}
    for value, evidence in choices:
        refs = evidence if isinstance(evidence, list) else [evidence]
        key = display_key(value, refs)
        if key not in groups:
            groups[key] = [str(value).strip(), []]
        groups[key][1].extend(refs)
    return [(value, refs) for value, refs in groups.values()]


def select_quotes(quotes):
    """Already verified facts only; missing scopes cannot become comparability."""
    if not quotes:
        return {'state':'pending','selected':None,'groups':[],'candidates':[],'reason':'PURCHASE_QUOTE_MISSING'}
    ranked = [(0 if q.get('confirmed') else 1 if q['role']=='business_summary' else 2,
               q.get('source_priority',100)) for q in quotes]
    best = min(ranked)
    pool = [q for q,r in zip(quotes,ranked) if r==best]
    if any(numeric_text(q.get('value')) is None for q in pool):
        return {'state':'pending','selected':None,'groups':[],'candidates':quotes,'reason':'PURCHASE_PRICE_INVALID'}
    groups = {}
    for q in pool:
        key = (q['currency'],q['unit'],q.get('identity_scope'),q.get('packaging_key'))
        if not key[2] or not key[3]:
            return {'state':'pending','selected':None,'groups':[], 'candidates':quotes,'reason':'QUOTE_SCOPE_MISSING'}
        groups.setdefault(key,{}).setdefault(numeric_text(q['value']),[]).append(q)
    if len(groups)!=1:
        return {'state':'conflict','selected':None,'groups':list(groups.values()),'candidates':quotes,'reason':'QUOTE_BASIS_CONFLICT'}
    prices = next(iter(groups.values()))
    c = pool[0]['currency']
    if len(prices)>1 and c!='CNY':
        return {'state':'conflict','selected':None,'groups':list(prices.values()),'candidates':quotes,'reason':'NON_CNY_PRICE_CONFLICT'}
    key = max(prices,key=Decimal) if c=='CNY' else next(iter(prices))
    selected = {**prices[key][0], 'value':key, 'equivalent_quotes':prices[key]}
    return {'state':'source_checked','selected':selected,'groups':list(prices.values()),'candidates':quotes,
            'rule':'highest-comparable-cny-cost/20261116' if c=='CNY' else 'equal-numeric-quotes/2'}
