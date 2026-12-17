"""Read-only v2 quantity delivery and individually verified price records."""
from pathlib import Path
import re
from .service import MvpError, digest, load_json
from .storage import identity
from .quantity_conversion_v2 import read_quantity_source_v2
from .quantity_v2 import edits
from .quantity_export import compare
from .quantity_sources import Evidence
from .quantity_units import parse_packaging
from .quantity_math import UNITS
from .pricing_sources import PricingEvidence as LegacyEvidence
from .quote_values import currency, unit, price_text, numeric_text
from .matching import _is_active


def quantity_delivery(reference):
    contract = read_quantity_source_v2(reference)
    task = Path(reference['path']).resolve().parent
    job = load_json(task/'job.json')
    if (job.get('schema')!='arrival-quantity/2' or job.get('mode')!='quantity_conversion'
            or job.get('quantity_source')!=reference or job.get('step')!='exported'
            or job['upstream']!=contract['upstream'] or job['code']['sha256']!=contract['code_sha256']
            or len(job.get('business_files',[]))!=1):
        raise MvpError('SOURCE_CHANGED','v2数量交付与契约不一致')
    path = Path(job['business_files'][0]).resolve(strict=True)
    expected = next((a['sha256'] for a in job['artifacts'] if Path(a['path']).resolve()==path),None)
    if not expected or digest(path)!=expected:
        raise MvpError('SOURCE_CHANGED','v2数量交付文件发生变化')
    compare(contract['upstream']['path'], path, contract['upstream']['sheet'], edits(contract['rows']))
    return contract, {'path':str(path),'sha256':expected,'job_path':str(task/'job.json'),
                      'job_sha256':digest(task/'job.json'),'quantity_source':reference}


def relation_key(relations):
    return identity(sorted({(r['outer'],r['inner'],str(r['count'])) for r in relations}))


