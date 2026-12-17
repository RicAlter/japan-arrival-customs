# R2/R3-01 数量单位 v2：隔离候选，未采纳

规则依据 arrival-sop-foundation/20261116.1；本轮仅实现数量单位，不包含卸价、价税、尾差或下游双表适配。development、正式安装、数据库和旧任务均不切换。

## 入口与版本

仍使用 run.py、workflow=rebuild_mvp_v1、mode=quantity_conversion 和 prepare/current/resume。prepare 的 batch_id、review_task_root、reviewed_source、quantity_binding、output 与原契约同形；**新口径 quantity_binding.schema 必须为 arrival-quantity-evidence/2**。R2必须有当前保存回执，输出必须使用新目录。

输出 quantity_source.schema=arrival-quantity/2，规则 actual-shipment-units/2。调用 quantity_conversion_v2.read_quantity_source_v2(reference) 校验来源、SHA、语义、结果身份、规则及R2当前保存版本；使用 quantity_v2.usable_quantity_v2(row, role) 读取明确角色。旧 read_quantity_source 仅支持v1，旧R3-02/R3-03/R4拒绝v2，不能改标或下转。

v1显式证据/输出模式及旧数学和导出校验保留兼容，既有回归仍使用独立v1合成夹具。v1属于历史规则，不能作为本轮新规则运行或验收。旧冻结runtime继续原程序；代码变化不能混合续做。

## 数量证据

继承v1 sources、rows、scope、原格引用、身份及开订排除检查。每行scope仍完整绑定carton/origin/code/name/specification/ja/qty/yd，不按JAN推广。

- qty_unit：明确原到货单位、label、basis、evidence。
- packaging：exact_sku原文子段及坐标，完整解析`10包/盒、2张/包`、`每盒10包、1包2张`等明确包含关系；未知分段不能被部分解析吞掉。组件数、款式数不作装入数。
- purchase_unit：独立的采购计价unit、basis、evidence；原文必须明确该单位。缺失仅影响purchase_quantity，不把到货单位默认当采购单位。
- observations.box_count：仅basis=actual_physical_boxes并有明确数值原格时用于实际盒数；既有total_pieces、blind、split_quantity_evidence仍按原边界校验。
- 原V数值只有在v_unit及可靠包装依据明确时才能核对；不批量改写人工数值V。

示例行（sources和scope按真实来源完整填写）：

```json
{
  "qty_unit": {"unit":"box","label":"盒","basis":"原到货单位格明确为盒","evidence":["实际坐标引用对象"]},
  "purchase_unit": {"unit":"pack","basis":"采购计价单位格明确为包","evidence":["实际坐标引用对象"]},
  "packaging": [{"excerpt":"10包/盒、2张/包","scope":"exact_sku","evidence":["实际坐标引用对象"]}]
}
```

示例仅说明字段，不可把说明字符串当实际evidence引用。

## R2与数量角色

R2支持完整单位V文本，原文原样保存；manual_decisions.evidence保存quantity_policy、结构化packaging_relations、采用状态、来源坐标和本行scope。R3校验结构化关系与保存格一致，不能用外部候选绕过受保护的V冲突。旧数值V及正小数沿用可保存边界，但无单位/拆分证明不自动用于计算；0、不合法输入保留当前值并列原因，空白不隐式清空。

v2每行quantity.schema=arrival-quantity-row/2；四类值均含value（精确分数）、unit、state、evidence：

| 角色 | 语义 |
|---|---|
| shipment_quantity | 原到货数量及单位 |
| actual_boxes | 本行实际物理盒数，对应U |
| purchase_quantity | 本行成本计算对应的数量及原采购计价单位，不是历史采购订单整单数量 |
| customs_quantity | 海关内容物件数，对应X |

role只能取以上四项；pending/conflict不得用于算术。采购单价及金额计算不在本轮。包装关系及显示文本独立保存。equivalent_boxes_reference_only仅为历史数学比较参考，不写U，不从角色接口返回。

U只用实际盒数观察、明确原到货盒数，或从有依据的完整实物装箱关系向内计算；禁止从包/件数逆推U。无盒不填0或“不适用”。V仅向新副本空格写单位文本，X仅向空格写有依据整数；单品8件系数1。原人工值、错误值、公式/cache、图片及重量页全部保全。旧U含义未证实只保留显示。

1盒×10包×2张：U1，采购10包，X20；10包×2张无实际盒依据：U空，采购10包，X20。冲突只阻断依赖它的结果，实际已知盒数不因单盒装入数冲突消失。

## 验收和后续

重复调用复用结果，中断按行检查点续做；R2、证据、代码、结果或检查点漂移拒绝混用。保全证明检查非目标单元格、XML、公式cache及其他ZIP部件。

本轮使用离线合成夹具及固定缓存回归，不运行业务整批，不恢复材质/图片查询，不计运营或专业认可。U无盒展示、V最终排版及0/小数业务采用仍保留待确认。下一轮R3-02需要显式适配v2读取及数量角色，不自动开展。
