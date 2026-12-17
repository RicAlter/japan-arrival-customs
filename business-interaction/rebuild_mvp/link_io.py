"""Read static spreadsheet hyperlinks without loading image/render dependencies."""
from pathlib import PurePosixPath
import posixpath,re,zipfile
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
Q='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
def hyperlinks(path,member):
    rel=posixpath.dirname(member)+'/_rels/'+posixpath.basename(member)+'.rels'
    result={}
    with zipfile.ZipFile(path)as z:
        if rel not in z.namelist():return result
        targets={r.get('Id'):r.get('Target')for r in ET.fromstring(z.read(rel))}
        for h in ET.fromstring(z.read(member)).iter(Q+'hyperlink'):
            if h.get(R+'id')in targets:result[h.get('ref')]=targets[h.get(R+'id')]
    return result
def cell_url(row,col,links):
    value=links.get(col+str(row['row']),row['values'].get(col,''))
    if not str(value).startswith(('http://','https://')):
        formula=row.get('formulas',{}).get(col,'')
        m=re.fullmatch(r'\s*HYPERLINK\("([^"]+)"(?:,\s*"[^"]*")?\)\s*',formula,re.I)
        value=m[1]if m else ''
    return value
