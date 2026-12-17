"""Refresh the registered Feishu product card before new-batch matching."""

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import uuid

from . import local_library as library
from .sources import _col, _mapping


TOKEN = 'FggbsEHVbh1oNktDscuc30wwnob'
DETAIL = '6c6f65'
SHEETS = {DETAIL: '产品卡明细', 'QiNVye': '缺材质补数-20261111'}
VERSION_PREFIX = f'feishu-product-card:{TOKEN}:'
SEED_SHA = '67470025b3143eabfde40da4f8d71158b9294d4c4ccddc4063fea8e70cb079e7'


class OnlineCardError(ValueError):
    def __init__(self, message, reason='validation'):
        super().__init__(message)
        self.reason = reason


def find_cli():
    names = ('lark-cli.exe', 'lark-cli.cmd', 'lark-cli.bat') if os.name == 'nt' else ('lark-cli',)
    for name in names:
        path = shutil.which(name)
        if path:
            return str(Path(path).absolute())
    raise OnlineCardError('本机未找到飞书 CLI。', 'cli_missing')


def failure_reason(*streams):
    # CLI versions can emit structured errors on either stream. Do not return their
    # raw output (which can contain account or authorization details).
    for stream in streams:
        try:
            body = json.loads(stream)
        except (ValueError, TypeError):
            continue
        error = body.get('error') if isinstance(body, dict) else None
        if not isinstance(error, dict):
            continue
        tokens = {str(error.get(field, '')).lower() for field in ('code', 'type', 'kind')}
        if tokens & {'token_missing', 'token_expired', 'not_configured', 'unauthorized', 'auth', 'authentication'}:
            return 'authentication'
        if tokens & {'permission_denied', 'forbidden', 'access_denied', 'insufficient_scope', 'permission'}:
            return 'access'
        if tokens & {'network', 'timeout', 'transport', 'network_error'}:
            return 'transport'
    return 'query_failed'


def call(command, action, *flags, cwd=None):
    env = {**os.environ, 'LARKSUITE_CLI_NO_UPDATE_NOTIFIER': '1', 'LARKSUITE_CLI_NO_SKILLS_NOTIFIER': '1'}
    args = [command, 'sheets', action, '--spreadsheet-token', TOKEN, '--as', 'user', '--json', *flags]
    if os.name == 'nt' and Path(command).suffix.lower() in {'.cmd', '.bat'}:
        # CMD expands percent before execution even inside quotes. This workflow
        # supplies fixed arguments only; reject paths/arguments with expansion syntax.
        if any(any(char in arg for char in '%"\r\n') for arg in args):
            raise OnlineCardError('飞书 CLI 安装路径含命令解释字符。', 'execution')
        system_root = Path(os.environ.get('SystemRoot', r'C:\Windows'))
        cmd = system_root / 'System32' / 'cmd.exe'
        args = f'"{cmd}" /d /v:off /s /c "' + ' '.join(f'"{arg}"' for arg in args) + '"'
    try:
        result = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
        )
    except subprocess.TimeoutExpired:
        raise OnlineCardError('飞书产品卡读取超时。', 'transport') from None
    except OSError:
        raise OnlineCardError('飞书 CLI 无法启动。', 'execution') from None
    message = '无法读取飞书产品卡，请检查网络、飞书登录和该表的读取权限。'
    if result.returncode != 0:
        raise OnlineCardError(message, failure_reason(result.stdout, result.stderr))
    try:
        body = json.loads(result.stdout)
    except ValueError:
        raise OnlineCardError(message, 'response') from None
    if not isinstance(body, dict) or body.get('ok') is not True or not isinstance(body.get('data'), dict):
        raise OnlineCardError(message, failure_reason(result.stdout, result.stderr))
    return body['data']


