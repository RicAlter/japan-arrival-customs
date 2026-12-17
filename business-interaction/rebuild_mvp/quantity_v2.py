"""R3-01 v2 facts and arithmetic; v1 consumers remain isolated."""
import copy
from fractions import Fraction
from .quantity_math import calculate as legacy_calculate, number, exact, UNITS
from .quantity_sources import Evidence as LegacyEvidence
from .quantity_units import POLICY, parse_packaging, check_packaging, display, positive_integer
from .service import MvpError


class Evidence(LegacyEvidence):
    layer_parser = staticmethod(parse_packaging)

    def __init__(self, path):
        super().__init__(path, schema='arrival-quantity-evidence/2')

    def facts(self, row):
        # Old U may be an equivalent box count. Its presence proves display,
        # not the actual-box semantics introduced by this policy.
        target = copy.deepcopy(row)
        target['inherited'].pop('U', None)
        result, issues, candidates = super().facts(target)
        records = [r for r in self.data.get('rows', []) if r.get('sheet') == row['sheet'] and r.get('row') == row['row']]
        record = records[0] if len(records) == 1 and not any(i['field'] == 'scope' for i in issues) else {}
        result['protected'] = copy.deepcopy(row['inherited'])
        # An explicit evidence-v2 box observation must declare physical meaning.
        box = record.get('observations', {}).get('box_count')
        if box and box.get('basis') != 'actual_physical_boxes':
            result.get('observations', {}).pop('box_count', None)
            issues.append({'code': 'ACTUAL_BOX_BASIS_MISSING', 'field': 'actual_boxes'})
        inherited_u = row['inherited'].get('U')
        if inherited_u and 'U' not in row['formulas']:
            latest = inherited_u['decisions'][-1:] or [{}]
            decision = latest[0]
            if (decision.get('evidence', {}).get('quantity_policy') == POLICY and
                    str(decision.get('value')) == str(inherited_u['value']) and positive_integer(inherited_u['value'])):
                observation = {'value': inherited_u['value'], 'evidence': [inherited_u['source']], 'kind': 'operator_actual_boxes'}
                old = result['observations'].get('box_count')
                if old:
                    result.setdefault('observation_candidates', []).append({'field': 'box_count', **old})
                result['observations']['box_count'] = observation
            elif not box:
                issues.append({'code': 'LEGACY_BOX_MEANING_UNCONFIRMED', 'field': 'actual_boxes'})
        inherited_v = row['inherited'].get('V')
        if inherited_v and 'V' not in row['formulas']:
            try:
                relations = check_packaging(inherited_v['value'])
                decisions = inherited_v['decisions'][-1:]
                if decisions and decisions[0]['evidence'].get('quantity_policy') == POLICY:
                    saved = decisions[0]['evidence'].get('packaging_relations')
                    if str(decisions[0]['value']) != str(inherited_v['value']) or saved != relations:
                        raise ValueError('R2结构化包装与保存值不一致')
                    relations = saved
                result['relations'] += [{**r, 'evidence': [inherited_v['source']], 'scope': row['scope']} for r in relations]
            except ValueError:
                # Legacy numeric V needs explicit v_unit and checked packaging.
                if not (positive_integer(inherited_v['value']) and result.get('v_unit')):
                    result['protected_v_unusable'] = True
                    issues.append({'code': 'V_UNIT_OR_TEXT_UNRESOLVED', 'field': 'packaging'})
        purchase = record.get('purchase_unit')
        if purchase:
            try:
                if purchase.get('unit') not in UNITS or not purchase.get('basis'):
                    raise MvpError('INPUT_INVALID', '采购计价单位须有独立依据')
                refs = self.refs(purchase['evidence'])
                # Merely pointing at the same numeric price does not prove unit.
                from .quantity_units import TOKEN, unit
                import re
                if not any(unit(t) == purchase['unit'] for ref in refs for t in re.findall(TOKEN, str(ref['value']), re.I)):
                    raise MvpError('INPUT_INVALID', '采购计价单位原文未明确该单位')
                result['purchase_unit'] = {**purchase, 'evidence': refs}
            except (ValueError, KeyError, TypeError) as exc:
                candidates.append(purchase)
                issues.append({'code': getattr(exc, 'code', 'INPUT_INVALID'), 'field': 'purchase_unit', 'message': str(exc)})
        return result, issues, candidates


