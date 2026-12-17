"""WorkBuddy preflight and operator actions over the approved frozen MVP."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile, TemporaryDirectory
import uuid
from zipfile import BadZipFile, ZipFile


SOURCE_ROLES = {'purchase_list', 'order_detail', 'purchase_order', 'product_catalog',
                'daily_material', 'prior_material', 'product_card'}
WHOLESALE_ROLE = 'actual_wholesale'
CONFIRMED_REVIEW_ROLE = 'confirmed_review'
SCC_ROLE = 'scc_workbook'
BATCH_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}')
SHIPMENT_ID = re.compile(r'(?<![A-Za-z0-9])KMT20[0-9]{6}(?![0-9])', re.I)


class Refused(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, message, code="CONFIG_INVALID"):
    if not condition:
        raise Refused(code, message)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pin(path, expected):
    require(isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected)
            and Path(path).is_file() and digest(path) == expected,
            f"固定文件缺失或摘要不符：{path}", "SOURCE_CHANGED")


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(data, ensure_ascii=False, indent=2).encode('utf8'))
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def preserve(upload, target, expected):
    if not target.exists():
        with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                with upload.open('rb') as source:
                    shutil.copyfileobj(source, stream)
            except BaseException:
                stream.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            pin(temporary, expected)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    pin(target, expected)


@contextmanager
def operator_lock(root, attempts=3):
    with (root / '.operator-run.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        for attempt in range(attempts):
            stream.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if attempt + 1 == attempts:
                    raise Refused('RUN_BUSY', '本批正在执行。稍后查询进度，再接续当前批次。') from exc
                time.sleep(1)
        yield


class Batch:
    def __init__(self, config, batch):
        if batch is not None:
            require(BATCH_ID.fullmatch(batch), "批次号无效", "INPUT_INVALID")
        root = Path(config["runs"])
        require(root.is_absolute(), "任务根目录须为本机绝对路径")
        self.root = root.resolve() / batch if batch else root.resolve()
        require(self.root.resolve() == self.root, "批次目录必须位于配置的本机任务根目录")
        self.batch = batch
        self.config = config
        python = config["python"]
        pin(python["path"], python["sha256"])
        require(Path(sys.executable).resolve() == Path(python["path"]).resolve(), "执行 Python 与配置不符")
        release = config["release"]
        self.release = Path(release["root"]).resolve()
        self.release_sha = release["manifest_sha256"]
        manifest = self.release / "release-manifest.json"
        pin(manifest, self.release_sha)
        self.bootstrap = self.release / "scripts/release.py"
        pin(self.bootstrap, load(manifest)["files"]["scripts/release.py"]["sha256"])
        require(not self.root.is_relative_to(self.release), "任务目录与冻结程序目录不能重叠")

    def invoke(self, *args):
        call = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(self.bootstrap), *map(str, args)]
        proc = subprocess.run(call, capture_output=True, encoding="utf-8", timeout=1800)
        try:
            result = json.loads(proc.stdout)
        except ValueError as exc:
            raise Refused("RUNTIME_FAILURE", "冻结程序未返回可读回执") from exc
        require(proc.returncode == 0 or result.get("status") == "failed", "冻结程序退出异常", "RUNTIME_FAILURE")
        return result

    def preflight(self, summary_file):
        matching = self.config["matching"]
        library = self.library_command("inspect") if self.config.get("library_home") else None
        if library and library.get("status") == "failed":
            return library
        entries = library["sources"] if library else matching["sources"]
        masters = [source for source in entries if source.get("role") == "business_summary"]
        require(len(masters) == 1, "请登记唯一一份《至今到货》（《至今报单汇总》）")
        master = masters[0]
        if library:
            for source in matching.get("sources",[]):
                if source.get("role")=="business_summary":
                    raise Refused("CONFIG_INVALID","商品库模式从库内读取主表")
            master_summary={"file":master["source_file"],"sha256":master["sha256"],"version":master["version"]}
            if summary_file is not None:
                pin(self.upload_path(summary_file),master["sha256"])
        else:
            source = Path(master["path"]).resolve()
            master_summary={"path":str(source),"sha256":master["sha256"]}
        if not library and summary_file is not None:
            requested = Path(summary_file)
            require(requested.is_absolute(), "请提供《至今到货》的本地完整路径", "INPUT_INVALID")
            require(requested.resolve() == source,
                    f"用户确认的《至今到货》与已登记路径不同：{source}。请核验并重新绑定。",
                    "SOURCE_CHANGED")
        if not library:
            try:
                pin(source, master.get("sha256"))
            except Refused as exc:
                raise Refused(exc.code, f"《至今到货》文件无法核验：{source}。请核对路径或更新后重新绑定。") from exc
        pin(matching["layout_contract"], matching.get("layout_sha256"))
        for label in ("tax_history", "tax_catalogue", "internal_template"):
            ref = self.config["delivery"][label]
            pin(ref["path"], ref["sha256"])
        release = self.invoke("verify-release", "--release", self.release, "--expected-release-sha256", self.release_sha)
        if release["status"] == "failed":
            return release

        if self.config["renderer"].get("backend") == "xlsxwriter":
            check = self.companion_request({'workflow': 'portable_xlsx_preflight'})
            require(check.get('spreadsheet_renderer') == 'xlsxwriter', '表格生成和读回预检未通过', 'RUNTIME_FAILURE')
            renderer_summary = {'spreadsheet_renderer': 'xlsxwriter'}
        else:
            renderer_summary = self.preflight_node()
        for location in [self.root] + ([Path(self.config['library_home'])] if library else []):
            while not location.exists():
                location = location.parent
            try:
                with NamedTemporaryFile(dir=location, prefix='.arrival-preflight-') as trial:
                    trial.write(b'ok')
            except OSError as exc:
                raise Refused('CONFIG_INVALID', f'保存位置不可写：{location}') from exc

        return {
            "status": "ready", "step": "preflight", "business_files": [],
            "summary": {"arrival_master": master_summary,
                        "python": sys.version.split()[0], **renderer_summary, "output_location": str(self.root),
                        "released_source": release["source_git_sha"]},
        }

    def preflight_node(self):
        renderer = self.config["renderer"]
        node = Path(renderer["node"])
        require(node.is_absolute() and node.is_file(), f"无法启动已配置的 Node：{node}")
        modules = Path(renderer["node_modules"])
        require(modules.is_absolute() and (modules / "@oai/artifact-tool/package.json").is_file(),
                f"找不到已配置的表格工具 artifact-tool：{modules}")
        require(modules.name.casefold() == "node_modules", "表格工具路径必须指向 node_modules")
        smoke = (
            "import {Workbook, SpreadsheetFile} from '@oai/artifact-tool'; "
            "const book=Workbook.create(); "
            "book.worksheets.add('preflight').getRange('A1').values=[['ok']]; "
            "await SpreadsheetFile.exportXlsx(book); console.log(process.version);"
        )
        env = {key: value for key, value in os.environ.items() if key.upper() not in {"NODE_OPTIONS", "NODE_PATH"}}
        try:
            probe = subprocess.run([str(node), "--input-type=module", "-e", smoke], cwd=modules.parent,
                                   env=env, capture_output=True, encoding="utf-8", timeout=45)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused("RUNTIME_FAILURE", f"Node 或表格工具无法运行：{exc}") from exc
        require(probe.returncode == 0, "表格工具试跑失败：" + probe.stderr[-800:], "RUNTIME_FAILURE")
        node_version = probe.stdout.strip().split("\n")[-1].strip()
        require(re.fullmatch(r"v\d+\.\d+\.\d+.*", node_version), "Node 未返回有效的试跑回执", "RUNTIME_FAILURE")

        return {"node": node_version, "artifact_tool": "xlsx_export_passed"}

    def library_command(self, action, context=None):
        home=self.config.get("library_home")
        require(home and Path(home).is_absolute(),"请配置运营机本地商品库目录")
        args=["local-library","--release",self.release,"--expected-release-sha256",self.release_sha,
              "--library-action",action,"--library-home",home]
        if context is None:
            return self.invoke(*args)
        with NamedTemporaryFile(suffix=".json",delete=False) as temporary:
            path=Path(temporary.name)
            temporary.write(json.dumps(context,ensure_ascii=False).encode("utf8"))
        try:
            return self.invoke(*args,"--context",path)
        finally:
            path.unlink()

    def rules(self, context):
        result = self.invoke('resolve-rules', '--release', self.release, '--expected-release-sha256',
                             self.release_sha, '--context', context)
        scope_file = Path(__file__).resolve().parents[1] / 'WORKBUDDY_SCOPE.md'
        result.update(rules_root=str(self.release), workbuddy_scope_file=str(scope_file))
        if result['status'] == 'ready':
            selected = set(result['rule_ids'])
            actions = {}
            scope = {}
            if 'F04-002' in selected:
                scope['default_enabled'] = {'material_web_lookup': ['F04-002']}
            if 'F08-001' in selected:
                actions['picture_link_lookup'] = ['COMMON-005', 'F08-001']
            if 'F08-002' in selected:
                actions['picture_download_and_embed'] = ['COMMON-005', 'F08-002']
            if actions:
                scope.setdefault('default_enabled', {}).update(actions)
            if scope:
                result['workbuddy_scope'] = scope
        return result

    def matching_fields(self, source, product_library=None):
        fields={**self.config["matching"],"input_file":str(source)}
        pin(fields["layout_contract"],fields.pop("layout_sha256"))
        if product_library is not None:
            fields['product_library'] = product_library
        elif self.config.get("library_home"):
            library=self.library_command("inspect")
            if library["status"]=="failed":
                raise Refused(library["error"]["code"],library["error"]["message"])
            fields["product_library"]=library["library"]
        return fields

    @contextmanager
    def companion_runtime(self, request):
        payload = Path(__file__).resolve().parents[1] / 'payload/material-source.zip'
        pin(payload, os.environ.get('ARRIVAL_MATERIAL_SOURCE_SHA256'))
        with TemporaryDirectory(prefix='arrival-workflow-') as temporary:
            folder = Path(temporary)
            with ZipFile(payload) as archive:
                members = [name for name in archive.namelist() if name.startswith('business-interaction/')
                           and '/tests/' not in name]
                require(all((folder / name).resolve().is_relative_to(folder) for name in members),
                        '运行包路径异常', 'SOURCE_CHANGED')
                archive.extractall(folder, members)
            for member, expected in self.config['workbook_modules'].items():
                relative = member.removeprefix('payload/workbook/')
                workbook = request['workflow'] == 'workbook_task' or 'picture_columns' in request
                website_io = request['workflow'] == 'material_query_v1' and relative == 'rebuild_mvp/service.py'
                if workbook or website_io:
                    source = Path(__file__).resolve().parents[1] / member
                    pin(source, expected)
                    shutil.copyfile(source, folder / 'business-interaction' / relative)
            if request['workflow'] in {'portable_xlsx_preflight','operator_pictures'} and self.config.get('picture_wheel'):
                component = self.config['picture_wheel']
                wheel = Path(__file__).resolve().parents[1] / component['name']
                pin(wheel, component['sha256'])
                with ZipFile(wheel) as archive:
                    archive.extractall(folder / 'business-interaction')
            yield folder

    def run_companion(self, folder, request, timeout):
        config = folder / 'request.json'
        save(config, request)
        run = subprocess.run([sys.executable, '-E', '-s', '-B', '-X', 'utf8',
                              str(folder / 'business-interaction/run.py'), '--request', str(config)],
                             capture_output=True, encoding='utf-8', timeout=timeout)
        result = json.loads(run.stdout)
        require(run.returncode == 0 or result.get('status') == 'failed',
                '扩展运行入口未返回有效回执', 'RUNTIME_FAILURE')
        return result

    def companion_request(self, request, *, timeout=60):
        with self.companion_runtime(request) as folder:
            deadline = time.monotonic() + 90
            while True:
                result = self.run_companion(folder, request, timeout)
                # Each image chunk already checkpoints its own downloads and retries.
                if (request['workflow'] != 'operator_pictures' or result.get('status') != 'pending'
                        or not result.get('pending_urls') or time.monotonic() >= deadline):
                    return result

    def refresh_product_card(self):
        try:
            return self.companion_request({'workflow': 'online_product_card_v1',
                                           'library_home': self.config['library_home']}, timeout=420)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            return {'status': 'failed', 'business_files': [], 'error': {
                'code': 'ONLINE_PRODUCT_CARD_UNAVAILABLE', 'reason': 'execution',
                'message': '飞书产品卡未返回有效回执。'}}

    def card_status(self):
        path = self.root / 'product-card-status.json'
        return load(path) if path.is_file() else {}

    def record_card_status(self, card, library, *, sources=()):
        status = {key: card[key] for key in ('status', 'revision', 'rows', 'source_id') if key in card}
        status['library_sha256'] = library['sha256']
        if card['status'] == 'failed':
            status.update(status='local_fallback', reason=card['error'].get('reason', 'query_failed'),
                          local_versions=[item.get('version', '') for item in sources if item['role'] == 'product_card'])
        save(self.root / 'product-card-status.json', status)
        return status

    def material(self, context, *, runtime=None):
        require(isinstance(context, dict), '网站材质任务资料格式异常', 'INPUT_INVALID')
        action = context.get('action')
        require(action in {'prepare', 'current', 'fetch', 'submit', 'writeback', 'advance'},
                '网站材质操作不明确', 'INPUT_INVALID')
        tasks = self.root / '网站材质'
        task = context.get('material_task')
        if action == 'prepare':
            upload = self.upload_path(context.get('input_file'))
            task = digest(upload)[:24]
            if context.get('code_column'):
                task = hashlib.sha256(json.dumps([task, context['sheet'], context['code_column']],
                                                  ensure_ascii=False).encode()).hexdigest()[:24]
        elif task is None:
            saved_tasks = [p.parent.name for p in tasks.glob('*/job.json') if p.is_file()]
            if len(saved_tasks) == 1:
                task = saved_tasks[0]
        require(isinstance(task, str) and re.fullmatch('[0-9a-f]{24}', task),
                '请按批次找回网站材质任务', 'INPUT_INVALID')
        target = tasks / task
        require(target.resolve() == target, '网站材质任务目录异常', 'INPUT_INVALID')
        request = {'workflow': 'material_query_v1', 'action': action, 'task_root': str(target)}
        if action == 'prepare':
            if (target / 'job.json').is_file():
                request['action'] = 'current'
            else:
                request.update(input_file=str(upload), sheet=context.get('sheet'), website_only=True, one_pass=True, nonblocking=True)
                if context.get('code_column'):
                    request['columns'] = {'code': context['code_column']}
        if action in {'fetch', 'advance'}:
            request['allow_online'] = True
        if action == 'submit':
            request.update({key: context[key] for key in ('request_id','http_status','body','final_url','transport_error')
                            if key in context})
        if action == 'writeback' and (target / 'last-writeback.json').is_file():
            saved = load(target / 'last-writeback.json')
            if all(Path(p).is_file() for p in saved['business_files']):
                return {**saved, 'material_task': task}
        if action == 'writeback':
            require((target / 'job.json').is_file() and all(
                item['status'] in {'found','not_found','deferred'}
                for item in load(target / 'job.json')['codes'].values()),
                '这轮网站材质查询还在进行，请先接续待查商品。', 'INPUT_INVALID')

        result = (self.companion_request(request) if runtime is None else
                  self.run_companion(runtime, request, 450 if action == 'writeback' else 60))
        require(result.get('schema') == 'material-foundation/1' or result.get('status') == 'failed',
                '网站材质程序未返回有效回执', 'RUNTIME_FAILURE')
        return {**result, 'material_task': task}

    def material_progress(self, task, *, start=False):
        require(re.fullmatch('[0-9a-f]{24}', task), '网站任务标识无效', 'INPUT_INVALID')
        folder = self.root / '网站材质' / task
        job = load(folder / 'job.json')
        counts = Counter(item['status'] for item in job['codes'].values())
        finished = all(state in {'found', 'not_found', 'deferred'} for state in counts)
        progress = {'material_task': task, 'counts': dict(counts), 'unique_codes': len(job['codes']),
                    'query_finished': finished, 'status': 'completed' if finished else 'pending'}
        result = folder / 'last-writeback.json'
        if result.is_file():
            written = load(result)
            progress.update(filled_cells=written['filled_cells'], evidence_file=written['business_files'][0])
        elif start and (not finished or counts['found']):
            try:
                with operator_lock(folder, attempts=1):
                    pass
                flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                subprocess.Popen([sys.executable, '-I', '-S', '-B', '-X', 'utf8', __file__,
                                      'material-worker', '--batch', self.batch, '--material-task', task],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=flags)
            except Refused as exc:
                if exc.code != 'RUN_BUSY':
                    raise
            except OSError as exc:
                save(folder / '后台诊断.json', {'reason': str(exc)})
                progress['status'] = 'pending_retry'
        return progress

    def material_worker(self, task):
        require(re.fullmatch('[0-9a-f]{24}', task), '网站任务标识无效', 'INPUT_INVALID')
        folder = self.root / '网站材质' / task
        with operator_lock(folder, attempts=1), self.companion_runtime({'workflow': 'material_query_v1'}) as runtime:
            job = load(folder / 'job.json')
            pin(job['source'], job['source_sha256'])
            failures = 0
            while True:
                result = self.material({'action': 'advance', 'material_task': task}, runtime=runtime)
                if result.get('query_finished'):
                    if result.get('counts', {}).get('found'):
                        result = self.material({'action': 'writeback', 'material_task': task}, runtime=runtime)
                    if result['status'] != 'failed':
                        return result
                if result.get('network_unavailable') or result['status'] == 'failed':
                    save(folder / '后台诊断.json', result)
                    failures += 1
                    if failures >= 3 or result.get('error', {}).get('code') == 'SOURCE_CHANGED':
                        return result
                    time.sleep(65)
                    continue
                failures = 0
                time.sleep(max(0, min(65, result.get('retry_after_seconds', 0))))

    def first_stage_material(self, reviewed, *, advance):
        source = reviewed['reviewed_source']
        task = source['sha256'][:24]
        query = self.root / '网站材质' / task
        if not (query / 'job.json').is_file():
            if not advance:
                return reviewed, {'status': 'pending', 'query_finished': False}
            prepared = self.material({'action': 'prepare', 'input_file': source['path'],
                                      'sheet': load(self.root / 'review/job.json')['sheet']})
            if prepared['status'] == 'failed':
                return reviewed, prepared
        if advance:
            save(self.root / '网站补查任务.json', {'material_task': task})
        return reviewed, self.material_progress(task, start=advance)

    def material_workcopy(self, reviewed, pictures, progress):
        """Publish one stable picture workbook with evidence available at issuance."""
        task = progress.get('material_task')
        if not task or not progress.get('counts', {}).get('found'):
            return pictures
        query = self.root / '网站材质' / task
        job = load(query / 'job.json')
        require(job['source_sha256'] == reviewed['reviewed_source']['sha256']
                and job['source'] == reviewed['reviewed_source']['path']
                and job['columns'] == {'code': 'C', 'material': 'R'},
                '网站来源与本批确认表不一致', 'SOURCE_CHANGED')
        source = Path(pictures['workcopy'])
        slot = self.root / '图片' / str(reviewed['revision'])
        target = slot / '运营确认表_含网站参考.xlsx'
        with TemporaryDirectory(dir=slot) as temporary:
            snapshot = Path(temporary)
            save(snapshot / 'job.json', job)
            result = self.companion_request({'workflow': 'material_query_v1', 'action': 'writeback',
                'task_root': str(snapshot), 'input_file': str(source), 'destination': str(snapshot / '确认表.xlsx')},
                timeout=450)
            if result.get('status') == 'written':
                Path(result['business_files'][0]).replace(target)
                return {**pictures, 'workcopy': str(target), 'website_cells_at_issue': result['filled_cells']}
            save(slot / '网站参考诊断.json', result)
        return {**pictures, 'website_cells_at_issue': 0}

    def binding(self, name, profile, renderer=False):
        portable = self.config['renderer'].get('backend') == 'xlsxwriter' if renderer else False
        if portable and profile is not None:
            profile = {**profile, 'renderer': self.config['renderer']}
        deployed = self.root / (name + "-binding")
        receipt = self.root / (name + "-pin.json")
        if receipt.is_file():
            saved = load(receipt)
            require(Path(saved["binding"]) == deployed / "binding.json", "任务绑定路径变化", "SOURCE_CHANGED")
            pin(saved["binding"], saved["expected_binding_sha256"])
            binding = load(saved["binding"])
            require(binding["release_manifest_sha256"] == self.release_sha, "任务使用另一发布版本", "SOURCE_CHANGED")
            if profile is not None:
                pin(binding["profile"]["path"], binding["profile"]["sha256"])
                require(load(binding["profile"]["path"]) == profile, "任务来源或配置变化", "SOURCE_CHANGED")
            return saved
        require(profile is not None, "该批次还没有相应任务", "INPUT_INVALID")
        if deployed.exists():
            # An interrupted bind is unpublished. Retain it and let the same action recreate it.
            from uuid import uuid4
            require(not (self.root / name / 'job.json').exists(), '已运行任务的绑定回执缺失', 'SOURCE_CHANGED')
            deployed.rename(deployed.with_name('interrupted-' + uuid4().hex))
        opts = []
        if renderer and not portable:
            opts = ["--node", self.config["renderer"]["node"], "--node-modules", self.config["renderer"]["node_modules"]]
        with NamedTemporaryFile(suffix=".json", dir=self.root, delete=False) as temp:
            config_file = Path(temp.name)
            temp.write(json.dumps(profile, ensure_ascii=False).encode("utf8"))
        try:
            saved = self.invoke("bind-runtime", "--release", self.release, "--expected-release-sha256", self.release_sha,
                                "--profile", config_file, "--output", deployed, *opts)
        finally:
            config_file.unlink()
        if saved.get("status") == "failed":
            raise Refused(saved["error"]["code"], saved["error"]["message"])
        save(receipt, saved)
        return saved

    def run(self, name, action, profile=None, *args, renderer=False):
        bound = self.binding(name, profile, renderer)
        return self.invoke("run", "--binding", bound["binding"], "--expected-binding-sha256",
                           bound["expected_binding_sha256"], "--action", action, *args)

    def profile(self, name, mode, fields):
        return {**fields, "batch_id": self.batch, "output": str(self.root / name),
                "workflow": "rebuild_mvp_v1", "mode": mode}

    def prepare(self, upload):
        require(not (self.root / '已确认来源.json').exists(),
                '本批已从确认资料开始，请查询本批状态', 'TASK_CONFLICT')
        source = self.root / '原始到货.xlsx'
        approval = self.config['batches'].get(self.batch)
        require(approval or self.config.get('library_home'), '批次缺少原件依据', 'INPUT_INVALID')
        if re.fullmatch(r'20\d{2}SCC-\d{4}', self.batch, re.I):
            identified = self.identify(upload)
            require(identified.get('identification') in {'scc_packing_invoice', 'saved_source'},
                    '请提供该批 SCC 的日方发票及装箱原件。', 'INPUT_INVALID')
        original_sha = approval['input_sha256'] if approval else digest(upload)
        pin(upload, original_sha)
        reference = self.root / '原始到货.json'
        if reference.exists():
            require(load(reference)['sha256'] == original_sha, '原始到货文件与本批登记不同', 'SOURCE_CHANGED')
        else:
            save(reference, {'sha256': original_sha})
        preserve(upload, source, original_sha)
        return self.prepare_matching(source)

    def prepare_matching(self, source):
        original = self.root / '原始到货.json'
        require(original.is_file(), '本批日方原件缺少摘要回执', 'SOURCE_CHANGED')
        pin(source, load(original)['sha256'])
        if (self.root / 'matching-pin.json').exists():
            matched = self.run('matching', 'prepare')
        else:
            library = None
            if self.config.get('library_home'):
                card = self.refresh_product_card()
                if card.get('status') == 'failed':
                    local = self.library_command('inspect')
                    if local['status'] == 'failed':
                        return local
                    library = local['library']
                    self.record_card_status(card, library, sources=local.get('sources', []))
                else:
                    library = card['library']
                    self.record_card_status(card, library)
            fields = self.matching_fields(source, product_library=library)
            fields['allow_pending_wholesale'] = True
            profile = self.profile('matching', 'matching', fields)
            profile.pop('mode')
            matched = self.run('matching', 'prepare', profile, renderer=True)
        if scc := matched.get('summary', {}).get('scc'):
            save(self.root / 'scc-intake.json', scc)
        if card := self.card_status():
            matched['product_card'] = card
        if matched.get('step') != 'exported' or matched['status'] == 'failed':
            return matched
        reviewed = self.review(matched)
        if reviewed['status'] == 'failed':
            return reviewed
        if reviewed.get('operator_submission_accepted'):
            return self.finish_review(reviewed)
        if getattr(self,'initial_history',None):
            result = self.supplement_checkpoint(self.initial_history, CONFIRMED_REVIEW_ROLE)
        else:
            result = self.finish_review(reviewed)
        return {**matched, **result, 'matching_summary': matched.get('summary', {})}

    def review(self, matched=None):
        direct = self.root / '已确认来源.json'
        if direct.is_file():
            source = load(direct)
            pin(source['path'], source['sha256'])
            fields = {'input_file': source['path'], 'operator_workcopy': True, 'allow_missing_ip_column': True}
            return self.run('review', 'prepare', self.profile('review', 'review_return', fields))
        if matched is None:
            require((self.root / 'matching/job.json').is_file(), '请先上传本批日方原件', 'NEED_FILE')
            matched = self.run('matching', 'current')
        if matched['status'] == 'failed':
            return matched
        require(matched.get('step') == 'exported' and len(matched['business_files']) == 1,
                '首表尚未生成，先接续匹配', 'RUN_BUSY')
        fields = {'input_file': matched['business_files'][0], 'operator_workcopy': True}
        if matched.get('summary', {}).get('wholesale_pending'):
            fields['wholesale_pending'] = True
        if matched.get('name_search_source'):
            fields['name_search_source'] = matched['name_search_source']
        return self.run('review', 'prepare', self.profile('review', 'review_return', fields))

    def update_master(self, upload):
        return self.library_command('update-master', {'sources': [
            {'role': 'business_summary', 'path': str(upload), 'sha256': digest(upload)}]})

    def supplement(self, upload, role):
        require(role in SOURCE_ROLES,
                '资料来源角色尚不明确，请根据表头和来源核对', 'INPUT_INVALID')
        ready = None
        if self.batch and (self.root / 'matching/job.json').is_file():
            ready = self.review()
            if ready['status'] == 'failed':
                return ready
            if ready.get('operator_submission_accepted'):
                stored = self.store_review(ready)
                if stored and stored['status'] == 'failed':
                    return self.review_output(ready, library_update=stored, status='partial',
                                              next_action='resume', message='本批回传已保存，补库前将重试保存人工数据。')
        saved = self.library_command('supplement', {'sources': [
            {'role': role, 'path': str(upload), 'sha256': digest(upload)}]})
        if saved['status'] == 'failed':
            return saved
        if ready is None:
            return {**saved, 'message': '已核验资料已入本地库，可供后续操作复用。'}
        library_sha = saved['library']['sha256']
        matching_profile = self.binding('matching', None)
        original_profile = load(load(matching_profile['binding'])['profile']['path'])
        if not ready['revision'] and original_profile.get('product_library', {}).get('sha256') == library_sha:
            return {**self.finish_review(ready), 'library_update': saved['imports']}
        source_id = saved['imports'][0]['source']['source_id']
        reviewed = self.fill_from_library(ready, saved['library'], source_id)
        if 'reviewed_source' not in reviewed:
            return {**reviewed, 'library_update': saved['imports']}
        return {**self.finish_review(reviewed), 'library_imports': saved['imports']}

    def fill_from_library(self, ready, library, source_id):
        reference = Path(ready['reviewed_source']['path'])
        library_sha = library['sha256']
        slot = 'fill-' + hashlib.sha256(f"{ready['reference_sha256']}:{library_sha}:{source_id}".encode()).hexdigest()[:24]
        fields = self.matching_fields(reference, product_library=library)
        layout = load(fields['layout_contract'])
        layout.pop('actual_wholesale_jpy', None)
        layout_file = self.root / (slot + '-layout.json')
        if not layout_file.exists():
            save(layout_file, layout)
        require(load(layout_file) == layout, '补充资料布局配置变化', 'SOURCE_CHANGED')
        fields['layout_contract'] = str(layout_file)
        # Search only this source for the fill, preserving the original matching job and review state.
        fields['sources'] = []
        fields['supplement_source_id'] = source_id
        profile = self.profile(slot, 'matching', fields)
        profile.pop('mode')
        result = self.run(slot, 'prepare', profile, renderer=True)
        if result.get('step') != 'exported' or result['status'] == 'failed':
            return result
        candidate = result['business_files'][0]
        return self.run('review', 'resume', None, '--submitted-file', candidate,
                            '--expected-revision', ready['revision'], '--expected-reference-sha256',
                            ready['reference_sha256'], '--supplemental-sha256', digest(candidate))

    def submit(self, upload, clear_cells):
        folder = self.root / '运营提交原件'
        folder.mkdir(exist_ok=True)
        checksum = digest(upload)
        target = folder / (checksum + '.xlsx')
        preserve(upload,target,checksum)
        upload = target
        ready = self.review()
        if ready['status'] == 'failed':
            return ready
        clear = ['--clear-cells', *clear_cells] if clear_cells else []
        reviewed = self.run('review', 'resume', None, '--submitted-file', upload,
                            '--expected-revision', ready['revision'], '--expected-reference-sha256',
                            ready['reference_sha256'], *clear)
        if reviewed.get('current_revision', reviewed.get('revision')) != reviewed.get('revision'):
            return self.finish_review(ready)
        return self.finish_review(reviewed)

    def supplement_confirmed_review(self, upload, checksum):
        require(self.batch and (self.root / 'review/job.json').is_file(),
                '请先生成本批运营确认表，或从新批次的已确认资料直接出表', 'NEED_FILE')
        ready = self.review()
        if ready['status'] == 'failed':
            return ready
        reviewed = self.run('review', 'resume', None, '--submitted-file', upload,
                            '--expected-revision', ready['revision'], '--expected-reference-sha256',
                            ready['reference_sha256'], '--supplemental-sha256', checksum)
        if reviewed.get('current_revision', reviewed.get('revision')) != reviewed.get('revision'):
            return self.finish_review(ready)
        result = self.finish_review(reviewed)
        if (result.get('result_kind') == 'operator_workcopy' and reviewed.get('supplemental_source')
                and not reviewed.get('operator_submission_accepted')):
            result.update(review_issues=reviewed.get('issues', []),
                          message='已复用同批历史确认字段。请使用当前编辑副本接续运营回传。')
        return result

    def review_output(self, reviewed, **fields):
        return {**reviewed, 'business_files': [reviewed['workcopy']] if reviewed.get('workcopy') else [],
                'result_kind': 'operator_workcopy', 'review_revision': reviewed.get('revision'), **fields}

    def pending_wholesale(self, reviewed, *, library_update=None, retry=False):
        accepted = reviewed.get('operator_submission_accepted')
        scc_file = self.root / 'scc-intake.json'
        if scc_file.is_file():
            scc = load(scc_file)
            pending = {'code': 'SCC_PRICE_BASIS_PENDING', 'category': 'C', 'field': 'SCC 代购明细和出表计价口径'}
            return self.review_output(
                reviewed, status='partial', library_update=library_update,
                next_action='resume' if retry else ('scc_supplement' if accepted else 'submit'),
                issues=[pending], summary={'scc': scc},
                message='可继续核对并补充 SCC 资料。代购组成及可用于出表的计价依据需按实际单据核对。')
        pending = {'code': 'WHOLESALE_SOURCE_REQUIRED', 'category': 'B', 'field': '实际卸价及货单总额'}
        return self.review_output(reviewed, status='partial', library_update=library_update,
                                  next_action='resume' if retry else ('wholesale_source' if accepted else 'submit'),
                                  issues=[*reviewed.get('issues', []), pending],
                                  message=('回传资料已保存。' if accepted else '其他资料可先核对并回传。')
                                          + '实际卸价及货单总额待补，双表计算尚未开始。')

    def wholesale_evidence(self):
        checkpoint = self.root / '卸价来源.json'
        if not checkpoint.is_file():
            return None
        checksum = load(checkpoint)['sha256']
        require(isinstance(checksum, str) and re.fullmatch('[0-9a-f]{64}', checksum),
                '卸价资料摘要无效', 'SOURCE_CHANGED')
        invoice = self.root / '补充来源' / f'{WHOLESALE_ROLE}-{checksum}.xlsx'
        source = self.root / '原始到货.xlsx'
        return {'invoice': {'path': str(invoice), 'sha256': checksum},
                'arrival': {'path': str(source), 'sha256': load(self.root / '原始到货.json')['sha256']}}

    def attach_wholesale(self, upload):
        require(not (self.root / 'scc-intake.json').is_file(),
                'SCC 计价资料应随代购单补传。', 'INPUT_INVALID')
        require(self.batch and (self.root / 'review/job.json').is_file(),
                '先上传本批日方原件并生成运营确认表', 'NEED_FILE')
        reviewed = self.review()
        if reviewed['status'] == 'failed':
            return reviewed
        require(reviewed.get('wholesale_pending'), '本批已有实际卸价，或已从确认资料开始', 'TASK_CONFLICT')
        save(self.root / '卸价来源.json', {'sha256': digest(upload)})
        return self.finish_review(reviewed)

    def delivery_name(self, reviewed, wholesale):
        name = f'delivery-{reviewed["revision"]:03d}'
        return name + '-' + wholesale['invoice']['sha256'][:20] if wholesale else name

    def store_review(self, reviewed):
        if self.config.get('library_home') and not reviewed.get('supplemental_source'):
            return self.library_command('save-review', {'reviewed': reviewed['reviewed_source'],
                                                        'review_db': str(self.root / 'review/candidate.sqlite3')})
        return None

    def finish_review(self, reviewed, *, advance=True):
        if reviewed['status'] == 'failed':
            return reviewed
        wholesale = self.wholesale_evidence() if reviewed.get('wholesale_pending') else None
        if not reviewed.get('operator_submission_accepted'):
            material = {}
            if (self.root / 'matching/job.json').is_file() and not (self.root / '已确认来源.json').is_file():
                reviewed, material = self.first_stage_material(reviewed, advance=advance)
            fields = {'website_material': material} if material else {}
            pictures = {}
            if self.config.get('picture_wheel') and reviewed.get('workcopy'):
                histories = {}
                with closing(sqlite3.connect(self.root/'review/candidate.sqlite3')) as db:
                    for (payload,) in db.execute('SELECT payload FROM review_submissions ORDER BY rowid'):
                        record = json.loads(payload).get('supplemental_source') or {}
                        if record.get('role') == CONFIRMED_REVIEW_ROLE:
                            histories[record['path']] = record['sha256']
                slot = self.root/'图片'/str(reviewed['revision'])
                receipt = slot/'交付.json'
                if receipt.is_file():
                    pictures = load(receipt)
                elif advance:
                    pictures = self.companion_request({'workflow':'operator_pictures',
                        'input_file':reviewed['workcopy'],'output':str(slot),
                        'cache':str(Path(self.config['library_home'])/'verified-pictures'),
                        'sheet':load(self.root/'review/job.json')['sheet'],'history':histories},timeout=450)
                    if pictures.get('status') == 'ready':
                        pictures = self.material_workcopy(reviewed, pictures, material)
                        save(receipt,pictures)
                else:
                    pictures = {'status':'pending'}
                if pictures.get('workcopy'):
                    reviewed = {**reviewed, 'workcopy':pictures['workcopy']}
                fields['pictures'] = pictures
            if pictures and pictures.get('status') not in {'pending', 'ready'}:
                return {**pictures, 'business_files': []}
            if pictures.get('status') == 'pending':
                return self.review_output(reviewed, **fields, status='prepared', business_files=[],
                                          next_action='resume', result_kind='first_stage_in_progress',
                                          message='商品资料已整理，正在生成嵌图确认表。')
            if material and not material.get('query_finished'):
                fields.update(status='partial', message='确认表已可核对并回传，网站材质仍待补查。')
            if reviewed.get('wholesale_pending') and not wholesale:
                pending = self.pending_wholesale(reviewed)
                if 'message' in fields:
                    fields['message'] += ' 双表计算还需要本批实际卸价货单。'
                return {**pending, **fields}
            if wholesale:
                fields.setdefault('message', '卸价货单已保全，运营回传后一起核验并继续计算。')
            return self.review_output(reviewed, next_action='submit', **fields)
        stored = self.store_review(reviewed)
        name = self.delivery_name(reviewed, wholesale)
        if stored and stored['status'] == 'failed':
            # Persist a retry signal before any calculation; current can recover it in a fresh chat.
            save(self.root / '人工资料待入库.json', {'revision': reviewed['revision']})
        else:
            (self.root / '人工资料待入库.json').unlink(missing_ok=True)
        if reviewed.get('wholesale_pending') and not wholesale:
            return self.pending_wholesale(reviewed, library_update=stored,
                                          retry=bool(stored and stored['status'] == 'failed'))
        result = self.deliver(name, reviewed['reviewed_source'], wholesale=wholesale)
        if result.get('error', {}).get('code') in {'WHOLESALE_SOURCE_INVALID', 'WHOLESALE_BATCH_CONFLICT'}:
            return self.review_output(reviewed, status='partial', next_action='wholesale_source',
                                      library_update=stored, error=result['error'],
                                      message='运营回传已保存，请核对实际卸价货单后补传。')
        result['review_revision'] = reviewed['revision']
        result['workcopy'] = reviewed.get('workcopy')
        result['operator_submission_accepted'] = True
        result['library_update'] = stored
        if reviewed.get('issues'):
            result['review_issues'] = reviewed['issues']
            if result['status'] == 'completed':
                result.update(status='partial', result_kind='draft_pending', next_action='submit')
        if stored and stored['status'] == 'failed':
            result.update(status='partial' if result['business_files'] else result['status'], next_action='resume',
                          message='本批回传已保存，商品库尚未写入。接续本批会重试入库。')
        if not result['business_files'] and result.get('workcopy'):
            result['correction_file'] = result['workcopy']
        return result

    def deliver(self, name, source, *, current=False, wholesale=None):
        if current:
            return self.run(name, 'current')
        fields = {**self.config['delivery'], 'renderer': self.config['renderer'],
                  'confirmed_source': source, 'operator_confirmed': True}
        if name == 'delivery-confirmed':
            fields['allow_missing_ip_column'] = True
        if wholesale:
            fields['wholesale_evidence'] = wholesale
        return self.run(name, 'prepare', self.profile(name, 'confirmed_delivery', fields), renderer=True)

    def confirmed(self, upload):
        require(not (self.root / '原始到货.xlsx').exists(), '本批已有日方原件和对应任务，请回传本批运营确认表',
                'TASK_CONFLICT')
        signature = digest(upload)
        checkpoint = self.root / '已确认来源.json'
        source = self.root / '已确认资料.xlsx'
        if checkpoint.exists():
            require(load(checkpoint)['sha256'] == signature, '与本批已登记的确认资料不同', 'TASK_CONFLICT')
        elif source.exists():
            require(digest(source) == signature, '与本批已保全的确认资料不同', 'TASK_CONFLICT')
        preserve(upload, source, signature)
        reference = {'path': str(source), 'sha256': signature}
        if not checkpoint.exists():
            save(checkpoint, reference)
        return self.resume()

    def finish_direct(self, reference, *, current=False):
        result = self.deliver('delivery-confirmed', reference, current=current)
        if result['status'] not in {'partial', 'failed'}:
            return result
        if current and not (self.root / 'review/job.json').is_file():
            return result
        reviewed = self.run('review', 'current') if current else self.review()
        if reviewed['status'] != 'failed':
            result['workcopy'] = reviewed.get('workcopy')
            if not result['business_files']:
                result['correction_file'] = reviewed.get('workcopy')
        return result

    def current(self):
        if (self.root / '补充处理中.json').is_file():
            return {'status': 'prepared', 'business_files': [], 'next_action': 'resume',
                    'message': '本批有补充资料正在处理，可从检查点接续。'}
        direct = self.root / '已确认来源.json'
        if (self.root / 'review/job.json').is_file():
            if not direct.is_file():
                matched = self.run('matching', 'current')
                if matched['status'] == 'failed':
                    return matched
            reviewed = self.run('review', 'current')
            if reviewed['status'] == 'failed':
                return reviewed
            if direct.is_file() and not reviewed.get('operator_submission_accepted'):
                return self.finish_direct(load(direct), current=True)
            wholesale = self.wholesale_evidence() if reviewed.get('wholesale_pending') else None
            if not reviewed.get('operator_submission_accepted'):
                return self.finish_review(reviewed, advance=False)
            if reviewed.get('wholesale_pending') and not wholesale:
                return self.pending_wholesale(reviewed, retry=(self.root / '人工资料待入库.json').is_file())
            name = self.delivery_name(reviewed, wholesale)
            if reviewed.get('operator_submission_accepted') and (self.root / name / 'job.json').is_file():
                result = self.run(name, 'current')
                result.update(review_revision=reviewed['revision'], workcopy=reviewed.get('workcopy'),
                              operator_submission_accepted=True, review_issues=reviewed.get('issues', []))
                if result['status'] == 'prepared':
                    result['next_action'] = 'resume'
                if reviewed.get('issues') and result['status'] == 'completed':
                    result.update(status='partial', result_kind='draft_pending', next_action='submit')
                if (self.root / '人工资料待入库.json').is_file():
                    result['next_action'] = 'resume'
                    result['message'] = '本批人工资料待入库，接续可重试。'
                return result
            return self.review_output(reviewed, next_action='resume')
        if direct.is_file() and (self.root / 'delivery-confirmed/job.json').is_file():
            return self.finish_direct(load(direct), current=True)
        if direct.is_file() or (self.root / '原始到货.xlsx').is_file():
            return {'status': 'prepared', 'business_files': [], 'next_action': 'resume'}
        if (self.root / '表格任务.json').is_file():
            return self.workbook('workbook-current')
        return {'status': 'waiting', 'business_files': [], 'next_action': 'prepare', 'message': '本批尚未保存，等待上传。'}

    def supplement_checkpoint(self, upload, role):
        require(role in SOURCE_ROLES or role in {WHOLESALE_ROLE, CONFIRMED_REVIEW_ROLE, SCC_ROLE},
                '资料来源角色尚不明确，请根据表头和来源核对', 'INPUT_INVALID')
        key = digest(upload)
        folder = self.root / '补充来源'
        folder.mkdir(exist_ok=True)
        copy = folder / (role + '-' + key + '.xlsx')
        preserve(upload, copy, key)
        checkpoint = self.root / '补充处理中.json'
        if checkpoint.is_file():
            existing = load(checkpoint)
            require(existing['sha256'] == key and existing['role'] == role,
                    '本批有一份补充资料待接续，请先处理该来源', 'TASK_CONFLICT')
        else:
            save(checkpoint, {'path': str(copy), 'sha256': key, 'role': role})
        return self.resume_supplement(checkpoint)

    def resume_supplement(self, checkpoint):
        entry = load(checkpoint)
        pin(entry['path'], entry['sha256'])
        try:
            if entry['role'] == WHOLESALE_ROLE:
                result = self.attach_wholesale(Path(entry['path']))
            elif entry['role'] == CONFIRMED_REVIEW_ROLE:
                result = self.supplement_confirmed_review(Path(entry['path']), entry['sha256'])
            elif entry['role'] == SCC_ROLE:
                result = self.supplement_scc(Path(entry['path']))
            else:
                result = self.supplement(Path(entry['path']), entry['role'])
        except Refused as exc:
            if classify({'error': {'code': exc.code, 'message': str(exc)}})['error']['category'] in {'B', 'C'}:
                checkpoint.unlink()
            raise
        error = classify(result).get('error', {})
        stage_pending = result.get('result_kind') == 'first_stage_in_progress'
        if error.get('category') != 'A' and (result.get('next_action') != 'resume' or stage_pending):
            checkpoint.unlink()
        return result

    def resume(self):
        supplement = self.root / '补充处理中.json'
        if supplement.is_file():
            return self.resume_supplement(supplement)
        direct = self.root / '已确认来源.json'
        if direct.is_file():
            if (self.root / 'review/job.json').is_file():
                reviewed = self.review()
                if reviewed.get('operator_submission_accepted'):
                    return self.finish_review(reviewed)
            return self.finish_direct(load(direct))
        source = self.root / '原始到货.xlsx'
        if not source.is_file() and (self.root / '表格任务.json').is_file():
            return self.workbook('resume-workbook')
        require(source.is_file(), '本批尚未保存，请上传日方原件或已确认资料', 'NEED_FILE')
        if (self.root / 'review/job.json').is_file():
            reviewed = self.review()
            if (reviewed['status'] != 'failed' and not reviewed.get('operator_submission_accepted')
                    and (self.root / 'matching/job.json').is_file()
                    and not (self.root / '网站材质阶段.json').is_file()):
                return self.finish_review(reviewed)
            status = self.card_status()
            if reviewed['status'] != 'failed' and status.get('status') == 'local_fallback':
                card = self.refresh_product_card()
                if card['status'] == 'failed':
                    status['reason'] = card['error'].get('reason', 'query_failed')
                    save(self.root / 'product-card-status.json', status)
                else:
                    if card['library']['sha256'] != status['library_sha256']:
                        recovered = self.fill_from_library(reviewed, card['library'], card['source_id'])
                        if recovered['status'] == 'failed' or 'reviewed_source' not in recovered:
                            return recovered
                        reviewed = recovered
                    self.record_card_status(card, card['library'])
            return self.finish_review(reviewed)
        return self.prepare_matching(source)

    def upload_path(self, value):
        require(value, "请提供本机 Excel 附件路径", "NEED_FILE")
        path = Path(value).resolve()
        require(path.is_file(), '附件现在不在此位置，请重新定位或上传', 'NEED_FILE')
        require(not path.with_name('~$' + path.name).exists(), '请保存并关闭 Excel/WPS 后重试同一附件', 'RUN_BUSY')
        require(path.suffix.lower() == '.xlsx', '请提供 XLSX 附件', 'INPUT_INVALID')
        return path

    def saved_batches(self):
        root = Path(self.config['runs']).resolve()
        return sorted(
            p for p in root.glob('*') if BATCH_ID.fullmatch(p.name) and p.resolve() == p
            and any((p / marker).is_file() for marker in ('原始到货.json', '已确认来源.json', '表格任务.json'))
        )

    def workbook(self, action, upload=None, *, options=None):
        if action == 'inspect':
            return self.companion_request({'workflow': 'workbook_task', 'action': action,
                                          'input_file': str(upload), **options})
        if action == 'map-return':
            require((self.root/'review/job.json').is_file(), '请先从本批原件或已确认资料找回行和重量依据', 'NEED_FILE')
            ready = self.review()
            if ready['status'] == 'failed':
                return ready
            checksum = digest(upload)
            folder = self.root / '映射回传' / checksum
            folder.mkdir(parents=True, exist_ok=True)
            source = folder / '运营原件.xlsx'
            preserve(upload, source, checksum)
            with closing(sqlite3.connect((self.root/'review/candidate.sqlite3').as_uri()+'?mode=ro', uri=True)) as db:
                protected = [c for c, in db.execute('SELECT DISTINCT address FROM manual_decisions')]
            target = folder / (uuid.uuid4().hex+'.xlsx')
            mapped = self.companion_request({'workflow': 'workbook_task', 'action': action,
                'input_file': str(source), 'source_sha256': checksum, 'workcopy': ready['workcopy'],
                'protected': protected, 'output': str(target), **options}, timeout=900)
            if mapped.get('status') != 'ready':
                return mapped
            return self.submit(target, [])
        marker = self.root / '表格任务.json'
        if action == 'fill':
            checksum = digest(upload)
            root = self.root / '按需补表'
            preserved = root / '来件' / (checksum + '.xlsx')
            preserved.parent.mkdir(parents=True, exist_ok=True)
            preserve(upload, preserved, checksum)
            library = self.library_command('inspect')
            if library['status'] == 'failed':
                return library
            if not options.get('fields'):
                card = self.refresh_product_card()
                if card.get('library'):
                    library = card
                self.record_card_status(card, library['library'], sources=library.get('sources', []))
            spec = {'input_file': str(preserved), 'source_sha256': checksum, 'library': library['library'], **options}
            key = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:24]
            slot = root / key
            slot.mkdir(parents=True, exist_ok=True)
            save(slot/'任务.json', spec)
            save(marker, {'task': key})
        else:
            require(marker.is_file(), '本批还没有保存的按需补表任务', 'NEED_FILE')
            slot = self.root / '按需补表' / load(marker)['task']
            spec = load(slot/'任务.json')
        state = slot / '字段结果.json'
        if not state.is_file():
            if action == 'workbook-current':
                return {'status': 'prepared', 'next_action': 'resume-workbook', 'business_files': []}
            protected = []
            db = self.root / 'review/candidate.sqlite3'
            if db.is_file():
                with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True)) as conn:
                    protected = [cell for cell, in conn.execute('SELECT DISTINCT address FROM manual_decisions')]
            pin(spec['input_file'], spec['source_sha256'])
            result = self.companion_request({'workflow': 'workbook_task', 'action': 'fill', **spec,
                'review_job': str(self.root/'review/job.json') if db.is_file() else None,
                'output': str(slot), 'protected': protected, 'sources': self.config['matching']['sources']}, timeout=1800)
            if result['status'] == 'failed':
                return result
            save(state, result)
        result = load(state)
        cols, sheet = result['columns'], result['sheet']
        source = result['business_files'][0]
        if (not spec['fields'] or 'image_url' in spec['fields']) and 'image_url' in cols and 'image_url' not in result['summary']['ambiguous_fields']:
            picture_state = slot / '图片结果.json'
            if picture_state.is_file():
                pictures = load(picture_state)
            elif action != 'workbook-current':
                mapping = dict(C='code', E='image_url', F='name', G='specification', H='purchase_price', J='ja',
                               N='category', O='material', Q='yd', R='website_material', AA='ip')
                pictures = self.companion_request({'workflow': 'operator_pictures', 'input_file': source,
                    'sheet': sheet, 'output': str(slot/'图片'), 'history': spec.get('history', {}),
                    'picture_columns': {c: cols[k] for c,k in mapping.items() if k in cols},
                    'item_rows': result['item_rows'],
                    'header_row': result['header_row'], 'cache': str(Path(self.config['library_home'])/'verified-pictures')}, timeout=450)
                if pictures.get('status') == 'ready':
                    save(picture_state, pictures)
            else:
                pictures = {'status': 'pending'}
            result['pictures'] = pictures
            if pictures.get('status') == 'failed':
                return pictures
            if pictures.get('status') != 'ready':
                return {**result, 'status': 'prepared', 'next_action': 'resume-workbook', 'business_files': []}
            source = pictures['workcopy']
        if (not spec['fields'] or 'website_material' in spec['fields']) and 'code' in cols and 'website_material' in cols:
            site = slot / '网站任务.json'
            if not site.is_file() and action != 'workbook-current':
                query = self.material({'action': 'prepare', 'input_file': source, 'sheet': sheet, 'code_column': cols['code']})
                if query['status'] != 'failed':
                    save(site, {'task': query['material_task']})
                else:
                    result['website_material'] = query
            if site.is_file():
                result['website_material'] = self.material_progress(load(site)['task'], start=action != 'workbook-current')
        issued = slot/'核对用'/('资料核对-'+self.batch+'.xlsx')
        issued.parent.mkdir(exist_ok=True)
        # Operators may save changes into the issued file itself.
        if not issued.exists():
            preserve(Path(source), issued, digest(source))
        result.update(business_files=[str(issued)], result_kind='workbook_copy', next_action=None)
        return result

    def preview(self, view, upload):
        folder = Path(self.config['runs']).resolve() / 'previews'
        folder.mkdir(exist_ok=True, parents=True)
        label = {'headers': '确认表表头', 'example': 'SCC确认表示例', 'append': 'SCC补充资料工作表'}[view]
        output = folder / f'{label}-{uuid.uuid4().hex[:8]}.xlsx'
        return self.companion_request({'workflow': 'scc_preview_v1', 'view': view,
                                       'input': str(upload) if upload else None, 'output': str(output)})

    def supplement_scc(self, upload):
        require((self.root / 'scc-intake.json').is_file() and (self.root / 'review/job.json').is_file(),
                '请先生成本批 SCC 确认表。', 'NEED_FILE')
        ready = self.review()
        if ready['status'] == 'failed':
            return ready
        database = (self.root / 'review/candidate.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(database, uri=True)) as db:
            protected = [address for address, in db.execute('SELECT DISTINCT address FROM manual_decisions')]
        checksum = digest(upload)
        with TemporaryDirectory(prefix='scc-return-', dir=self.root) as folder:
            staged = Path(folder) / 'scc-return.xlsx'
            result = self.companion_request({'workflow': 'scc_supplement_v1', 'input': str(upload),
                                             'workcopy': ready['workcopy'], 'output': str(staged),
                                             'batch_id': self.batch, 'protected_cells': protected})
            if result['status'] == 'failed':
                return result
            if result['summary']['updated_cells']:
                accepted = upload.parent / f'scc-return-{checksum}-{ready["revision"]}.xlsx'
                preserve(staged, accepted, digest(staged))
                current = self.submit(accepted, [])
            else:
                current = self.finish_review(ready)
        audit = self.root / f'scc-supplement-{checksum}-{ready["revision"]}.json'
        save(audit, {**result['summary'], 'attachment': str(upload), 'sha256': checksum})
        current.setdefault('summary', {})['scc_supplement'] = result['summary']
        current['issues'] = [*current.get('issues', []), *result.get('issues', [])]
        return current

    def identify(self, upload):
        # Inspect with the same parser used by the pinned business core.
        manifest = load(self.release / 'release-manifest.json')
        payload = self.release / 'payload/source.zip'
        pin(payload, manifest['files']['payload/source.zip']['sha256'])
        sys.path.insert(0, str(payload / 'business-interaction'))
        from rebuild_mvp.review_return import workcopy_tag
        from rebuild_mvp.scc_input import batch_ids as scc_batch_ids, structure as scc_structure
        from rebuild_mvp.xlsxio import ALIASES, HEADERS, WorkbookError, detect_header, read_book

        try:
            book = read_book(upload)
        except (BadZipFile, ValueError, KeyError, SyntaxError) as exc:
            raise Refused('INPUT_INVALID', '无法读取这份 Excel，请检查文件是否完整后重新发送。') from exc
        batches = self.saved_batches()
        result = {'status': 'ready', 'step': 'identified', 'business_files': []}
        first_sheet = book['sheets'][0]['rows'] if book['sheets'] else []
        first = first_sheet[0]['values'] if first_sheet else {}
        tag = next((v for v in first.values() if str(v).startswith('arrival-review:')), '')
        if isinstance(tag, str) and tag.startswith('arrival-review:'):
            match = re.fullmatch(r'arrival-review:[0-9a-f]{64}:([0-9]{1,10})', tag)
            require(match, '这份确认表的批次标识已损坏，请重新获取原确认表。', 'TASK_CONFLICT')
            owners = []
            for batch in batches:
                found = batch / 'review/job.json'
                if found.is_file() and tag == workcopy_tag(load(found), int(match[1])):
                    owners.append(batch.name)
            require(len(owners) == 1, '找不到这份确认表对应的批次，请在原办理电脑找回确认表。', 'TASK_CONFLICT')
            require(self.batch in (None, owners[0]), f'这份确认表属于 {owners[0]}，请核对本次批次。', 'TASK_CONFLICT')
            return {**result, 'batch_id': owners[0], 'next_action': 'submit', 'identification': 'review_marker'}

        for source, route in [('原始到货.json', 'current'), ('已确认来源.json', 'current')]:
            owners = [batch.name for batch in batches if (batch / source).is_file()
                      and load(batch / source)['sha256'] == book['sha256']]
            if owners:
                require(len(owners) == 1 and self.batch in (None, owners[0]),
                        '这份文件已保存在其他批次，请核对所属批次。', 'TASK_CONFLICT')
                return {**result, 'batch_id': owners[0], 'next_action': route, 'identification': 'saved_source'}

        if scc := scc_structure(book):
            batch_id = scc['batch_id']
            require(self.batch in (None, batch_id) and scc_batch_ids([upload.stem]) <= {batch_id},
                    'SCC 文件上的批次号不一致。', 'TASK_CONFLICT')
            established = (Path(self.config['runs']) / batch_id / 'scc-intake.json').is_file()
            return {**result, 'batch_id': batch_id, 'batch_candidates': [batch_id],
                    'next_action': 'supplement' if established else 'prepare',
                    'source_role': SCC_ROLE if established else None, 'identification': 'scc_packing_invoice'}

        headings = []
        clues = [upload.stem]
        for sheet in book['sheets']:
            clues.append(sheet['name'])
            for row in sheet['rows'][:5]:
                if len(row['values']) <= 4:
                    clues.extend(str(value) for value in row['values'].values())
            try:
                header, _ = detect_header(sheet['rows'][:100], ALIASES, {'carton', 'code', 'ja', 'qty'})
                headings.append(next(row['values'] for row in sheet['rows'] if row['row'] == header))
            except WorkbookError:
                continue
        hints = {match.upper() for clue in clues for match in SHIPMENT_ID.findall(clue)}
        if self.batch:
            require(not hints or hints == {self.batch.upper()}, '文件上的批次号与当前批次不一致。', 'TASK_CONFLICT')
        batch_id = self.batch or (next(iter(hints)) if len(hints) == 1 else None)
        result.update(batch_id=batch_id, batch_candidates=sorted(hints))
        if len(headings) != 1:
            return {**result, 'identification': 'source_role_needed'}
        header = headings[0]
        if all(header.get(chr(65 + i)) == label for i, label in enumerate(HEADERS)):
            return {**result, 'identification': 'confirmation_layout'}
        if not batch_id:
            return {**result, 'identification': 'batch_needed'}
        existing = Path(self.config['runs']) / batch_id / '原始到货.json'
        if existing.is_file():
            if {'卸価額', '合計'} <= set(header.values()):
                return {**result, 'next_action': 'supplement', 'source_role': WHOLESALE_ROLE,
                        'identification': 'wholesale_layout'}
            return {**result, 'identification': 'different_source_for_batch'}
        return {**result, 'next_action': 'prepare', 'identification': 'arrival_layout'}


def classify(result):
    error = result.get('error')
    if not error:
        return result
    code, message = error.get('code'), error.get('message', '')
    if code == 'RUN_BUSY' or (code == 'TASK_CONFLICT' and any(
            word in message for word in ('正在编辑', '正在更新', '执行进程'))):
        category = 'A'
    elif code in {'NEED_FILE', 'WHOLESALE_SOURCE_INVALID', 'ONLINE_PRODUCT_CARD_UNAVAILABLE'}:
        category = 'B'
    elif code in {'TASK_CONFLICT', 'INPUT_INVALID', 'FIELD_MAPPING_AMBIGUOUS', 'WHOLESALE_BATCH_CONFLICT'}:
        category = 'C'
    else:
        category = 'D'
    error['category'] = category
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('identify', 'prepare', 'submit', 'current', 'resume', 'confirmed',
                                           'preflight', 'supplement', 'update-master', 'rules', 'material', 'product-card',
                                           'preview', 'material-worker', 'inspect', 'fill', 'workbook-current', 'resume-workbook', 'map-return'))
    parser.add_argument('--batch')
    parser.add_argument('--material-task')
    parser.add_argument('--file')
    parser.add_argument('--summary-file')
    parser.add_argument('--confirmed-history')
    parser.add_argument('--source-role')
    parser.add_argument('--view', choices=('headers', 'example', 'append'))
    parser.add_argument('--sheet')
    parser.add_argument('--header-row', type=int)
    parser.add_argument('--mapping', type=json.loads)
    parser.add_argument('--fields', nargs='+')
    parser.add_argument('--clear-cells', nargs='*', default=[])
    args = parser.parse_args()
    try:
        config_path = os.environ.get('ARRIVAL_MVP_CONFIG')
        require(config_path, '缺少本地运行配置')
        pin(config_path, os.environ.get('ARRIVAL_MVP_CONFIG_SHA256'))
        require(args.action in {'identify', 'inspect', 'current', 'preflight', 'update-master', 'supplement', 'rules', 'product-card', 'preview'} or args.batch,
                '请提供批次号', 'INPUT_INVALID')
        require(args.summary_file is None or args.action == 'preflight', '主表路径参数仅用于预检', 'INPUT_INVALID')
        require(not args.clear_cells or args.action == 'submit', '清空字段只适用于回传', 'INPUT_INVALID')
        batch = Batch(load(config_path), args.batch)
        if args.confirmed_history:
            require(args.action in {'prepare','fill'},'同批历史确认资料请随原件或通过补料入口提供','INPUT_INVALID')
            batch.initial_history = batch.upload_path(args.confirmed_history)
        action = args.action
        if action in {'inspect', 'fill', 'resume-workbook', 'workbook-current', 'map-return'}:
            options = {'sheet': args.sheet, 'header_row': args.header_row, 'mapping': args.mapping, 'fields': args.fields}
            require(not args.mapping or (isinstance(args.mapping, dict) and args.sheet and args.header_row),
                    '请按实际页签及表头行指定列映射', 'INPUT_INVALID')
            if args.confirmed_history:
                options['history'] = {str(batch.initial_history): digest(batch.initial_history)}
            if action == 'inspect':
                result = batch.workbook(action, batch.upload_path(args.file), options=options)
            else:
                batch.root.mkdir(parents=True, exist_ok=True)
                with operator_lock(batch.root):
                    result = batch.workbook(action, batch.upload_path(args.file) if action in {'fill','map-return'} else None,
                                            options=options)
        elif action == 'preflight':
            result = batch.preflight(args.summary_file)
        elif action == 'identify':
            result = batch.identify(batch.upload_path(args.file))
        elif action == 'preview' and args.view == 'example' and args.sheet:
            directory = Path(batch.config['runs']) / 'previews'
            directory.mkdir(parents=True, exist_ok=True)
            result = batch.companion_request({'workflow': 'workbook_task', 'action': 'example',
                'input_file': str(batch.upload_path(args.file)), 'sheet': args.sheet, 'header_row': args.header_row,
                'mapping': args.mapping, 'output': str(directory / ('商品示例-'+uuid.uuid4().hex[:8]+'.xlsx'))})
        elif action == 'preview':
            require(args.view, '请选择表头、示例或原表补列。', 'INPUT_INVALID')
            result = batch.preview(args.view, batch.upload_path(args.file) if args.view != 'headers' else None)
        elif action == 'product-card':
            result = batch.refresh_product_card()
            result['product_card'] = {key: result[key] for key in ('status', 'revision', 'rows') if key in result}
        elif action == 'current':
            if args.batch:
                result = batch.current()
            else:
                candidates = [p.name for p in batch.saved_batches()]
                if len(candidates) == 1:
                    batch = Batch(batch.config, candidates[0])
                    result = batch.current()
                    result['batch_id'] = batch.batch
                else:
                    result = {'status': 'waiting', 'batch_candidates': candidates, 'business_files': []}
        elif action == 'rules':
            require(args.file and Path(args.file).is_file(), '请提供本动作的规则范围 JSON', 'NEED_FILE')
            result = batch.rules(Path(args.file).resolve())
        elif action == 'material-worker':
            result = batch.material_worker(args.material_task or '')
        elif action == 'material':
            require(args.file and Path(args.file).is_file(), '请提供材质任务资料', 'NEED_FILE')
            batch.root.mkdir(parents=True, exist_ok=True)
            with operator_lock(batch.root):
                result = batch.material(load(Path(args.file)))
        elif action == 'update-master':
            result = batch.update_master(batch.upload_path(args.file))
        else:
            upload = None if action == 'resume' else batch.upload_path(args.file)
            batch.root.mkdir(parents=True, exist_ok=True)
            with operator_lock(batch.root):
                if action == 'resume':
                    result = batch.resume()
                elif action == 'submit':
                    result = batch.submit(upload, args.clear_cells)
                elif action == 'supplement':
                    result = batch.supplement_checkpoint(upload, args.source_role)
                else:
                    result = getattr(batch, action)(upload)
        if (action in {'submit', 'current', 'resume', 'supplement'} and batch.batch
                and 'website_material' not in result and (batch.root / '网站补查任务.json').is_file()):
            task = load(batch.root / '网站补查任务.json')['material_task']
            result['website_material'] = batch.material_progress(task, start=action != 'current')
        result.setdefault('batch_id', args.batch)
        if batch.batch and (source_status := batch.card_status()):
            result['product_card'] = source_status
        if result.get('schema') == 'arrival-confirmed-delivery/1' and len(result.get('business_files', [])) == 2:
            files = result['business_files']
            result['deliverables'] = {'internal_arrival': files[0], 'customs_draft': files[1]}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        code = getattr(exc, 'code', 'RUN_BUSY' if isinstance(exc, (PermissionError, subprocess.TimeoutExpired)) else 'CONFIG_INVALID')
        result = {'status': 'failed', 'business_files': [], 'batch_id': args.batch,
                  'error': {'code': code, 'message': str(exc)}}
    print(json.dumps(classify(result), ensure_ascii=False))
    return int(result['status'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