class PricingEvidence(Evidence):
    def __init__(self,path):
        super().__init__(path,schema='arrival-price-tax-evidence/2',extra_roles={'tax_reference','purchase_order'})
        if set(self.data)-{'schema','quantity_source_sha256','sources','rows'}:
            raise MvpError('CONFIG_INVALID','v2采购依据含本轮不支持字段')
        if sum(s['role']=='business_summary' for s in self.sources.values())>1:
            raise MvpError('CONFIG_INVALID','只能绑定一个已确认主表版本')
        self.index = {}
        for row in self.data.get('rows',[]):
            if set(row)-{'sheet','row','scope','purchase_quotes','confirmed_purchase_quote','wholesale_reference'}:
                raise MvpError('CONFIG_INVALID','v2采购行含未支持字段；实际卸价绑定不在本轮')
            self.index.setdefault((row.get('sheet'),row.get('row')),[]).append(row)

    def same_record(self,ref,price):
        return all(ref[k]==price[k] for k in ('source_id','sheet','row'))

    def checked_price(self,fact,row,purpose='purchase'):
        refs = self.refs(fact['evidence'])
        if len({(r['source_id'],r['sheet'],r['row']) for r in refs})!=1:
            raise MvpError('INPUT_INVALID','每份报价只对应一个实际价格源记录')
        identities = LegacyEvidence.identity_refs(self,fact,row['scope'],refs)
        source = self.sources[refs[0]['source_id']]
        allowed = {'business_summary','purchase_list','order_detail','reviewed_basics'}
        if purpose=='wholesale': allowed |= {'japanese_batch'}
        if source['role'] not in allowed:
            raise MvpError('SOURCE_FORBIDDEN','该来源不能提供此价格事实')
        statuses = []
        if fact.get('record_state') not in {None,'effective'}:
            raise MvpError('INPUT_INVALID','报价明确无效或状态未确认')
        if source['role'] in {'purchase_list','order_detail'} or fact.get('status_evidence'):
            if source['role'] in {'purchase_list','order_detail'} and fact.get('record_state')!='effective':
                raise MvpError('INPUT_INVALID','采购报价未明确有效')
            statuses = self.refs(fact['status_evidence'])
            for status in statuses:
                if not self.same_record(status,refs[0]):
                    # Only an explicit order identifier join can use a header.
                    link=fact.get('status_order_link')
                    if not link or status['role']!='purchase_order':
                        raise MvpError('INPUT_INVALID','不能借用其他报价行状态')
                    a,b=self.refs([link['quote_order'],link['status_order']])
                    if not self.same_record(a,refs[0]) or not self.same_record(b,status) or not a['value'] or a['value']!=b['value']:
                        raise MvpError('INPUT_INVALID','状态订单关联不符')
                if (not status['value'] or re.search(r'未知|未定|不明|unknown|\?',str(status['value']),re.I)
                        or not _is_active({'fields':{'status':status['value']}})):
                    raise MvpError('INPUT_INVALID','报价作废或状态未确认')
        c=currency(fact.get('currency'));u=unit(fact.get('unit'))
        if c is None or u not in UNITS or not fact.get('unit_basis'):
            raise MvpError('INPUT_INVALID','报价币种或原采购计价单位不明确')
        n=price_text(fact.get('value'),c)
        if n is None or not all(price_text(ref['value'],c)==n for ref in refs):
            raise MvpError('INPUT_INVALID','报价与精确原格不一致')
        currencies = self.refs(fact['currency_evidence'])
        aliases={'CNY':r'CNY|RMB|人民币','JPY':r'JPY|日元|日币|円','USD':r'USD|美元'}
        token=aliases.get(c,r'(?<![A-Za-z])'+re.escape(c)+r'(?![A-Za-z])')
        for ref in currencies:
            header=(ref['source_id']==refs[0]['source_id'] and ref['sheet']==refs[0]['sheet']
                    and ref['column']==refs[0]['column'] and ref['row']<refs[0]['row'])
            if not (self.same_record(ref,refs[0]) or header) or not re.search(token,str(ref['value']),re.I):
                raise MvpError('INPUT_INVALID','币种必须来自同记录或同价列明确表头')
            # A mixed-currency label is ambiguous even if the declared token occurs.
            other=[code for code,pattern in aliases.items() if code!=c and re.search(pattern,str(ref['value']),re.I)]
            codes=set(re.findall(r'(?<![A-Z])[A-Z]{3}(?![A-Z])',str(ref['value']).upper()))-{'PER','FOR','NET','QTY','TAX','VAT','BOX','PCS','SET'}
            codes={currency(code) for code in codes}
            if other or codes-{c}:raise MvpError('INPUT_INVALID','币种原文冲突')
        units=self.refs(fact['unit_evidence'])
        for ref in units:
            text=re.sub(r'^(?:采购|批发)?(?:计价)?单位\s*[:：]?\s*','',str(ref['value']).strip())
            if not self.same_record(ref,refs[0]) or unit(text)!=u:
                raise MvpError('INPUT_INVALID','计价单位须对应本报价记录的明确单位')
        packaging=fact['packaging_scope'];pack_refs=self.refs(packaging['evidence'])
        if (not all(self.same_record(p,refs[0]) for p in pack_refs)
                or not all(str(p['value']).strip()==str(packaging['value']).strip() for p in pack_refs)):
            raise MvpError('INPUT_INVALID','包装范围未对应本报价记录')
        target=row['quantity']['packaging']['relations']
        if target:
            parsed=parse_packaging(packaging['value'])
            if any(r.get('adoption_state')=='conflict' for r in target) or relation_key(parsed)!=relation_key(target):
                raise MvpError('INPUT_INVALID','报价包装范围与本行数量版本不一致')
            key=relation_key(parsed)
        elif (row['quantity']['shipment_quantity']['unit']=='piece' and
                re.fullmatch(r'单品|单个|単品|single item',str(packaging['value']).strip(),re.I)):
            key='single_piece'
        else:
            raise MvpError('INPUT_INVALID','缺明确同商品包装范围依据')
        meaning=[]
        if purpose=='wholesale':
            if fact.get('basis')!='explicit_wholesale_price':
                raise MvpError('INPUT_INVALID','I分母须明确批发价含义')
            meaning=self.refs(fact['meaning_evidence'])
            if not all((self.same_record(m,refs[0]) or (m['source_id']==refs[0]['source_id'] and m['sheet']==refs[0]['sheet'] and m['column']==refs[0]['column'] and m['row']<refs[0]['row'])) and re.search(r'批发|wholesale',str(m['value']),re.I) for m in meaning):
                raise MvpError('INPUT_INVALID','未核实L或UnitPrice不能冒充批发价分母')
        return {**fact,'value':n,'currency':c,'unit':u,'role':source['role'],'confirmed':False,
                'source_priority':int(source.get('priority',source.get('scope',{}).get('priority',100))),
                'identity_scope':row['row_id'],'packaging_key':key,'evidence':refs,
                'identity_evidence':identities,'currency_evidence':currencies,'unit_evidence':units,
                'status_evidence':statuses,'packaging_scope':{**packaging,'evidence':pack_refs},'meaning_evidence':meaning}

    def facts(self,row):
        matches=self.index.get((row['sheet'],row['row']),[])
        facts={'purchase_quotes':[]};issues=[];rejected=[]
        if not matches:return facts,issues,rejected
        if len(matches)!=1 or matches[0].get('scope')!=row['scope']:
            return facts,[{'code':'PRICE_SCOPE_MISMATCH','field':'scope'}],matches
        record=matches[0]
        for quote in record.get('purchase_quotes',[]):
            try:facts['purchase_quotes'].append(self.checked_price(quote,row))
            except (ValueError,KeyError,TypeError) as exc:
                issues.append({'code':getattr(exc,'code','INPUT_INVALID'),'field':'purchase_quote','message':str(exc)})
                rejected.append({'candidate':quote,'reason':str(exc)})
                # A known main-table price with incomplete unit/basis cannot
                # silently be replaced by a lower-priority procurement price.
                try:
                    refs=self.refs(quote['evidence']);source=self.sources[refs[0]['source_id']]
                    LegacyEvidence.identity_refs(self,quote,row['scope'],refs)
                    c=currency(quote.get('currency'));n=price_text(quote['value'],c) if c else numeric_text(quote['value'])
                    inactive=False
                    try:
                        status_refs=self.refs(quote['status_evidence']) if quote.get('status_evidence') else []
                        inactive=bool(status_refs) and all(self.same_record(s,refs[0]) for s in status_refs) and any(not _is_active({'fields':{'status':s['value']}}) for s in status_refs)
                    except (ValueError,KeyError,TypeError):pass
                    if source['role']=='business_summary' and not inactive and n is not None and any((price_text(r['value'],c) if c else numeric_text(r['value']))==n for r in refs):
                        facts.setdefault('primary_pending',[]).append({'role':'business_summary','source_priority':int(source.get('priority',source.get('scope',{}).get('priority',100))),
                            'value':n,'evidence':refs,'reason':str(exc)})
                except (ValueError,KeyError,TypeError):pass
        if record.get('confirmed_purchase_quote'):
            quote=record['confirmed_purchase_quote']
            try:
                checked=self.checked_price(quote,row)
                if checked['role']!='reviewed_basics':raise MvpError('INPUT_INVALID','确认价须来自明确运营保存来源')
                checked['confirmed']=True;facts['purchase_quotes'].append(checked)
            except (ValueError,KeyError,TypeError) as exc:
                issues.append({'code':getattr(exc,'code','INPUT_INVALID'),'field':'confirmed_purchase_quote','message':str(exc)})
                rejected.append({'candidate':quote,'reason':str(exc)})
        if record.get('wholesale_reference'):
            try:facts['wholesale_reference']=self.checked_price(record['wholesale_reference'],row,'wholesale')
            except (ValueError,KeyError,TypeError) as exc:
                issues.append({'code':getattr(exc,'code','INPUT_INVALID'),'field':'wholesale_reference','message':str(exc)})
                rejected.append({'candidate':record['wholesale_reference'],'reason':str(exc)})
        return facts,issues,rejected
