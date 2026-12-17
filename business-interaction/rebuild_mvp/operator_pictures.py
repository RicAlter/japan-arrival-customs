"""Prepare display-sized, row-verified photographs for the operator workbook."""
import hashlib
import csv
import io
import json
import posixpath
import shutil
from tempfile import NamedTemporaryFile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image, ImageOps
from .confirmed_delivery import confirmed_pieces
from .enrichment_export import A, export
from .purchase_images import RID, X, download, image_rows
from .service import digest, save_json
from .xlsxio import col_number, iter_rows, sheet_info


def identity(values):
    return tuple(str(values.get(col, '')).strip() for col in ('C', 'J', 'G', 'Q'))


def cache_folder(cache,key):
    fingerprint = hashlib.sha256(json.dumps(key,ensure_ascii=False).encode()).hexdigest()
    return cache/fingerprint[:2]/fingerprint


def cache_picture(folder, picture, key):
    folder.mkdir(parents=True,exist_ok=True)
    path = folder/(picture['sha256']+'.png')
    if not path.is_file():
        with NamedTemporaryFile(dir=folder,delete=False) as stream:
            temporary = Path(stream.name)
            with Path(picture['path']).open('rb') as source:
                shutil.copyfileobj(source,stream)
        temporary.replace(path)
    saved = {**picture,'identity':key,'path':str(path)}
    save_json(path.with_suffix('.json'),saved)


def thumbnail(data, target):
    with Image.open(io.BytesIO(data)) as photo:
        if photo.width * photo.height > 40_000_000:
            raise ValueError('图片过大')
        image = ImageOps.exif_transpose(photo)
        image.thumbnail((320, 320))
        image.convert('RGBA').save(target, format='PNG')
        return {'path': str(target), 'sha256': digest(target), 'width': image.width, 'height': image.height}


def relationships(archive, member):
    directory, name = posixpath.split(member)
    rel = f'{directory}/_rels/{name}.rels'
    if rel not in archive.namelist():
        return {}
    return {r.get('Id'): posixpath.normpath(posixpath.join(directory, r.get('Target'))).lstrip('/')
            for r in ET.fromstring(archive.read(rel)) if r.get('TargetMode') != 'External'}


def history_images(path, root, targets):
    sheet = sheet_info(path)[0]
    rows = {r['row']: identity(r['values']) for r in iter_rows(path, sheet['name'])}
    out = {}
    with ZipFile(path) as archive:
        for drawing in relationships(archive, sheet['path']).values():
            if not drawing.startswith('xl/drawings/') or not drawing.endswith('.xml'):
                continue
            media = relationships(archive, drawing)
            by_identity = defaultdict(set)
            for anchor in ET.fromstring(archive.read(drawing)):
                start = anchor.find(X+'from')
                blip = anchor.find('.//'+A+'blip')
                if start is None or start.findtext(X+'col') != '4' or blip is None:
                    continue
                key = rows.get(int(start.findtext(X+'row')) + 1)
                name = media.get(blip.get(RID+'embed'), '')
                if key in targets and all(key[:3]) and name.startswith('xl/media/'):
                    by_identity[key].add(name)
            for key, names in by_identity.items():
                if len(names) != 1:
                    continue
                name = next(iter(names))
                if archive.getinfo(name).file_size > 15_728_640:
                    continue
                target = root / ('historical-' + hashlib.sha256((path.name+name).encode()).hexdigest() + '.png')
                try:
                    picture = thumbnail(archive.read(name), target)
                except (OSError, ValueError, Image.DecompressionBombError):
                    continue
                for row in targets[key]:
                    out[str(row)] = {**picture, 'source': str(path), 'media': name}
    return out


