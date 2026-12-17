# R3-02采购价格与单位v2：隔离候选，未采纳

规则依据arrival-sop-foundation/20261116.1；程序规则purchase-cost-and-explicit-wholesale/2。本轮仅采购报价、采购成本及有明确批发价依据的I，不绑定实际卸価額，不计算新海关价格/尾差，不接入箱重或双表，不提升development或正式安装。

## 统一入口和版本

仍使用run.py、workflow=rebuild_mvp_v1、mode=price_tax、prepare/current/resume。prepare字段与旧调用同形：batch_id、quantity_source、pricing_binding、output。quantity_source必须为arrival-quantity/2，pricing_binding.schema必须为arrival-price-tax-evidence/2；不把v1输入自动改标为v2。新输出pricing_source.schema=arrival-price-tax/2。

v2通过pricing_conversion_v2.read_pricing_source_v2(reference)读取，核对文件SHA、语义、规则、结果身份、按币种汇总及当前上游。旧read_pricing_source保持v1校验并拒绝v2；旧R3-03/R4本轮不接通。旧任务、结果和冻结程序保留，不换代码混合续跑。

## 审计证据

证据包含quantity_source_sha256、sources[]及rows[]。来源仍带source_id/path/sha256/role/version；每行sheet、row和完整scope须与v2数量行一致。quoted字段不决定商品匹配，来源审计先确定商品及包装范围。

每行支持purchase_quotes[]、可选confirmed_purchase_quote和独立wholesale_reference。每个价格事实包含：

- value、currency、unit、unit_basis；evidence与identity_evidence。每份价格仅对应一个真实源记录，身份坐标须同记录并核对当前scope。原价文本及全部证据保留。
- currency_evidence来自同记录或同价列明确表头；unit_evidence来自该记录明确的原计价单位，不从数值或包装尾数猜单位。
- packaging_scope包含value及evidence，须取该价格记录的明确包装原文；解析后的完整关系须与当前数量版本相符。单品需明确单品范围。缺失不是通配，不同包装不直比。
- 实际采购清单/明细报价还须record_state=effective及status_evidence；不能借其他采购行的状态。引用订单表头时，其来源角色须为purchase_order，并提供status_order_link.quote_order/status_order两个真实订单标识原格引用，值及记录对应均须核对。
- confirmed_purchase_quote须来自reviewed_basics，仍执行全部单位、币种、范围和出处核验，不因“确认”字样绕过证据。H已有值的保护另独立执行。
- wholesale_reference另需basis=explicit_wholesale_price及meaning_evidence，证明同记录或同价列明确“批发/wholesale”含义。普通L或UnitPrice、未验证卸价不作为默认分母。

来源排除、已知禁止SHA及开订派生限制继续执行。主表优先，人工已确认值优先；优先级取已登记来源priority，不按mtime。失效、身份/范围不符、坐标错配和依据不足分别进入未采用候选及待核原因。

## 报价比较和计算

所有当前MVP主表、实际采购、已确认字段、候选补查及展示路径共用精确数值键。32、32.0、32.00为同价，超长数字不经浮点或Decimal上下文舍入。币种别名及单位同义写法归一仅用于比较，不换汇、不换算购买单位，原文保留。

只在同商品、同采购单位、同包装范围、同允许优先级的有效人民币组内去重后取最高。日元及其他币种只做同价归并，不自动取最高。多来源相同价格可以归并价格证据，渠道、YD和包装仍分别待选，不随价格选择。不同币种、单位及包装范围不能合为一组。

v2逐行quantity_roles显式保留shipment_quantity、actual_boxes、purchase_quantity、customs_quantity；结果包括：

| 结果 | 规则 |
|---|---|
| purchase_unit_price | 可采用报价及原币种、原采购单位、全部同价出处 |
| purchase_amount | 采购数量×同单位采购价，绝不以海关X替代采购数量 |
| purchase_ratio | 采购价÷明确同币同单位、同包装范围的批发价，分母须大于0 |
| purchase_ratio_round0 | 保留既有ROUND_HALF_AWAY_FROM_ZERO整数显示口径，精确比值另存 |

H不写回。已有H与全部可用报价不符时，后台成本不得绕过；有一致、明确单位及出处的报价时承接确认值，并保留不同自动候选。I仅补新副本空白；数字、错误值、公式及缓存均保全，差异明确列出。缺批发价仅限制I，缺成本数量仅限制采购金额，独立可靠结果继续保存。

original只保存K/L/M及公式等原始快照，currency不自动填JPY，meaning明确为preserved_original_not_verified_discount_price。actual_discount_price、customs_unit_price、customs_amount、reference_tax本轮均pending，不把旧UnitPrice冒充实际卸価額。旧v1参考税金口径不变。

金额使用精确分数，按币种分别汇总；每组记录covered_rows/currency_rows/total_rows、scope_complete及batch_coverage_complete，不跨币种相加，不以部分覆盖声称整票完整。

## 保存、验证和后续

从经校验的R3-01新副本输出，仅允许补空白I，不新增业务列或隐藏技术页。H/K/L/M/U/V/W/X、原人工内容、公式/cache、样式、合并、图片、重量页及其他ZIP部件保全。后台JSON和CSV记录选价、全部候选、拒用原因、精确值、币种、单位及来源。

代码/来源/上游绑定进入任务摘要；重复调用复用结果，中断按行检查点续做，来源/数量交付/程序/检查点/已保存输出漂移均拒绝覆盖。全部测试使用独立合成夹具和冻结副本，保留v1与v2验收范围；不运行业务整批、不联网补查、不安装或迁移旧任务。

任务02完成后停止。下一轮实际卸価額来源绑定应新增明确来源和字段语义，不能复用本轮原L快照、批发价或采购成本假装已绑定。
