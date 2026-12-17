"""Configure the operator PC without requiring PowerShell script execution."""
import argparse
import hashlib
import json
import msvcrt
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZipFile


SKILL = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def pin(path, expected):
    if not re.fullmatch('[0-9a-f]{64}', expected or '') or not path.is_file() or digest(path) != expected:
        raise ValueError(f'SOURCE_CHANGED: 文件不存在或摘要不符 {path}')


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        temp = Path(stream.name)
        json.dump(data, stream, ensure_ascii=False, indent=2)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def safe_path(root, name):
    path = (root / PurePosixPath(name)).resolve()
    if '\\' in name or ':' in name or not path.is_relative_to(root) or '..' in PurePosixPath(name).parts:
        raise ValueError(f'CONFIG_INVALID: 安装包包含异常路径 {name}')
    return path


def open_profile(runtime):
    state = read(runtime / 'runtime.local.json')
    path = runtime / 'profile.local.json'
    pin(path, state['profile_sha256'])
    return read(path)


def initial_profile(home, args, manifest):
    if args.data_directory is None or args.expected_data_manifest_sha256 is None:
        raise ValueError('SETUP_REQUIRED: 首次配置需要运营资料包和资料清单摘要')
    folder = args.data_directory.resolve(strict=True)
    pin(folder / 'data-manifest.json', args.expected_data_manifest_sha256)
    data = read(folder / 'data-manifest.json')
    compatible = [manifest['core_git_sha'], *manifest['compatible_data_core_git_shas']]
    if data['schema'] != 'arrival-mvp-operator-data/1' or data['core_git_sha'] not in compatible:
        raise ValueError('CONFIG_INVALID: 运营资料包与当前 Skill 版本不兼容')
    inventory = data['files']
    for name in inventory:
        if not re.fullmatch(r'(library/active\.json|library/snapshots/[a-z0-9-]+\.sqlite3|assets/[a-z0-9-]+\.(xlsx|json))', name):
            raise ValueError(f'CONFIG_INVALID: 运营资料包包含异常文件 {name}')
    profile = {'runs': str(home/'runs'), 'library_home': str(home/'library'), 'batches': {},
               'matching': {'sources': [], 'layout_contract': str(home/'assets/layout.json'),
                            'layout_sha256': inventory['assets/layout.json']},
               'delivery': {'vat_rate': data['vat_rate']}}
    for field in ('tax_history', 'tax_catalogue', 'internal_template'):
        name = 'assets/' + field.replace('_', '-') + '.xlsx'
        profile['delivery'][field] = {'path': str(home/name), 'sha256': inventory[name]}
    home.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=home.parent, prefix='.arrival-install-') as folder_name:
        stage = Path(folder_name) / 'data'
        for name, expected in inventory.items():
            source = safe_path(folder, name)
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            pin(target, expected)
        save(stage/'setup-seed.json', profile)
        stage.rename(home)
    return profile


def core_install(source, home, expected):
    target = home / 'workbuddy-cores' / expected
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent, prefix='.core-') as folder:
            stage = Path(folder).resolve() / 'core'
            with ZipFile(source) as archive:
                for name in archive.namelist():
                    safe_path(stage, name)
                archive.extractall(stage)
            pin(stage/'release-manifest.json', expected)
            stage.rename(target)
    pin(target/'release-manifest.json', expected)
    return target


