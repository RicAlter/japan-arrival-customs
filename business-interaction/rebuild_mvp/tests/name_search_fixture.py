"""All workbooks are synthetic. No business files, downloads or external calls."""
from pathlib import Path
import json,zipfile
import xml.etree.ElementTree as ET
from openpyxl import Workbook
from rebuild_mvp.xlsxio import Q,HEADERS
from rebuild_mvp.service import digest

def tree(e):
    return {'tag':e.tag,'attributes':dict(e.attrib),'text':e.text,
            'children':[tree(c)for c in e]}

def create(root,japanese='商品 朱雀野Allen24',jan='',purchases=None,with_image=False):
    root=Path(root);raw=root/'raw.xlsx';purchase=root/'purchase.xlsx';layout=root/'layout.json'
    b=Workbook();s=b.active;s.title='invoice (計算)'
    s.append(['CartonNo.','Origin','ProductCode(JANCode)','DescriptionofGoods','Qty','UnitPrice','Subtotal'])
    s.append(['箱1','JP',jan,japanese,2,100,'=E2*F2'])
    w=b.create_sheet('重さとサイズ');w.append(['箱号','重量']);w.append(['箱1',12.5])
    if with_image:
        from PIL import Image
        from openpyxl.drawing.image import Image as XLImage
        png=root/'original.png'
        with Image.new('RGB',(24,12),'blue')as im:im.save(png)
        from io import BytesIO
        image_stream=BytesIO(png.read_bytes());s.add_image(XLImage(image_stream),'H2')
    b.save(raw)
    if with_image:image_stream.close()
    with zipfile.ZipFile(raw)as z:parts={n:z.read(n)for n in z.namelist()}
    doc=ET.fromstring(parts['xl/worksheets/sheet1.xml'])
    doc.find(".//"+Q+"c[@r='G2']/"+Q+'v').text='200'
    parts['xl/worksheets/sheet1.xml']=ET.tostring(doc,encoding='utf-8')
    with zipfile.ZipFile(raw,'w')as z:
        for n,data in parts.items():z.writestr(n,data)
    style=ET.fromstring(parts['xl/styles.xml'])
    layout.write_text(json.dumps({'sheets':[{'name':s.title,'headers':dict(zip([__import__('rebuild_mvp.xlsxio',fromlist=['col_letter']).col_letter(i)for i in range(1,25)],HEADERS)),
        'layout':{},'row_style_profiles':[{'row':1,'cell_styles':{}},{'row':2,'cell_styles':{}}]}],
        'formatting_parts':{'xl/styles.xml':{'structure':tree(style)}}},ensure_ascii=False),encoding='utf-8')
    b=Workbook();s=b.active;s.title='采购清单'
    s.append(['商品名称','单品名称','SKU关联编码','YD编码','单品图片','采购单价','货币类型','计价单位','状态','日文名称','包装范围','JAN'])
    for values in purchases or [['商品','朱雀野Allen','SKU1','YD1','https://example.com/a.png','35','CNY','包','有效','','1包','']]:s.append(values)
    b.save(purchase)
    return dict(workflow='rebuild_mvp_v1',action='prepare',batch_id='SYNTHETIC',input_file=str(raw),
       layout_contract=str(layout),sources=[{'role':'purchase_list','path':str(purchase),'version':'synthetic/1','sha256':digest(purchase)}],output=str(root/'run'))

def edit(path,address,value,destination=None):
    from rebuild_mvp.review_return import overlay
    overlay(path,destination or path.with_name('submitted.xlsx'),'invoice (計算)',{address:value})
    return destination or path.with_name('submitted.xlsx')
