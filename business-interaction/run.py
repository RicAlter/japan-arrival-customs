"""WorkBuddy host adapter. Business users never prepare JSON/commands themselves."""
import argparse,json,sys
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--config');p.add_argument('--request',required=True);p.add_argument('--result-file');a=p.parse_args()
try:
    # Independent new-batch flow: do not load the old database/runtime chain.
    incoming=json.loads(Path(a.request).read_text(encoding='utf-8-sig'))
    if incoming.get('workflow') == 'workbook_task':
        from rebuild_mvp.workbook_task import handle
        from rebuild_mvp.xlsxio import WorkbookError
        try:
            result = handle(incoming)
        except WorkbookError as exc:
            result = {'status': 'failed', 'error': {'code': exc.code, 'message': str(exc)}}
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(int(result['status'] == 'failed'))
    if incoming == {'workflow': 'portable_xlsx_preflight'}:
        from PIL import Image
        import io
        buffer = io.BytesIO()
        Image.new('RGB', (2,2)).save(buffer, format='PNG')
        buffer.seek(0)
        Image.open(buffer).load()
        from rebuild_mvp.portable_xlsx import preflight
        print(json.dumps(preflight(), ensure_ascii=False))
        sys.exit(0)
    if incoming.get('workflow')=='operator_pictures':
        from rebuild_mvp.operator_pictures import prepare
        result=prepare(incoming)
        print(json.dumps(result,ensure_ascii=False))
        sys.exit(0)
    if incoming.get('workflow')=='online_product_card_v1':
        from rebuild_mvp.online_product_card import handle
        result=handle(incoming)
        print(json.dumps(result,ensure_ascii=False))
        sys.exit(1 if result['status']=='failed' else 0)
    if incoming.get('workflow') in {'scc_preview_v1', 'scc_supplement_v1'}:
        from rebuild_mvp import scc_input
        from rebuild_mvp.xlsxio import WorkbookError
        try:
            handler = scc_input.preview if incoming['workflow'] == 'scc_preview_v1' else scc_input.supplement
            result = handler(incoming)
        except WorkbookError as exc:
            result = {'status': 'failed', 'business_files': [],
                      'error': {'code': exc.code, 'message': str(exc)}}
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(int(result['status'] == 'failed'))
    if incoming.get('workflow')=='material_query_v1':
        from material_foundation.service import handle
        from rebuild_mvp.service import save_json
        result=handle(incoming)
        if a.result_file:save_json(a.result_file,result)
        print(json.dumps(result,ensure_ascii=False,default=str))
        sys.exit(1 if result['status']=='failed' else 0)
    if incoming.get('workflow')=='rebuild_mvp_v1':
        from rebuild_mvp.service import handle,save_json
        result=handle(incoming)
        if a.result_file:save_json(a.result_file,result)
        print(json.dumps(result,ensure_ascii=False,default=str))
        sys.exit(1 if result['status']=='failed' else 0)
    from interaction.submission import Service
    from interaction.seven_column_adapter import install
    install()
    from interaction import load,save
    request=load(a.request);action=request.pop('action')
    if action=='prepare':
        from interaction.preparation import prepare
        from interaction.seven_column_adapter import adapt
        request=adapt(request)
        result=prepare(request)
    elif action=='material-review':
        from interaction.material_review import review_materials
        result=review_materials(a.config,request)
    elif action=='material-reference':
        from interaction.material_reference import refresh
        result=refresh(a.config,**request)
    elif action=='query-materials':
        from interaction.website_query import query_materials
        result=query_materials(a.config,request)
    elif action=='delivery-review':
        from interaction.delivery_review import review_delivery
        result=review_delivery(a.config,**request)
    elif action in {'start','current','upload','native-preview','test-final','presentation-preview'} and a.config and load(a.config).get('calculation_view_binding'):
        result=Service(a.config).stage2({'action':action,**request})
    elif action in {'start','current','upload','native-preview'} and a.config and load(a.config).get('native_view_binding'):
        from interaction.original_view import OriginalView
        result=OriginalView(a.config).operate({'action':action,**request})
    elif action in {'start','current'}:result=Service(a.config).deliver()
    elif action=='upload':result=Service(a.config).upload(**request)
    elif action=='confirm':result=Service(a.config).confirm(**request)
    else:raise ValueError('不支持的动作；正式外发未开放')
    if a.result_file:save(a.result_file,result)
    print(json.dumps(result,ensure_ascii=False,default=str))
except Exception as e:print(json.dumps({'status':'blocked','message':str(e),'business_files':[]},ensure_ascii=False));sys.exit(1)
