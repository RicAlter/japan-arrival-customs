"""Preserve source drawing/media bytes and explicitly remap main-sheet anchors."""
from copy import deepcopy
from pathlib import PurePosixPath
import posixpath,re,xml.etree.ElementTree as ET
Q='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
P='{http://schemas.openxmlformats.org/package/2006/relationships}'
X='{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}'

def part(base,target):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base),target)).lstrip('/')

def picture_rows(path,member):
    import zipfile
    with zipfile.ZipFile(path)as z:
        rel=posixpath.dirname(member)+'/_rels/'+posixpath.basename(member)+'.rels'
        if rel not in z.namelist():return set()
        rows=set()
        for r in ET.fromstring(z.read(rel)):
            if not r.get('Type','').endswith('/drawing'):continue
            for a in ET.fromstring(z.read(part(member,r.get('Target','')))):
                if a.find('.//'+X+'pic')is None:continue
                n=a.findtext(X+'from/'+X+'row')
                if n is not None:rows.add(int(n)+1)
        return rows

def preserve(parts,src,main,member,offset,colmap):
    relname=posixpath.dirname(member)+'/_rels/'+posixpath.basename(member)+'.rels'
    original=ET.fromstring(src.read(member));count=0;new_drawings=[]
    for tag in ('drawing','legacyDrawing','legacyDrawingHF','picture','hyperlinks'):
        for element in original.findall(Q+tag):
            clone=deepcopy(element)
            if tag=='hyperlinks':
                for h in clone:
                    def address(m):return colmap.get(m[1],m[1])+str(max(1,int(m[2])+offset))
                    h.set('ref',re.sub(r'([A-Z]+)([0-9]+)',address,h.get('ref','')))
            main.append(clone)
    if relname not in parts:return count,new_drawings
    rels=ET.fromstring(src.read(relname))
    for rel in rels:
        if not rel.get('Type','').endswith('/drawing'):continue
        original_part=part(member,rel.get('Target',''));drawing=ET.fromstring(src.read(original_part))
        for anchor in drawing:
            pos=anchor.find(X+'from')
            if pos is None:continue
            n=pos.find(X+'row');col=pos.find(X+'col')
            if n is None:continue
            delta=4-int(col.text)if col is not None and anchor.find('.//'+X+'pic')is not None else 0
            for tag in ('from','to'):
                point=anchor.find(X+tag)
                if point is None:continue
                rr=point.find(X+'row');cc=point.find(X+'col')
                if rr is not None:rr.text=str(max(0,int(rr.text)+offset))
                if cc is not None:cc.text=str(max(0,int(cc.text)+delta))
            count+=int(anchor.find('.//'+X+'pic')is not None)
        clone_part=posixpath.dirname(original_part)+'/name-main-'+posixpath.basename(original_part)
        if clone_part in parts:raise ValueError('TASK_CONFLICT: preserved drawing destination exists')
        parts[clone_part]=ET.tostring(drawing,encoding='utf-8',xml_declaration=True)
        oldrels=posixpath.dirname(original_part)+'/_rels/'+posixpath.basename(original_part)+'.rels'
        newrels=posixpath.dirname(clone_part)+'/_rels/'+posixpath.basename(clone_part)+'.rels'
        if oldrels in parts:parts[newrels]=parts[oldrels]
        rel.set('Target',posixpath.relpath(clone_part,posixpath.dirname(member)))
        new_drawings.append(clone_part)
    parts[relname]=ET.tostring(rels,encoding='utf-8',xml_declaration=True)
    return count,new_drawings