def install(args, root):
    pointer = root/'install.local.json'
    previous = root/'install.previous.json'
    active = read(pointer) if pointer.is_file() else None
    if args.rollback:
        prior = read(previous)
        open_profile(Path(prior['home'])/'workbuddy-runtime'/prior['release'])
        save(pointer, prior)
        return {'status': 'rolled_back', **prior}

    manifest_path = SKILL/'workbuddy-release.json'
    pin(manifest_path, args.expected_skill_manifest_sha256)
    manifest = read(manifest_path)
    release = manifest['adapter_git_sha']
    core_sha = manifest['core_manifest_sha256']
    if not re.fullmatch('[0-9a-f]{40}', release) or not re.fullmatch('[0-9a-f]{64}', core_sha):
        raise ValueError('CONFIG_INVALID: 安装版本无效')
    for name, expected in manifest['files'].items():
        pin(safe_path(SKILL, name), expected)
    payload = SKILL/'payload/mvp-release.zip'
    if manifest['files']['payload/mvp-release.zip'] != manifest['core_archive_sha256']:
        raise ValueError('SOURCE_CHANGED: 业务核心摘要不一致')

    home = (args.home_directory or Path(active['home'] if active else root/'data')).resolve()
    reuse = getattr(args, 'reuse_release', None)
    if reuse and (args.home_directory is None or not re.fullmatch('[0-9a-f]{40}', reuse)):
        raise ValueError('SETUP_REQUIRED: 复用现有运行记录需要明确数据目录和完整旧版本号')
    if reuse:
        baseline = home/'workbuddy-runtime'/reuse
        existing = open_profile(baseline)
        if Path(existing['runs']).resolve() != home/'runs' or Path(existing['library_home']).resolve() != home/'library':
            raise ValueError('CONFIG_INVALID: 原配置与业务目录不一致')
        pin(Path(existing['release']['root'])/'release-manifest.json', existing['release']['manifest_sha256'])
        if existing['release']['manifest_sha256'] != core_sha:
            raise ValueError('SETUP_REQUIRED: 在途批次须使用原已核验业务核心')
    if active and not args.no_activate and home != Path(active['home']) and not reuse:
        raise ValueError('SETUP_REQUIRED: 升级请沿用已配置的数据目录')
    if active and args.no_activate and home == Path(active['home']):
        raise ValueError('SETUP_REQUIRED: 隔离预检需要独立数据目录')
    runtime = home/'workbuddy-runtime'/release
    python = Path(sys.executable).resolve()
    import sysconfig
    tag = f'cp{sys.version_info.major}{sys.version_info.minor}'
    wheel_name = f'payload/pillow-12.2.0-{tag}-{tag}-win_amd64.whl'
    if sysconfig.get_platform() != 'win-amd64' or wheel_name not in manifest['files']:
        raise ValueError('SETUP_REQUIRED: 图片组件需要 Windows x64 Python 3.11 至 3.14')
    interpreter = {'path': str(python), 'sha256': digest(python)}
    state_path = runtime/'runtime.local.json'
    if state_path.is_file():
        profile = open_profile(runtime)
        if profile['python'] != interpreter:
            raise ValueError('SETUP_REQUIRED: 请使用配置该版本时的 Python')
    else:
        baseline = home/'workbuddy-runtime'/reuse if reuse else (home/'workbuddy-runtime'/active['release']
                    if active and home == Path(active['home']) else home)
        if (baseline/'runtime.local.json').is_file():
            profile = open_profile(baseline)
            if Path(profile['runs']).resolve() != home/'runs' or Path(profile['library_home']).resolve() != home/'library':
                raise ValueError('CONFIG_INVALID: 现有数据目录与安装记录不一致')
        elif (home/'setup-seed.json').is_file():
            profile = read(home/'setup-seed.json')
            if profile.get('runs') != str(home/'runs') or profile.get('library_home') != str(home/'library'):
                raise ValueError('CONFIG_INVALID: 首次配置数据目录已变化')
        elif home.exists():
            raise ValueError('SETUP_REQUIRED: 此目录没有已登记的运行配置，请使用原安装目录或新建目录')
        else:
            profile = initial_profile(home, args, manifest)
        core = core_install(payload, home, core_sha)
        profile.update(version=manifest['version'], python=interpreter,
                       workbook_modules={k:v for k,v in manifest['files'].items() if k.startswith('payload/workbook/')},
                       release={'root': str(core), 'manifest_sha256': core_sha},
                       renderer={'backend': 'xlsxwriter'},
                       picture_wheel={'name': wheel_name, 'sha256': manifest['files'][wheel_name]})
        profile_path = runtime/'profile.local.json'
        save(profile_path, profile)
        save(state_path, {'python': str(python), 'python_sha256': interpreter['sha256'],
                          'adapter_sha256': manifest['files']['scripts/operate.py'],
                          'profile_sha256': digest(profile_path),
                          'workbuddy_scope_sha256': manifest['files']['WORKBUDDY_SCOPE.md'],
                          'material_source_sha256': manifest['files']['payload/material-source.zip']})
        (home/'setup-seed.json').unlink(missing_ok=True)

    probe = subprocess.run([str(python), '-I', '-B', '-X', 'utf8', str(SKILL/'scripts/launch.py'),
                            'preflight', '--home-directory', str(home)], encoding='utf-8',
                           capture_output=True, timeout=300)
    result = json.loads(probe.stdout)
    if not probe.returncode and result.get('status') == 'ready' and not args.no_activate:
        if active and active['release'] != release:
            save(previous, active)
        save(pointer, {'home': str(home), 'release': release})
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-directory', type=Path)
    parser.add_argument('--home-directory', type=Path)
    parser.add_argument('--reuse-release', help='复用指定数据目录中已验证的旧运行配置')
    parser.add_argument('--expected-skill-manifest-sha256')
    parser.add_argument('--expected-data-manifest-sha256')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--no-activate', action='store_true')
    action.add_argument('--rollback', action='store_true')
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 11):
            raise ValueError('SETUP_REQUIRED: 需要 Python 3.11 或更新版本')
        root = Path(os.environ['LOCALAPPDATA'])/'JapanArrival'
        root.mkdir(parents=True, exist_ok=True)
        with (root/'setup.lock').open('a+b') as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            result = install(args, root)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        result = {'status': 'failed', 'error': {'message': str(exc)}}
    print(json.dumps(result, ensure_ascii=False))
    return int(result['status'] not in {'ready', 'rolled_back'})


if __name__ == '__main__':
    raise SystemExit(main())