def download(command, folder, info):
    tabs = {tab['sheet_id']: tab for tab in info['sheets']}
    if any(key not in tabs or tabs[key]['sheet_name'] != name for key, name in SHEETS.items()):
        raise OnlineCardError('飞书产品卡的已登记工作表发生变化，请核对表结构。')
    sheets = []
    for key, name in SHEETS.items():
        filename = key + '.csv'
        downloaded = call(command, '+workbook-export', '--file-extension', 'csv', '--sheet-id', key,
                          '--output-path', './' + filename, cwd=folder)
        path = folder / filename
        if not path.is_file() or path.stat().st_size != downloaded.get('size_bytes'):
            raise OnlineCardError('飞书产品卡导出文件不完整，请重新接续本批。')
        with path.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.reader(stream))
        # Feishu may trim unused rows from a CSV even when the sheet grid is larger.
        if len(rows) < 2 or len(rows) > tabs[key]['row_count']:
            raise OnlineCardError('飞书产品卡导出行数与线上不一致，请重新接续本批。')
        columns = {i: _col(i + 1) for i in range(len(rows[0]))}
        mapping = _mapping({columns[i]: value for i, value in enumerate(rows[0])}, 'product_card')
        required = {'yd', 'material'} | ({'name'} if key == DETAIL else set())
        if not required <= mapping.keys() or any(len(mapping[field]) != 1 for field in required):
            raise OnlineCardError('飞书产品卡的必要列无法唯一识别，请核对表结构。')
        allowed = {column for values in mapping.values() for column in values}
        keep = {idx for idx, col in columns.items() if col in allowed}
        sheets.append({'name': name, 'data': [[value if i in keep else '' for i, value in enumerate(row)]
                                              for row in rows]})
    return sheets


def refresh(home):
    command = find_cli()
    with library.writer(home):
        active = library.pointer(home)
        library.pinned(active)
        cards = [item for item in library.read_sources(active) if item['role'] == 'product_card']
        online = [item for item in cards if item['version'].startswith(VERSION_PREFIX)]
        if len(online) > 1:
            raise OnlineCardError('本机有多个启用的飞书产品卡快照，请核对本地库。')
        old_revision = int(online[0]['version'].removeprefix(VERSION_PREFIX)) if online else None
        for _ in range(2):
            info = call(command, '+workbook-info')
            revision = info['revision']
            if not isinstance(revision, int) or revision < 1 or old_revision is not None and revision < old_revision:
                raise OnlineCardError('飞书产品卡返回异常版本号，请核对线上版本。')
            if revision == old_revision:
                return {'status': 'unchanged', 'revision': revision, 'library': active,
                        'source_id': online[0]['source_id']}
            with TemporaryDirectory(prefix='arrival-feishu-card-') as work:
                folder = Path(work)
                records = download(command, folder, info)
                if call(command, '+revision-get')['revision'] != revision:
                    continue
                source = folder / f'feishu-product-card-r{revision}.json'
                source.write_text(json.dumps({'origin': TOKEN, 'revision': revision, 'sheets': records},
                                             ensure_ascii=False), encoding='utf-8')
                destination = home / 'snapshots' / f'library-{uuid.uuid4().hex}.sqlite3'
                obsolete = [item['source_id'] for item in cards
                            if item['sha256'] == SEED_SHA or item in online]
                staged = library.build(active, [{'role': 'product_card', 'path': str(source),
                                                 'version': VERSION_PREFIX + str(revision)}],
                                       destination, report=False, superseded_sources=obsolete)
                rows = staged['imports'][0]['rows']
                if not rows or staged['imports'][0]['skipped_sheets']:
                    destination.unlink()
                    raise OnlineCardError('产品卡明细未完整通过入库校验，请核对线上表。')
                reference = library.activate(home, staged)
                return {'status': 'saved', 'revision': revision, 'rows': rows, 'library': reference,
                        'source_id': staged['imports'][0]['source']['source_id']}
        raise OnlineCardError('导出期间飞书产品卡有新修改，请接续本批以重试。')


def handle(request):
    try:
        return refresh(Path(request['library_home']).resolve(strict=True))
    except (OSError, ValueError, KeyError, csv.Error) as exc:
        message = str(exc) if isinstance(exc, OnlineCardError) else '飞书产品卡同步校验失败，请检查在线表和本地库。'
        return {'status': 'failed', 'business_files': [],
                'error': {'code': 'ONLINE_PRODUCT_CARD_UNAVAILABLE', 'message': message,
                          'reason': getattr(exc, 'reason', 'validation')}}