def calculate(quantity, facts, existing=None):
    existing = existing or {}
    calculation_facts = copy.deepcopy(facts)
    # Numeric V is checked by the original engine only with an explicit unit.
    numeric_v = {'V': existing['V']} if facts.get('v_unit') and positive_integer(existing.get('V')) else {}
    protected = {**numeric_v, **({'X': existing['X']} if existing.get('X') not in ('', None) else {})}
    base = legacy_calculate(quantity, calculation_facts, protected)
    issues = [i for i in base['issues'] if i['code'] not in {'BOX_RULE_MISSING', 'V_UNIT_MISSING'}]
    raw_unit = (facts.get('qty_unit') or {}).get('unit')
    raw = number(quantity)
    # Inconsistent containment cannot invalidate an independently observed
    # count in that same unit. It only blocks conversions across those edges.
    direct = {}
    if raw_unit in UNITS and raw is not None and raw > 0 and (raw.denominator == 1 or facts.get('allow_split_quantity')):
        direct.setdefault(raw_unit, []).append(raw)
    total = facts.get('observations', {}).get('total_pieces')
    if total and positive_integer(total['value']):
        direct.setdefault('piece', []).append(number(total['value']))
    for candidate in facts.get('observation_candidates', []):
        if candidate['field'] == 'total_pieces' and positive_integer(candidate['value']):
            direct.setdefault('piece', []).append(number(candidate['value']))
    for u, counts in direct.items():
        if len(set(counts)) != 1 or (u == 'piece' and counts[0].denominator != 1):
            continue
        if u == 'piece' and existing.get('X') not in ('', None) and number(existing['X']) != counts[0]:
            continue
        base['results'][u] = exact(counts[0]); base['field_states'][u] = 'inherited'
    actual = None
    actual_state = 'pending'
    actual_evidence = []
    # Follow only containment from actual box/carton quantities. Never invert
    # pack/piece arithmetic to establish physical boxes.
    seeds = []
    if raw_unit in {'box', 'carton'} and raw is not None and raw > 0 and raw.denominator == 1:
        seeds.append((raw_unit, raw, facts['qty_unit'].get('evidence', [])))
    for name, obs in facts.get('observations', {}).items():
        if name == 'box_count' and positive_integer(obs['value']):
            seeds.append(('box', number(obs['value']), obs.get('evidence', [])))
    for obs in facts.get('observation_candidates', []):
        if obs['field'] == 'box_count' and positive_integer(obs['value']):
            seeds.append(('box', number(obs['value']), obs.get('evidence', [])))
    values = []
    for start, count, refs in seeds:
        if start == 'box':
            values.append(count); actual_evidence += refs
        elif start == 'carton' and base['field_states'].get('box') in {'inherited', 'derived'}:
            # Require a forward containment path; source roles alone are not it.
            queue = [('carton', count, set())]
            while queue:
                outer, n, visited = queue.pop(0)
                if outer in visited:
                    continue
                for r in base['relations']:
                    if r['outer'] == outer and r['adoption_state'] != 'conflict':
                        value = n * number(r['count'])
                        if r['inner'] == 'box':
                            values.append(value); actual_evidence += refs + r.get('evidence', [])
                        elif r['inner'] == 'set':
                            queue.append(('set', value, visited | {outer}))
    if values:
        if len(set(values)) != 1:
            actual_state = 'conflict'
        else:
            actual = values[0]; actual_state = 'inherited' if raw_unit == 'box' else 'derived'
    if actual is not None and existing.get('U') not in ('', None) and number(existing['U']) != actual:
        actual, actual_state = None, 'conflict'
        issues.append({'code': 'PROTECTED_VALUE_CONFLICT', 'field': 'actual_boxes', 'column': 'U'})
    if actual_state == 'conflict':
        issues.append({'code': 'ACTUAL_BOX_CONFLICT', 'field': 'actual_boxes'})

    # A protected but untyped/formula V cannot be bypassed by inferred layers.
    if facts.get('protected_v_unusable') or facts.get('protected', {}).get('V', {}).get('formula'):
        for u in list(base['results']):
            if base['field_states'][u] == 'derived':
                base['results'].pop(u); base['field_states'][u] = 'conflict'
        issues.append({'code': 'PROTECTED_PACKAGING_UNRESOLVED', 'field': 'packaging'})
    relations = base['relations']
    packaging_ok = (bool(relations) and all(r['adoption_state'] != 'conflict' for r in relations)
                    and not any(i['code'] in {'PROTECTED_PACKAGING_CONFLICT', 'PROTECTED_PACKAGING_UNRESOLVED'} for i in issues))
    def typed(n, unit, state, evidence):
        return {'value': exact(n) if n is not None else None, 'unit': unit, 'state': state,
                'evidence': copy.deepcopy(evidence)}
    def converted(u):
        value = base['results'].get(u)
        return Fraction(int(value['numerator']), int(value['denominator'])) if value else None
    evidence = (facts.get('qty_unit') or {}).get('evidence', []) + [ref for r in relations for ref in r.get('evidence', [])]
    piece = converted('piece')
    purchase_unit = facts.get('purchase_unit')
    purchase_count = (actual if purchase_unit['unit'] == 'box' else converted(purchase_unit['unit'])) if purchase_unit else None
    if purchase_unit is None:
        issues.append({'code': 'PURCHASE_UNIT_MISSING', 'field': 'purchase_quantity'})
    elif purchase_count is None:
        issues.append({'code': 'PURCHASE_QUANTITY_UNAVAILABLE', 'field': 'purchase_quantity'})
    # Do not publish equivalent boxes in the actual-box result namespace.
    original_box_result = base['results'].pop('box', None)
    base['field_states']['box'] = actual_state
    if actual is not None:
        base['results']['box'] = exact(actual)
    shipment_state = 'inherited' if raw_unit and raw is not None and raw > 0 and (raw.denominator == 1 or facts.get('allow_split_quantity')) else 'pending'
    return {'schema': 'arrival-quantity-row/2', 'raw_quantity': quantity, 'raw_unit': facts.get('qty_unit'),
            'shipment_quantity': typed(raw if shipment_state == 'inherited' else None, raw_unit, shipment_state, (facts.get('qty_unit') or {}).get('evidence', [])),
            'actual_boxes': typed(actual, 'box', actual_state, actual_evidence),
            'customs_quantity': typed(piece, 'piece', base['field_states']['piece'], evidence + facts.get('observations', {}).get('total_pieces', {}).get('evidence', [])),
            'purchase_quantity': typed(purchase_count, purchase_unit['unit'] if purchase_unit else None,
                                       (actual_state if purchase_unit['unit'] == 'box' else base['field_states'].get(purchase_unit['unit'], 'pending')) if purchase_unit else 'pending',
                                       purchase_unit.get('evidence', []) + evidence if purchase_unit else []),
            'conversion_factor': exact(piece / raw) if piece is not None and raw and shipment_state == 'inherited' else None,
            'packaging': {'relations': relations, 'display': display(relations) if packaging_ok else None,
                          'state': 'source_checked' if packaging_ok else ('conflict' if relations else 'pending')},
            'observations': facts.get('observations', {}), 'relations': relations,
            'results': base['results'], 'field_states': base['field_states'],
            'blind': facts.get('blind'), 'issues': issues,
            'rejected_candidates': base['rejected_candidates'], 'status': 'partial' if issues else 'completed',
            'equivalent_boxes_reference_only': original_box_result}


def usable_quantity_v2(row, role):
    if role not in {'shipment_quantity', 'actual_boxes', 'purchase_quantity', 'customs_quantity'}:
        raise MvpError('INPUT_INVALID', '必须明确数量角色')
    q = row['quantity']
    if q.get('schema') != 'arrival-quantity-row/2':
        raise MvpError('INPUT_INVALID', '数量行版本不符')
    value = q[role]
    return copy.deepcopy(value) if value['state'] in {'inherited', 'derived'} and value['value'] is not None else None


def edits(rows):
    result = {}
    for row in rows:
        q = row['quantity']
        values = {}
        for column, key in [('U', 'actual_boxes'), ('X', 'customs_quantity')]:
            v = q[key]
            if v['state'] in {'inherited', 'derived'} and v['value'] and v['value']['denominator'] == '1':
                values[column] = v['value']['numerator']
        if q['packaging']['state'] == 'source_checked':
            values['V'] = q['packaging']['display']
        if q['blind']:
            values['W'] = '是' if q['blind']['value'] else '否'
        for column, value in values.items():
            if row['existing'].get(column, '') == '' and column not in row['formulas']:
                result[column + str(row['row'])] = value
    return result
