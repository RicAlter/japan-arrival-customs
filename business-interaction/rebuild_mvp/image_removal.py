"""Remove embedded picture objects only in explicitly authorized new copies."""
from pathlib import Path
import zipfile,posixpath,xml.etree.ElementTree as ET
from .service import MvpError,digest
from .xlsxio import Q,R,read_book
PKG='{http://schemas.openxmlformats.org/package/2006/relationships}'
X='{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}'
def serialize(root):
    namespace=root.tag.split('}')[0][1:]
    try:
        ET.register_namespace('',namespace)
        return ET.tostring(root,encoding='utf-8',xml_declaration=True)
    finally:ET.register_namespace('',Q[1:-1])
def rel_owner(name):
    return posixpath.join(posixpath.dirname(posixpath.dirname(name)),posixpath.basename(name)[:-5])
def target(owner,value):
    return value.lstrip('/')if value.startswith('/')else posixpath.normpath(posixpath.join(posixpath.dirname(owner),value))
def without_images(source,destination):
    source=Path(source);destination=Path(destination)
    if source.resolve()==destination.resolve():raise MvpError('CONFIG_INVALID','Image removal requires a new copy')
    removed=set();modified={};removed_ids={};count=0
    with zipfile.ZipFile(source)as z:
        names=set(z.namelist())
        removed.update(n for n in names if n.startswith('xl/media/'))
        for n in sorted(names):
            if n.startswith('xl/drawings/')and n.endswith('.xml')and '/_rels/'not in n:
                root=ET.fromstring(z.read(n));changed=False
                for anchor in list(root):
                    pics=list(anchor.iter(X+'pic'))
                    if not pics:continue
                    if any(list(anchor.iter(X+tag))for tag in ['graphicFrame','sp','grpSp']):
                        raise MvpError('INPUT_INVALID','Mixed picture/non-picture anchor needs scoped removal')
                    root.remove(anchor);changed=True;count+=len(pics)
                if changed:
                    if len(root)==0:
                        removed.add(n);removed.add(posixpath.dirname(n)+'/_rels/'+posixpath.basename(n)+'.rels')
                    else:modified[n]=serialize(root)
        for n in sorted(names):
            if not n.endswith('.rels')or n in removed:continue
            root=ET.fromstring(z.read(n));owner=rel_owner(n);ids=set()
            for rel in list(root):
                if rel.get('Type','').endswith('/image')or target(owner,rel.get('Target',''))in removed:
                    ids.add(rel.get('Id'));root.remove(rel)
            if ids:
                removed_ids[owner]=ids
                modified[n]=serialize(root)
        for owner,ids in removed_ids.items():
            if owner not in names or not owner.startswith('xl/worksheets/'):continue
            root=ET.fromstring(z.read(owner));changed=False
            for parent in root.iter():
                for child in list(parent):
                    if child.tag in {Q+'drawing',Q+'picture'}and child.get(R+'id')in ids:
                        parent.remove(child);changed=True
            if changed:modified[owner]=serialize(root)
        ct='[Content_Types].xml';root=ET.fromstring(z.read(ct))
        for child in list(root):
            if child.get('PartName','').lstrip('/')in removed or child.get('ContentType','').startswith('image/'):root.remove(child)
        modified[ct]=serialize(root)
        expected={n:modified.get(n,z.read(n))for n in z.namelist()if n not in removed}
        if destination.exists():
            with zipfile.ZipFile(destination)as out:
                if set(out.namelist())!=set(expected)or any(out.read(n)!=b for n,b in expected.items()):
                    raise MvpError('SOURCE_CHANGED','Existing image-free staging differs; no overwrite')
        else:
            temporary=destination.with_suffix('.no-images.tmp')
            if temporary.exists():raise MvpError('TASK_CONFLICT','Unknown image-free staging file')
            with zipfile.ZipFile(temporary,'x')as out:
                for info in z.infolist():
                    if info.filename in expected:out.writestr(info,expected[info.filename])
            temporary.rename(destination)
    if read_book(source)['sheets']!=read_book(destination)['sheets']:raise MvpError('TASK_CONFLICT','Image removal changed cell data or formulas')
    with zipfile.ZipFile(destination)as z:
        if any(n.startswith('xl/media/')for n in z.namelist()):raise MvpError('TASK_CONFLICT','Image parts remain')
        for n in z.namelist():
            if n.endswith('.rels')and any(e.get('Type','').endswith('/image')for e in ET.fromstring(z.read(n))):
                raise MvpError('TASK_CONFLICT','Image relationships remain')
    return {'source_sha256':digest(source),'path':str(destination),'sha256':digest(destination),'removed_picture_objects':count,
            'removed_parts':sorted(removed&names),'modified_parts':sorted(modified),'all_cells_formulas_caches_preserved':True,'explicit_user_authorized':True}
