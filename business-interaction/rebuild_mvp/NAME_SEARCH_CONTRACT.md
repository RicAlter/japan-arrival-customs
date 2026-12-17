# 日中文名称查漏补缺契约

规则增补：name-gap-completion/20261117.1。沿用arrival-sop-foundation/20261116.1批准基线，不改五份冻结快照。
此接口只补匹配事实/参考和图片URL，不授权数量换算、税金、实际卸价或v2下游。旧任务继续原冻结代码。

## 业务入口与顺序

run.py、workflow=rebuild_mvp_v1、matching及prepare/current/resume不变。新policy.json默认开启name_search_completion，enabled和version共同绑定程序/配置摘要；旧政策没有该项即保持原路径。
先主码/PCS/明确编码及原名称查找，商品缺失或仍有缺项时补查原日文、可靠中文名及采购原名/规格。匹配来源按许可与SHA核验，采购不限部门；开订及派生来源排除。
名称与规格必须完整对应。保留文字后缀，只去末尾连续数字生成比较键；已明确的版本、形态、包装差异不合并。新译名及唯一短名前缀不自证身份。
主表已有适用值与人工已确认值保留。采购价复用原精确选价、原币种/单位/包装/优先级规则；未定包装范围不视为相同。不以价格选择YD/渠道/包装。
名称补查的新主表材质仅承接到S参考，不改O正式材质。图片只补可靠空白URL，不下载嵌图；原图片媒体字节保留，首次表中图片锚点按原行身份映射。

## 译名检索响应

当没有可靠本地名称且仍有缺项时，prepare交付当前草稿，并在requests中返回kind=name_search_query、request_id、row_id、original_japanese及purpose。来源、原行、规则与任务共同决定request_id。
resume.responses为数组，每条恰含request_id、row_id、original_japanese、query_zh、source；query_zh及source为非空字符串，长度最多2000。HTTP材质响应不适用于matching。
响应仅作中文检索词。即使命中唯一记录，也须原日文对应、已确认名称关系或明确SKU/编码关联等独立佐证方可采用。
同一请求同内容响应复用；不同内容、错行、错原文、未知字段或伪造请求拒绝。整批响应先校验再保存；不接收price、YD等模型业务结论。
既有arrival-translations/1输入仍可用于检索，记录原文、来源及文件SHA；新流程不把译名直接填成确认名称。旧政策路径保留原候选展示接口。

## 后台结果

新增arrival-name-search-evidence/1。公开matching结果附name_search_source={schema,path,sha256}，指向任务内只增版本的证据文件。
根包含task_id、policy、versions、output(path/sha256)、fields_do_not_authorize_quantity_or_tax和rows。versions绑定程序、政策、输入、来源与译名文件。
每行包含row_id、sheet/source_row、output_sheet/output_row、source_raw、protected和bound_fields。protected固定A/C/J/K；bound_fields绑定E/F/G/H/N/P/Q/S，使用实际显示值，不将日元显示格式当作后台币种。
行内保存原查询、比较键、queries、proofs、selected_records、candidate_records与fields。字段状态为adopted/preserved/candidate/missing/conflict；R2后可为manual_return/needs_recheck。每个采用字段都有原始文件SHA、版本、工作表、行列和源字段，SKU只存后台，不代替JAN。
字段采用不拼接成不存在的商品身份；缺项局部记录，多YD/SKU/URL逐字段保留冲突与全部出处。原值/公式/cache、行序与重量页保全，已有图不被补查覆盖。

## R2和图片阶段

prepare可显式传name_search_source。消费者先核验给定SHA、schema、政策、输出文件SHA及每行绑定；无JAN行只依据这个稳定映射识别，不以同名、同YD或J有文字自行推定。
R2保持可编辑列和revision/reference_sha256规则；人工修改F/G/Q后，旧SKU与图片依据标needs_recheck。每次返回新的name_search_source，父版本和原事实保留。人工图片URL独立记录manual_return。
图片阶段可沿同一受核验映射保留C为空的商品行；旧图片关系需重核时不下载旧候选。没有该映射的旧接口不自动扩张行识别范围。

## 恢复、发布和兼容

源文件/规则/程序漂移拒绝混合续跑。名称来源池、基础匹配、检索响应和完成结果分别存校验检查点。每份导出有先于发布落盘的回执，固定待发布字节；回执及结果一致才复用，无回执或摘要漂移拒绝覆盖。
prepare可交付partial并带requests；current只读当前状态和摘要；resume处理有效检索词并另存新副本，旧副本及证据不改。
arrival-matching-mvp/1、arrival-review-return/1、arrival-enrichment/1主契约保持，新增引用为可选扩展。该契约不能被解释为arrival-quantity/1/2或arrival-price-tax/1/2；v2箱重/双表阻断不变。
发布清单覆盖本契约、程序、SOP规则索引和政策摘要。仅可信wrapper调用，固定pin/环境校验及legacy兼容保持；不安装或提升development。

已认可24列表输入只补空白目标格，已有0、错误值、公式及人工文字保全；没有补写时新副本与输入字节一致。原图存在、图片URL存在、已下载/嵌图分别统计，原图不被当作本轮新嵌图。
