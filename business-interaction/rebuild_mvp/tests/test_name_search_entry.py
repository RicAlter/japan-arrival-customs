"""Full matching entry and preserved consumer behavior on synthetic local data."""
import json,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from name_search_fixture import create,edit
from rebuild_mvp.service import handle,load_json,digest
from rebuild_mvp.xlsxio import read_book
from rebuild_mvp import name_search_runtime as RT

class Entry(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='arrival-name-entry-');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def start(self,**kw):
        self.req=create(self.root,**kw);self.before={p:digest(p)for p in map(Path,[self.req['input_file'],self.req['sources'][0]['path']])}
        r=handle(self.req);self.assertNotEqual(r['status'],'failed',r)
        self.assertEqual({p:digest(p)for p in self.before},self.before)
        return r
    def test_raw_missing_jan_to_first_business_table(self):
        r=self.start();row=read_book(r['business_files'][0])['sheets'][0]['rows'][1]
        self.assertEqual(row['values'].get('C',''),'');self.assertEqual(row['values']['Q'],'YD1')
        self.assertEqual(row['values']['H'],'35元');self.assertEqual(row['values']['E'],'https://example.com/a.png')
        self.assertEqual(row['values']['J'],'商品 朱雀野Allen24')
        ev=load_json(r['name_search_source']['path']);self.assertEqual(ev['rows'][0]['fields']['sku']['value'],'SKU1')
        self.assertEqual(ev['rows'][0]['output_row'],2)
    def test_original_formula_cache_and_weight_preserved(self):
        r=self.start();out=Path(r['business_files'][0]);source=Path(self.req['input_file'])
        row=read_book(out)['sheets'][0]['rows'][1]
        self.assertEqual(row['values']['K'],'2');self.assertEqual(row['values']['M'],'200')
        self.assertEqual(row['formulas']['M'],'K2*L2')
        with zipfile.ZipFile(source)as a,zipfile.ZipFile(out)as b:self.assertEqual(a.read('xl/worksheets/sheet2.xml'),b.read('xl/worksheets/sheet2.xml'))
    def test_unified_entry_defers_old_candidate_scan_without_policy_override(self):
        with patch('rebuild_mvp.japanese_search.attach_search_candidates',side_effect=AssertionError('old duplicate scan')):
            r=self.start()
        self.assertEqual(r['name_search_source']['schema'],'arrival-name-search-evidence/1')
    def test_current_resume_idempotent(self):
        r=self.start()
        self.assertEqual(r,handle({'action':'current','task_root':self.req['output']}))
        self.assertEqual(r,handle({'action':'resume','task_root':self.req['output']}))
    def test_query_response_is_only_retrieval_and_publishes_new_revision(self):
        r=self.start(japanese='日本語 アレン')
        q=r['requests'][0];response={k:q[k]for k in ['request_id','row_id','original_japanese']}
        response.update(query_zh='商品',source='fixture model translation, query only')
        old=Path(r['business_files'][0]);oldhash=digest(old)
        args={'action':'resume','task_root':self.req['output'],'responses':[response]}
        updated=handle(args);self.assertNotEqual(updated['status'],'failed',updated)
        self.assertEqual(digest(old),oldhash);self.assertNotEqual(updated['business_files'],r['business_files'])
        self.assertFalse(updated['requests']);ev=load_json(updated['name_search_source']['path'])
        self.assertEqual(ev['rows'][0]['fields']['yd']['state'],'missing')
        self.assertTrue(ev['rows'][0]['candidate_records'])
        self.assertEqual(updated,handle(args))
    def test_bad_query_does_not_publish(self):
        r=self.start(japanese='日本語 アレン');before=list((self.root/'run').glob('*.xlsx'))
        q=r['requests'][0];response={k:q[k]for k in ['request_id','row_id','original_japanese']}
        response.update(query_zh='商品',source='fixture',purchase_price='35')
        out=handle({'action':'resume','task_root':self.req['output'],'responses':[response]})
        self.assertEqual(out['error']['code'],'INPUT_INVALID');self.assertEqual(list((self.root/'run').glob('*.xlsx')),before)
    def test_source_sha_drift_refused(self):
        r=self.start();source=Path(self.req['sources'][0]['path']);source.write_bytes(source.read_bytes()+b'drift')
        out=handle({'action':'resume','task_root':self.req['output']});self.assertEqual(out['error']['code'],'SOURCE_CHANGED')
    def test_evidence_tamper_refused(self):
        r=self.start();Path(r['name_search_source']['path']).write_text('{}')
        out=handle({'action':'current','task_root':self.req['output']});self.assertEqual(out['error']['code'],'SOURCE_CHANGED')
    def test_after_publish_interruption_recovers_receipt_without_duplicate(self):
        req=create(self.root)
        real=RT.save_json
        def interrupted(path,value):
            if Path(path).name.startswith('name-search-evidence-'):raise RuntimeError('interrupt after Excel publication')
            return real(path,value)
        with patch.object(RT,'save_json',side_effect=interrupted):
            out=handle(req);self.assertEqual(out['status'],'failed')
        files=list((self.root/'run').glob('*基础资料*.xlsx'));self.assertEqual(len(files),1)
        saved=digest(files[0]);out=handle({'action':'resume','task_root':req['output']})
        self.assertNotEqual(out['status'],'failed',out);self.assertEqual(digest(files[0]),saved)
        self.assertEqual(len(list((self.root/'run').glob('*基础资料*.xlsx'))),1)
    def test_r2_accepts_empty_jan_only_via_pinned_row_map(self):
        r=self.start()
        req={'action':'prepare','mode':'review_return','batch_id':'R2','input_file':r['business_files'][0],'output':str(self.root/'r2'),'name_search_source':r['name_search_source']}
        first=handle(req);self.assertNotEqual(first['status'],'failed',first)
        submitted=edit(Path(first['business_files'][0]),'F2','人工更正名')
        self.assertEqual(read_book(first['business_files'][0])['sheets'][0]['rows'][0]['values']['AA'],'IP')
        from rebuild_mvp.review_return import overlay
        edited=self.root/'review-with-ip.xlsx'
        overlay(submitted,edited,'invoice (計算)',{'AA2':'刀剑乱舞'})
        submitted=edited
        saved=handle({'action':'resume','mode':'review_return','task_root':str(self.root/'r2'),'submitted_file':str(submitted),'expected_revision':first['revision'],'expected_reference_sha256':first['reference_sha256']})
        self.assertEqual(saved['accepted_cells'],2,saved)
        self.assertEqual(read_book(saved['business_files'][0])['sheets'][0]['rows'][1]['values']['AA'],'刀剑乱舞')
        ev=load_json(saved['name_search_source']['path']);self.assertEqual(ev['rows'][0]['status'],'needs_recheck')
        self.assertEqual(ev['rows'][0]['fields']['sku']['state'],'needs_recheck')
        current=handle({'action':'current','mode':'review_return','task_root':str(self.root/'r2')})
        self.assertEqual(current['name_search_source'],saved['name_search_source'])
    def test_picture_stage_retains_empty_jan_row_without_download(self):
        r=self.start()
        out=handle({'action':'prepare','mode':'enrich_review','batch_id':'PIC','input_file':r['business_files'][0],
             'output':str(self.root/'pic'),'materials':False,'pictures':True,'picture_mode':'links','allow_online':False,
             'name_search_source':r['name_search_source']})
        self.assertNotEqual(out['status'],'failed',out);self.assertEqual(out['summary']['product_rows'],1)
        self.assertEqual(out['summary']['picture_link_rows'],1)
    def test_original_images_and_drawing_bytes_preserved(self):
        r=self.start(with_image=True);out=Path(r['business_files'][0])
        with zipfile.ZipFile(self.req['input_file'])as a,zipfile.ZipFile(out)as b:
            for name in a.namelist():
                if name.startswith(('xl/media/','xl/drawings/')):self.assertEqual(a.read(name),b.read(name),name)
        self.assertEqual(load_json(Path(self.req['output'])/'job.json')['export']['images'],1)
        from rebuild_mvp.purchase_images import image_rows
        self.assertEqual(image_rows(out,'invoice (計算)'),{2})
    def test_task_config_drift_refused(self):
        r=self.start();path=Path(self.req['output'])/'job.json';job=load_json(path);job['config']['batch_id']='tampered';path.write_text(json.dumps(job),encoding='utf-8')
        result=handle({'action':'resume','task_root':self.req['output']});self.assertEqual(result['error']['code'],'SOURCE_CHANGED')
    def test_revised_name_blocks_old_picture_even_with_url_text(self):
        r=self.start();req={'action':'prepare','mode':'review_return','batch_id':'R2','input_file':r['business_files'][0],'output':str(self.root/'r2'),'name_search_source':r['name_search_source']}
        first=handle(req);submitted=edit(Path(first['business_files'][0]),'F2','人工更正名')
        saved=handle({'action':'resume','mode':'review_return','task_root':str(self.root/'r2'),'submitted_file':str(submitted),'expected_revision':first['revision'],'expected_reference_sha256':first['reference_sha256']})
        out=handle({'action':'prepare','mode':'enrich_review','batch_id':'PIC','input_file':saved['business_files'][0],'output':str(self.root/'pic'),'materials':False,'pictures':True,'picture_mode':'links','allow_online':False,'name_search_source':saved['name_search_source']})
        self.assertNotEqual(out['status'],'failed',out);self.assertEqual(out['summary']['product_rows'],1);self.assertEqual(out['summary']['picture_link_rows'],0)
    def test_rehashed_incomplete_row_map_still_refused(self):
        r=self.start();path=Path(r['name_search_source']['path']);ev=load_json(path);ev['rows'][0]['protected']={};path.write_text(json.dumps(ev),encoding='utf-8')
        ref={**r['name_search_source'],'sha256':digest(path)}
        out=handle({'action':'prepare','mode':'review_return','batch_id':'R2','input_file':r['business_files'][0],'output':str(self.root/'r2'),'name_search_source':ref})
        self.assertEqual(out['error']['code'],'CONFIG_INVALID')
    def test_rehashed_header_row_map_cannot_authorize_auxiliary(self):
        r=self.start();path=Path(r['name_search_source']['path']);ev=load_json(path);ev['rows'][0]['output_row']=1;path.write_text(json.dumps(ev),encoding='utf-8')
        ref={**r['name_search_source'],'sha256':digest(path)}
        out=handle({'action':'prepare','mode':'review_return','batch_id':'R2','input_file':r['business_files'][0],'output':str(self.root/'r2'),'name_search_source':ref})
        self.assertEqual(out['error']['code'],'CONFIG_INVALID')
    def test_native_24_ip_added_manual_zero_error_formula_and_zip_parts_preserved(self):
        from openpyxl import Workbook
        from rebuild_mvp.xlsxio import HEADERS
        req=create(self.root);book=Workbook();s=book.active;s.title='invoice (計算)';s.append(HEADERS)
        s.append(['箱1','JP','','','人工图片备注','人工名称','人工规格','0','=1/0','商品 朱雀野Allen24',2,100,200,'','人工O','','YDMAN'])
        w=book.create_sheet('重さとサイズ');w.append(['原箱重',12.5]);book.save(req['input_file'])
        before=Path(req['input_file']).read_bytes();out=handle(req);self.assertNotEqual(out['status'],'failed',out)
        target=out['business_files'][0];row=read_book(target)['sheets'][0]['rows'][1]
        self.assertEqual(row['values']['H'],'0');self.assertEqual(row['formulas']['I'],'1/0');self.assertEqual(row['values']['E'],'人工图片备注')
        self.assertEqual(row['values']['F'],'人工名称');self.assertEqual(row['values']['O'],'人工O')
        self.assertEqual(read_book(target)['sheets'][0]['rows'][0]['values']['AA'],'IP')
        with zipfile.ZipFile(req['input_file'])as a,zipfile.ZipFile(target)as b:
            for name in a.namelist():
                if name!='xl/worksheets/sheet1.xml':self.assertEqual(a.read(name),b.read(name),name)
        self.assertEqual(before,Path(req['input_file']).read_bytes())
    def test_changed_output_binding_refused(self):
        r=self.start();out=Path(r['business_files'][0]);out.write_bytes(out.read_bytes()+b'changed')
        bad=handle({'action':'prepare','mode':'review_return','batch_id':'R2','input_file':str(out),'output':str(self.root/'r2'),'name_search_source':r['name_search_source']})
        self.assertEqual(bad['error']['code'],'SOURCE_CHANGED')

    def test_native_review_fills_only_explicit_material_and_packaging_reference(self):
        from openpyxl import Workbook
        from rebuild_mvp.xlsxio import HEADERS

        jan = '4573643350208'
        request = create(self.root, jan=jan, japanese='日本商品 Allen')
        native = Workbook()
        native.active.title = 'invoice (計算)'
        native.active.append(HEADERS)
        native.active.append(['箱1', 'JP', jan, '', '', '', 'Allen', '', '', '日本商品 Allen',
                              2, 100, 200, '', '人工O', '', '', '', '', '', '', ''])
        native.create_sheet('重さとサイズ').append(['原箱重', 12.5])
        native.save(request['input_file'])
        completed = Workbook()
        completed.active.append(['JAN', '日文名称', '材质', '网站查找材质', '盒规原文参考'])
        completed.active.append([jan, '日本商品 Allen', '历史O', '原网站记录', '每盒10包'])
        completed.active.append([jan, '日本商品 Ryu', '其他规格', '其他规格', '每盒20包'])
        reference = self.root / 'completed.xlsx'
        completed.save(reference)
        request['sources'].append({'role': 'completed_reference', 'path': str(reference)})
        matched = handle(request)
        self.assertEqual(matched['step'], 'exported', matched)
        values = read_book(matched['business_files'][0])['sheets'][0]['rows'][1]['values']
        self.assertEqual((values['O'], values['R'], values['T']), ('人工O', '原网站记录', '每盒10包'))
        self.assertTrue(all(not values.get(c) for c in 'UVWX'))
