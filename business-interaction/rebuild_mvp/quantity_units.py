"""Strict unit-bearing packaging text. No product, price or unit inference."""
import re
import unicodedata
from .quantity_math import UNITS, TOKENS, number

POLICY = 'actual-shipment-units/2'
TOKEN = '|'.join('(?:'+TOKENS[u]+')' for u in UNITS)


def unit(token):
    return next((u for u in UNITS if re.fullmatch(TOKENS[u], token, re.I)), None)


def parse_packaging(text):
    """Consume all clauses; partial parsing must never certify a V value."""
    value = unicodedata.normalize('NFKC', str(text)).strip()
    clauses = re.split(r'[、,，;；\n]+', value)
    relations = []
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            raise ValueError('包装关系含空白或未知分段')
        slash = re.fullmatch(rf'(\d+)\s*({TOKEN})\s*/\s*({TOKEN})', clause, re.I)
        prose = re.fullmatch(rf'(?:1|每)\s*({TOKEN})\s*(?:に|あたり|[:：=])?\s*(\d+)\s*({TOKEN})(?:入|入り)?', clause, re.I)
        whole = re.fullmatch(rf'整盒\s*(\d+)\s*({TOKEN})(?:入|入り)?', clause, re.I)
        if slash:
            count, inner_label, outer_label = slash.groups()
        elif prose:
            outer_label, count, inner_label = prose.groups()
        elif whole:
            count, inner_label = whole.groups(); outer_label = '盒'
        else:
            raise ValueError('须完整写明数量及内外单位，例如10包/盒、2张/包')
        outer, inner = unit(outer_label), unit(inner_label)
        if outer == inner or outer == 'piece' or int(count) <= 0:
            raise ValueError('包装关系方向或数量无效')
        relations.append(dict(outer=outer, inner=inner, count=str(int(count)),
                              outer_label=outer_label, inner_label=inner_label, original=clause))
    return relations


def check_packaging(text):
    from .quantity_math import calculate
    relations = parse_packaging(text)
    graph = calculate(None, {'relations': relations})
    if any(i['code'] == 'PACKAGING_CONFLICT' for i in graph['issues']):
        raise ValueError('包装层级冲突')
    return relations


def display(relations):
    order = {'carton': 0, 'box': 1, 'set': 2, 'pack': 3, 'piece': 4}
    unique = {}
    for r in relations:
        unique.setdefault((r['outer'], r['inner'], r['count']), r)
    return '、'.join(f"{r['count']}{r['inner_label']}/{r['outer_label']}"
                    for r in sorted(unique.values(), key=lambda r: (order[r['outer']], order[r['inner']], r['count'])))


def positive_integer(value):
    n = number(value)
    return n is not None and n > 0 and n.denominator == 1
