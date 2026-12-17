"""Fill a reviewable IP column before the operator confirms the workbook."""
import re
from copy import deepcopy
from xml.etree import ElementTree as ET

IP_COLUMN = 'AA'
IP_HEADER = 'IP'
NON_IP = {'无', '无ip', '未知', '未提供', '待核', '待确认', '-', '—', 'n/a',
          'bushiroad', 'bushiroad creative', '武士道', 'palverse'}

# Match explicit work names in the approved product descriptions independently
# of the producer and merchandise line.
SERIES = (
    (re.compile(r'刀[剑剣劍]乱舞'), '刀剑乱舞'),
    (re.compile(r'進撃の巨人|进击的巨人'), '进击的巨人'),
    (re.compile(r'(?:ペルソナ|女神异闻录)\s*[3３](?!\d)'), '女神异闻录3'),
    (re.compile(r'Fate\s*[/／]\s*strange\s+Fake', re.I), 'Fate/strange Fake'),
    (re.compile(r'\bBanG\s+Dream\b', re.I), 'BanG Dream'),
)


def valid_ip(value):
    return (isinstance(value, str) and 0 < len(value.strip()) <= 100
            and value.strip().casefold() not in NON_IP
            and not any(ord(char) < 32 for char in value.strip()))


def explicit_ip(title, japanese):
    names = [name for pattern, name in SERIES if pattern.search(japanese or '') or pattern.search(title or '')]
    return names[0] if len(names) == 1 else '' if names else None


def propose_ip(title, japanese, channel, category=''):
    explicit = explicit_ip(title, japanese)
    if explicit is not None:
        return explicit
    title = re.sub(r'^[【\[][^】\]]+[】\]]\s*', '', ' '.join((title or '').split()))
    channel = (channel or '').strip()
    brand = re.search(re.escape(channel), title, re.I) if channel else None
    if brand and brand.start() > 0:
        prefix = title[:brand.start()].strip(' -_【】')
    elif brand:
        prefix = next((part for part in title[brand.end():].split()
                       if re.fullmatch(r'[\u3400-\u9fff][\u3400-\u9fff0-9·]{1,23}', part)), '')
    else:
        parts = title.split()
        count = 2 if len(parts) > 1 and all(part.isascii() for part in parts[:2]) else 1
        prefix = ' '.join(parts[:count]) if len(parts) > 1 else ''
    # A producer, production line or generic item word is not an IP.
    if (not valid_ip(prefix) or prefix.casefold() in {
            channel.casefold(),
            '周边', '手办', '盒蛋', '套装', '全套', '特典', (category or '').casefold()}):
        return ''
    return prefix


def row_ip(values, japanese, issues):
    if any(issue.get('field') == 'ip' and 'CONFLICT' in issue.get('code', '') for issue in issues):
        return ''
    if 'ip' in values:
        return values['ip']
    return propose_ip(values.get('name'), japanese, values.get('channel'), values.get('category'))


def draft_changes(rows, existing_changes, matches):
    """Include new basic-field fills when proposing IP, and preserve existing AA."""
    header = rows[0]['values'].get(IP_COLUMN)
    if header not in (None, '', IP_HEADER):
        raise ValueError('AA列已有其他表头，不能覆盖为IP')
    result = {} if header == IP_HEADER else {'AA1': IP_HEADER}
    for row in rows[1:]:
        n = row['row']
        values = row['values']
        if not values.get('J') or not values.get('K') or values.get(IP_COLUMN) or IP_COLUMN in row['formulas']:
            continue
        matched = matches.get(n, {})
        fields = {**matched.get('values', {}), **{
            field: existing_changes.get(column+str(n), values.get(column, ''))
            for column, field in {'F': 'name', 'P': 'channel', 'N': 'category'}.items()}}
        candidate = row_ip(fields, values['J'], matched.get('issues', ()))
        if candidate:
            result[IP_COLUMN+str(n)] = candidate
    return result


def extend_layout(tree, namespace, last):
    dimension = tree.find(namespace+'dimension')
    if dimension is not None:
        end = dimension.get('ref', '').rsplit(':', 1)[-1]
        col = end.rstrip('0123456789')
        if len(col) == 1 or not col:
            dimension.set('ref', f'A1:AA{last}')
    cols = tree.find(namespace+'cols')
    if cols is None:
        cols = ET.Element(namespace+'cols')
        tree.insert(list(tree).index(tree.find(namespace+'sheetData')), cols)
    entry = ET.Element(namespace+'col', {'min': '27', 'max': '27', 'width': '22', 'customWidth': '1'})
    for i, col in enumerate(cols):
        lo, hi = int(col.get('min')), int(col.get('max'))
        if lo <= 27 <= hi:
            before, after = deepcopy(col), deepcopy(col)
            before.set('max', '26')
            after.set('min', '28')
            cols[i:i+1] = ([before] if lo < 27 else []) + [entry] + ([after] if hi > 27 else [])
            break
        if lo > 27:
            cols.insert(i, entry)
            break
    else:
        cols.append(entry)
    filters = tree.find(namespace+'autoFilter')
    if filters is not None:
        filters.set('ref', re.sub(r':X(\d+)$', r':AA\1', filters.get('ref', '')))