def prepare(req):
    root, source = Path(req['output']), Path(req['input_file'])
    root.mkdir(parents=True, exist_ok=True)
    state = root/'pictures.json'
    policy = json.loads(Path(__file__).with_name('enrichment_policy.json').read_text(encoding='utf8'))
    sheet = req['sheet']
    columns = req.get('picture_columns')
    first = req.get('header_row', 1)
    selection = set(req['item_rows']) if 'item_rows' in req else None
    picture_col = col_number(columns['E']) - 1 if columns else None
    def values_for(row):
        if columns is None:
            return row['values']
        return {k: row['values'].get(c, '') for k, c in columns.items()}
    cache = Path(req['cache'])
    if state.is_file():
        job = json.loads(state.read_text(encoding='utf8'))
    else:
        occupied = image_rows(source, sheet, picture_col)
        if selection is not None:
            occupied &= selection
        targets = defaultdict(list)
        urls = defaultdict(list)
        for row in iter_rows(source, sheet):
            values, n = values_for(row), row['row']
            if n <= first or (selection is not None and n not in selection) or not (values.get('J') or values.get('C')) or n in occupied:
                continue
            targets[identity(values)].append(n)
            url = str(values.get('E', '')).strip()
            if url.startswith(('http://', 'https://')):
                urls[url].append(n)
        pictures = {}
        for path, expected in req.get('history', {}).items():
            if digest(path) != expected:
                raise ValueError('SOURCE_CHANGED: 已确认图片来源变化')
            pictures.update(history_images(Path(path), root, targets))
        for key,rows in targets.items():
            if not all(key):
                continue
            folder = cache_folder(cache,key)
            records = list(folder.glob('*.json'))
            if len(records) == 1:
                previous = json.loads(records[0].read_text(encoding='utf8'))
                path = records[0].with_suffix('.png')
                if previous.get('identity') == list(key) and path.is_file() and digest(path)==previous['sha256']:
                    for n in rows:
                        pictures.setdefault(str(n),{**previous,'path':str(path)})
        pending = {u: [n for n in ns if str(n) not in pictures] for u,ns in urls.items()}
        job = {'pictures': pictures, 'pending': {u:ns for u,ns in pending.items() if ns},
               'failed': {}, 'existing': len(occupied), 'eligible': sum(map(len,targets.values()))}
        save_json(state,job)
    def fetch(url):
        try:
            value = download(url,root,policy)
            target = root / ('display-' + value['sha256'] + '-' + hashlib.sha256(url.encode()).hexdigest()[:12] + '.png')
            return url, {**thumbnail(Path(value['path']).read_bytes(), target), 'url': url}
        except (ValueError, OSError, HTTPException, Image.DecompressionBombError) as exc:
            if isinstance(exc, HTTPError):
                retryable = exc.code in (408, 429) or 500 <= exc.code < 600
            else:
                retryable = isinstance(exc, (URLError, TimeoutError, ConnectionError, HTTPException))
            return url, {'error': str(exc)[:200], 'retryable': retryable}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for url, result in pool.map(fetch, list(job['pending'])[:36]):
            rows = job['pending'].pop(url)
            if result.get('retryable') and url not in job.setdefault('retried', []):
                job['retried'].append(url)
                job['pending'][url] = rows
            elif 'error' in result:
                job['failed'][url] = {**result,'rows':rows}
            else:
                job['pictures'].update({str(n):result for n in rows})
        save_json(state, job)
    summary = {'embedded_rows': job['existing'] + len(job['pictures']),
               'missing_rows': job['eligible'] - len(job['pictures']), 'pending_urls': len(job['pending'])}
    if job['pending']:
        return {'status':'pending', **summary}
    destination = root/'运营确认表.xlsx'
    if job['pictures']:
        export(source,destination,sheet,{},job['pictures'],policy,
               picture_column=picture_col)
    else:
        destination = source
    pending_list = root/'待补资料.csv'
    embedded = image_rows(destination, sheet, picture_col)
    published = set()
    with pending_list.open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(['确认表行','商品编码','日文名称','待核项目'])
        for row in iter_rows(destination,sheet):
            n, values = row['row'], values_for(row)
            if n <= first or (selection is not None and n not in selection) or not (values.get('J') or values.get('C')):
                continue
            key = identity(values)
            picture = job['pictures'].get(str(n))
            if picture and all(key) and (key,picture['sha256']) not in published:
                cache_picture(cache_folder(cache,key),picture,key)
                published.add((key,picture['sha256']))
            missing = [name for col,name in [('F','商品名称'),('G','规格'),('H','采购价'),
                       ('AA','IP'),('O','申报材质'),('R','网站材质')]
                       if not values.get(col)]
            if confirmed_pieces(values) is None:
                missing.append('件数依据（核对实际件数或盒装数与盒规）')
            if n not in embedded:
                missing.append('商品图片')
            if missing:
                writer.writerow([n,values.get('C',''),values['J'],'、'.join(missing)])
    return {'status':'ready', 'workcopy': str(destination), 'missing_list':str(pending_list), **summary}
