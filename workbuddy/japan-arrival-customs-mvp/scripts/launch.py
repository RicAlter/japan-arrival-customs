"""Start the configured WorkBuddy runtime using Windows' normal executable path."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile


SCRIPT = Path(__file__).resolve()
SKILL = SCRIPT.parents[1]
PUBLIC_FIELDS = set("""
    status step batch_id business_files deliverables identification material_task
    request counts query_finished product_card filled_cells retry_after_seconds
    batch_candidates source_role summary matching_summary website_material pictures imports library_imports library_update
    message next_action result_kind review_revision operator_submission_accepted sheets layouts workbook_task
    correction_file workcopy review_issues formal_output required_files file_count
    blocked_by missing_scope workbuddy_scope_file workbuddy_scope rules_root error
""".split())


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def pin(path, expected):
    if not re.fullmatch('[0-9a-f]{64}', expected) or not Path(path).is_file() or digest(path) != expected:
        raise ValueError(f'SOURCE_CHANGED: 安装文件校验失败 {path}')


def launch(home, action, arguments):
    release_id = read(SKILL / 'workbuddy-release.json')['adapter_git_sha']
    if not re.fullmatch('[0-9a-f]{40}', release_id):
        raise ValueError('SOURCE_CHANGED: Skill 版本无效')
    if home is None:
        pointer = Path(os.environ['LOCALAPPDATA']) / 'JapanArrival/install.local.json'
        if not pointer.is_file():
            raise ValueError('SETUP_REQUIRED: 请先完成首次配置')
        installed = read(pointer)
        if installed['release'] != release_id:
            raise ValueError('SETUP_REQUIRED: 请在 WorkBuddy 导入已配置的 Skill ZIP')
        home = Path(installed['home'])
    runtime = home / 'workbuddy-runtime' / release_id
    state = read(runtime / 'runtime.local.json')
    adapter = SCRIPT.with_name('operate.py')
    pin(adapter, state['adapter_sha256'])
    pin(state['python'], state['python_sha256'])
    if action == 'rules':
        pin(SKILL / 'WORKBUDDY_SCOPE.md', state['workbuddy_scope_sha256'])
    args = [state['python'], '-I', '-S', '-B', '-X', 'utf8', str(adapter), action, *arguments]
    env = {**os.environ, 'ARRIVAL_MVP_CONFIG': str(runtime / 'profile.local.json'),
           'ARRIVAL_MVP_CONFIG_SHA256': state['profile_sha256'],
           'ARRIVAL_MATERIAL_SOURCE_SHA256': state['material_source_sha256']}
    run = subprocess.run(args, capture_output=True, encoding='utf-8', env=env, timeout=3600)
    raw = json.loads(run.stdout)
    result = {key: raw[key] for key in sorted(PUBLIC_FIELDS & raw.keys())}
    material = raw.get('website_material', {})
    if 'error' in material:
        result['website_material'] = {key: value for key, value in material.items() if key != 'error'}
    issues = raw.get('issues') or []
    result.update(issue_count=len(issues), issues=issues[:12])
    if raw.get('schema') == 'arrival-confirmed-delivery/1' and raw.get('business_files'):
        result['receipt'] = str(Path(raw['business_files'][0]).with_name('pair-save-receipt.json'))
    if raw.get('error') or material.get('error'):
        try:
            log = home / 'diagnostics'
            log.mkdir(exist_ok=True)
            with NamedTemporaryFile('w', encoding='utf-8', dir=log, suffix='.json', delete=False) as stream:
                stream.write(run.stdout)
                result['diagnostic_file'] = stream.name
        except OSError:
            pass
    return run.returncode, result


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('action')
    parser.add_argument('--home-directory', type=Path)
    args, forwarded = parser.parse_known_args()
    try:
        code, result = launch(args.home_directory, args.action, forwarded)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        message = str(exc)
        hint = message.split(':', 1)[0]
        code = 1
        error = hint if hint in {'SOURCE_CHANGED', 'SETUP_REQUIRED'} else 'RUNTIME_FAILURE'
        result = {'status': 'failed', 'business_files': [],
                  'error': {'code': error, 'category': 'D', 'message': message}}
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
