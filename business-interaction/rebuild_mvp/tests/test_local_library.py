from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook
from name_search_fixture import create, edit
from rebuild_mvp import local_library as library
from rebuild_mvp import online_product_card as online
from rebuild_mvp import name_search
from rebuild_mvp.matching import match_batch
from rebuild_mvp.sources import collect_sources
from rebuild_mvp.service import handle, load_json
from rebuild_mvp.xlsxio import extract_batch, read_book


def workbook(path, rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    return path


class LocalLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        base = self.root / 'base.sqlite3'
        with closing(sqlite3.connect(base)) as db,db:
            db.executescript('''
              CREATE TABLE catalogue_entries(entry_id TEXT);
              CREATE TABLE source_workbook_observations(source_row INTEGER);
              CREATE TABLE governance_confirmations(
                 confirmation_id TEXT PRIMARY KEY, entity_key_json TEXT, field_name TEXT, value_json TEXT,
                 evidence_json TEXT, confirmed_by TEXT, confirmed_at_utc TEXT,status TEXT);
            ''')
            db.execute("INSERT INTO catalogue_entries VALUES ('retained')")
        self.base = {'path': str(base), 'sha256': library.digest(base)}
        self.home = self.root / 'library'
        self.master = workbook(self.root/'master.xlsx',
            [['JAN','商品名称','规格','YD','日文名称'],['4573643350208','商品甲','Allen','YD1','日本商品 Allen']])
        self.main = {'path':str(self.master),'role':'business_summary'}
        self.request = create(self.root,japanese='日本商品 Allen',jan='4573643350208',
            purchases=[['商品甲','Allen','A4573643350208','YD1','https://example.invalid/only.png',
                        '35','CNY','包','有效','日本商品 Allen','每包','4573643350208']])
        self.purchase = self.request['sources'][0]

    def stage(self):
        result = library.build(self.base,[self.main,self.purchase],self.home/'snapshots/one.sqlite3')
        self.assertFalse((self.home/'active.json').exists())
        self.assertEqual(result['statistics']['rows_by_role'],{'business_summary':1,'purchase_list':1})
        return result

    def test_online_card_refresh_replaces_only_its_own_source_and_reuses_revision(self):
        seed = workbook(self.root/'seed.xlsx', [['YD编码', '材质'], ['YD1', '纸']])
        manual = workbook(self.root/'manual.xlsx', [['YD编码', '材质'], ['YD2', '钢']])
        previous = library.build(self.base, [self.main, {'role': 'product_card', 'path': str(seed)},
                                             {'role': 'product_card', 'path': str(manual)}],
                                 self.home/'snapshots/previous.sqlite3')
        before = library.activate(self.home, previous)
        downloaded = [{'name': '产品卡明细', 'data': [['YD编码', '材质'], ['YD1', '棉']]}]
        with patch.object(online, 'SEED_SHA', library.digest(seed)), patch.object(online.shutil, 'which', return_value='lark-cli'), \
             patch.object(online, 'call', return_value={'revision': 143}), \
             patch.object(online, 'download', return_value=downloaded) as download:
            first = online.refresh(self.home)
            second = online.refresh(self.home)
        self.assertEqual((first['status'], first['revision'], second['status']), ('saved', 143, 'unchanged'))
        self.assertEqual(second['library'], first['library'])
        self.assertEqual(second['source_id'], first['source_id'])
        self.assertEqual(download.call_count, 1)
        active_cards = [item for item in library.read_sources(first['library']) if item['role'] == 'product_card']
        self.assertEqual({item['source_file'] for item in active_cards}, {'manual.xlsx', 'feishu-product-card-r143.json'})
        self.assertEqual(library.digest(before['path']), before['sha256'])
        with patch.object(online.shutil,'which',return_value=None):
            offline = online.handle({'library_home': str(self.home)})
        self.assertEqual(offline['error']['code'], 'ONLINE_PRODUCT_CARD_UNAVAILABLE')
        self.assertEqual(library.pointer(self.home), first['library'])

    @unittest.skipUnless(os.name == 'nt', 'Windows launcher formats')
    def test_cli_uses_exe_then_cmd_and_executes_a_cmd_path_with_spaces(self):
        cli_directory = self.root / '飞书 命令 & 路径'
        cli_directory.mkdir()
        wrapper = cli_directory / 'lark-cli.cmd'
        wrapper.write_text(
            '@echo off\nif not "%~1 %~2"=="sheets +workbook-info" exit /b 9\n'
            'echo {"ok":true,"data":{"revision":123}}\n',
            encoding='ascii',
        )
        with patch.object(online.shutil, 'which', side_effect=[None, str(wrapper)]) as which:
            self.assertEqual(online.call(online.find_cli(), '+workbook-info'), {'revision': 123})
        self.assertEqual([call.args[0] for call in which.call_args_list], ['lark-cli.exe', 'lark-cli.cmd'])
        with patch.object(online.shutil, 'which', return_value=str(cli_directory / 'lark-cli.exe')) as which:
            self.assertEqual(Path(online.find_cli()).suffix, '.exe')
            which.assert_called_once_with('lark-cli.exe')

    def test_sqlite_matches_after_workbooks_are_unavailable(self):
        result = self.stage()
        ref = library.activate(self.home,result)
        self.assertEqual(library.digest(self.base['path']),self.base['sha256'])
        self.master.unlink()
        Path(self.purchase['path']).unlink()
        batch=extract_batch(self.request['input_file'])
        collected=collect_sources([],batch,library=ref)
        initial=match_batch(batch,collected,defer_name_candidates=True)
        pool=name_search.collect({'sources':[],'product_library':ref})
        row=name_search.apply(initial,pool)[0]
        self.assertEqual(row['values']['yd'],'YD1')
        self.assertEqual(row['values']['image_url'],'https://example.invalid/only.png')
        self.assertEqual(row['raw']['code'],'4573643350208')
        self.assertEqual(library.digest(ref['path']),ref['sha256'])

    def test_first_pass_audit_and_compressed_evidence_survive_review(self):
        daily = workbook(self.root / 'daily.xlsx', [['4573643350208', '纸']])
        initial = library.build(
            self.base, [self.main, self.purchase, {'role': 'daily_material', 'path': str(daily)}],
            self.home / 'snapshots' / 'audit.sqlite3')
        ref = library.activate(self.home, initial)
        request = {**self.request, 'sources': [], 'product_library': ref}
        matched = handle(request)
        self.assertEqual(matched['step'], 'exported', matched)
        root = Path(request['output'])
        audit = load_json(root / 'source-audit.json')
        self.assertEqual({s['role'] for s in audit['sources']}, {'business_summary', 'purchase_list', 'daily_material'})
        self.assertEqual({s['role'] for s in audit['name_search']['sources']}, {'business_summary', 'purchase_list'})
        daily_pass = next(scan for scan in audit['audit']['source_counts'] if scan['role'] == 'daily_material')
        self.assertEqual((daily_pass['pass'], daily_pass['new_kept']), (1, 1))
        rows = load_json(root / 'field-evidence.json.gz')['rows']
        self.assertEqual(rows[0]['evidence']['material_reference'][0]['role'], 'daily_material')
        name_ref = matched['name_search_source']
        self.assertTrue(name_ref['path'].endswith('.json.gz'))
        output = Path(matched['business_files'][0])
        review_root = str(self.root / 'review')
        ready = handle({'action': 'prepare', 'mode': 'review_return', 'batch_id': 'R2', 'output': review_root,
                        'input_file': str(output), 'name_search_source': name_ref})
        saved = handle({'action': 'resume', 'mode': 'review_return', 'task_root': review_root,
                        'submitted_file': str(edit(output, 'F2', '人工名称')),
                        'expected_revision': ready['revision'], 'expected_reference_sha256': ready['reference_sha256']})
        self.assertEqual(saved['status'], 'saved', saved)
        self.assertTrue(saved['name_search_source']['path'].endswith('.json.gz'))
        saved_map = load_json(saved['name_search_source']['path'])
        self.assertEqual(saved_map['parent'], name_ref)
        self.assertEqual(saved_map['rows'][0]['fields']['name']['value'], '人工名称')
        Path(name_ref['path']).write_bytes(b'drift')
        current = handle({'action': 'current', 'task_root': request['output']})
        self.assertEqual(current['error']['code'], 'SOURCE_CHANGED')

    def test_incremental_workcopy_fill_keeps_older_operator_edit_and_reuses_library(self):
        from rebuild_mvp.review_return import overlay
        active = library.activate(self.home, self.stage())
        request = {**self.request, 'sources': [], 'product_library': active}
        matched = handle(request)
        self.assertEqual(matched['step'], 'exported', matched)
        review_root = self.root / 'review'
        ready = handle({'action': 'prepare', 'mode': 'review_return', 'batch_id': request['batch_id'],
                        'output': str(review_root), 'input_file': matched['business_files'][0],
                        'name_search_source': matched['name_search_source'], 'operator_workcopy': True})
        daily = workbook(self.root / 'new-daily.xlsx', [['4573643350208', '纸']])
        saved = library.update(self.home, [{'role': 'daily_material', 'path': str(daily)}])
        source_id = saved['imports'][0]['source']['source_id']
        fill_root = self.root / ('fill-' + 'a'*24)
        candidate = handle({**request, 'input_file': ready['reviewed_source']['path'], 'output': str(fill_root),
                            'product_library': saved['library'], 'supplement_source_id': source_id})
        self.assertEqual(candidate['step'], 'exported', candidate)
        audit = load_json(fill_root / 'source-audit.json')
        self.assertEqual([source['source_id'] for source in audit['sources']], [source_id])
        file = candidate['business_files'][0]
        filled = handle({'action': 'resume', 'task_root': str(review_root), 'submitted_file': file,
                         'expected_revision': ready['revision'], 'expected_reference_sha256': ready['reference_sha256'],
                         'supplemental_sha256': library.digest(file)})
        self.assertEqual((filled['status'], filled['accepted_cells']), ('ready', 1), filled)
        self.assertFalse(filled['operator_submission_accepted'])
        self.assertEqual(read_book(filled['workcopy'])['sheets'][0]['rows'][1]['values']['S'], '纸')
        old_returned = self.root / 'renamed-old-copy.xlsx'
        overlay(ready['workcopy'], old_returned, 'invoice (計算)', {'F2': '人工修正名称'})
        reviewed = handle({'action': 'resume', 'task_root': str(review_root), 'submitted_file': str(old_returned),
                           'expected_revision': filled['revision'], 'expected_reference_sha256': filled['reference_sha256']})
        self.assertEqual(reviewed['status'], 'saved', reviewed)
        values = read_book(reviewed['reviewed_source']['path'])['sheets'][0]['rows'][1]['values']
        self.assertEqual((values['F'], values['S']), ('人工修正名称', '纸'))
        later = handle({**request, 'output': str(self.root / 'later'), 'batch_id': 'LATER', 'product_library': saved['library']})
        self.assertEqual(later['step'], 'exported', later)
        self.assertEqual(read_book(later['business_files'][0])['sheets'][0]['rows'][1]['values']['S'], '纸')

    def test_name_completion_rechecks_product_card_reference(self):
        request = create(self.root, japanese='新核验商品 Allen24', jan='', purchases=[
            ['新核验商品', 'Allen', 'SKU-EXPLICIT', 'YD2', '', '35', 'CNY', '包', '有效', '', '每包', '']])
        card = workbook(self.root / 'card.xlsx', [['产品名称', 'YD', '材质'], ['新核验商品', 'YD2', 'ABS、纸']])
        initial = library.build(self.base, [self.main, request['sources'][0],
                                             {'role': 'product_card', 'path': str(card)}],
                                self.home / 'snapshots' / 'card.sqlite3')
        ref = library.activate(self.home, initial)
        matched = handle({**request, 'sources': [], 'product_library': ref})
        self.assertEqual(matched['step'], 'exported', matched)
        self.assertEqual(matched['summary']['material_reference_final_yd_rows'], 1)
        values = read_book(matched['business_files'][0])['sheets'][0]['rows'][1]['values']
        self.assertEqual((values['Q'], values['S']), ('YD2', 'ABS、纸'))
        self.assertTrue(all(not values.get(col) for col in 'NORTUVWX'))
        source = load_json(matched['name_search_source']['path'])['rows'][0]['fields']['material_reference']['evidence'][0]
        self.assertEqual(source['scope']['adoption_scope'], 'yd_collection_reference')
        self.assertEqual(source['column'], 'C')

    def test_master_increment_keeps_previous_snapshot_and_reuses_unchanged_rows(self):
        old=library.activate(self.home,self.stage())
        new=workbook(self.root/'new-master.xlsx',
           [['JAN','商品名称','规格','YD','日文名称'],['4573643350208','商品甲','Allen','YD1','日本商品 Allen'],
            ['1234567890123','商品乙','Ryu','YD2','別商品 Ryu']])
        source={'role':'business_summary','path':str(new)}
        result=library.update(self.home,[source],replace_master=True)
        self.assertEqual(result['imports'][0]['new_values'],1)
        self.assertEqual(library.digest(old['path']),old['sha256'])
        again=library.update(self.home,[source],replace_master=True)
        self.assertEqual(again['library'],result['library'])

    def test_duplicate_import_and_role_conflict(self):
        old=library.activate(self.home,self.stage())
        result=library.update(self.home,[self.purchase])
        self.assertEqual(result['imports'][0]['status'],'unchanged')
        self.assertEqual(result['library'],old)
        with self.assertRaisesRegex(ValueError,'更新主表'):
            library.update(self.home,[{'path':self.purchase['path'],'role':'business_summary'}])
        self.assertEqual(library.pointer(self.home),old)

    def test_manual_review_reuses_exact_identity_only(self):
        from rebuild_mvp.ip_fields import row_ip
        from rebuild_mvp.review_return import overlay

        library.activate(self.home,self.stage())
        review=self.root/'review'
        review.mkdir()
        original=workbook(review/'confirmed.xlsx',[
            ['箱号','','JAN','','','名称','规格','','','日文'],
            ['箱1','','4573643350208','','','人工中文名','Allen','','','日本商品 Allen']])
        wb=review/'saved.xlsx'
        overlay(original,wb,'Sheet',{'AA1':'IP','AA2':'已核作品'})
        sha=library.digest(wb)
        session=review/'candidate.sqlite3'
        with closing(sqlite3.connect(session)) as db,db:
            db.executescript('CREATE TABLE review_state(id INTEGER,revision INTEGER,path TEXT,sha TEXT);'
                             'CREATE TABLE manual_decisions(revision INTEGER,address TEXT,value TEXT,evidence TEXT);')
            db.execute('INSERT INTO review_state VALUES (1,1,?,?)',(str(wb),sha))
            db.execute("INSERT INTO manual_decisions VALUES(1,'F2','人工中文名','{}')")
            db.execute("INSERT INTO manual_decisions VALUES(1,'AA2','已核作品','{}')")
        info={'reviewed':{'path':str(wb),'sha256':sha},'review_db':str(session)}
        result=library.save_review(self.home,info)
        self.assertEqual(result['saved'],2)
        self.assertEqual(library.save_review(self.home,info)['status'],'unchanged')
        rows=[{'raw':{'code':'4573643350208','ja':ja},'values':{},'evidence':{},'issues':[]}
              for ja in ('日本商品 Allen','日本商品 Ryu')]
        library.apply_confirmations(result['library'],rows)
        self.assertEqual(rows[0]['values']['name'],'人工中文名')
        self.assertFalse(rows[1]['values'])
        existing={'raw':rows[0]['raw'],'values':{'name':'保留本批值'},'issues':[],'evidence':{}}
        library.apply_confirmations(result['library'],[existing])
        self.assertEqual(existing['values']['name'],'保留本批值')
        self.assertEqual(existing['issues'][0]['code'],'LIBRARY_CONFIRMATION_CONFLICT')
        matching = {'raw': rows[0]['raw'], 'values': {'specification': 'Allen'}, 'issues': [], 'evidence': {}}
        mismatch = {'raw': rows[0]['raw'], 'values': {'specification': 'Ryu'}, 'issues': [], 'evidence': {}}
        library.apply_confirmations(result['library'],[matching, mismatch])
        self.assertEqual(row_ip(matching['values'], matching['raw']['ja'], matching['issues']), '已核作品')
        self.assertNotIn('ip', mismatch['values'])
        later = handle({**self.request, 'sources': [], 'output': str(self.root/'ip-later'),
                        'batch_id': 'IP-LATER', 'product_library': result['library']})
        self.assertEqual(later['step'], 'exported', later)
        self.assertEqual(read_book(later['business_files'][0])['sheets'][0]['rows'][1]['values']['AA'], '已核作品')

        cleared=review/'cleared.xlsx'
        overlay(wb, cleared, 'Sheet', {'AA2': ''})
        cleared_sha=library.digest(cleared)
        with closing(sqlite3.connect(session)) as db,db:
            db.execute('UPDATE review_state SET revision=2,path=?,sha=?',(str(cleared),cleared_sha))
            db.execute("INSERT INTO manual_decisions VALUES(2,'AA2','','{}')")
        saved_clear=library.save_review(self.home,{'reviewed':{'path':str(cleared),'sha256':cleared_sha},
                                                    'review_db':str(session)})
        self.assertEqual(saved_clear['saved'], 1)
        conflict={'raw': rows[0]['raw'], 'values': {'name': '刀剑乱舞 手办', 'specification': 'Allen'},
                  'issues': [], 'evidence': {}}
        library.apply_confirmations(saved_clear['library'], [conflict])
        self.assertIn('ip', {item['field'] for item in conflict['issues']})
        self.assertEqual(row_ip(conflict['values'], conflict['raw']['ja'], conflict['issues']), '')
