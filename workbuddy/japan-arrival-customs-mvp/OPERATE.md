# 日本到货 1.0.0-ops.1.4

## 按当前任务选工具

运营发附件或本机路径即可。下面参数均由 WorkBuddy 根据对话和工作簿填写。先确定运营是要预览、补资料、核对已有值，还是提交并计算。同一文件在不同对话指令下可以用于不同阶段。

| 实际需要 | WorkBuddy 的操作 |
|---|---|
| 看懂任意工作簿 | `inspect --file <表>` 读取所有页名、可能的明细表头、列映射、缺项和含图行数，再读取有关原始行。多个表头时用 `--sheet`、`--header-row` 选定。自定义表头可传 `--mapping` 的 JSON 对象，如 `{"code":"G","ja":"C","ip":"L"}`。仅根据表中实际语义映射。 |
| 第一阶段完整确认表 | 已识别的 KMT/SCC 原件走 prepare，接续到嵌图表。对人工整理表、外来确认表、已办一半的附件，用 `fill --batch <批次> --file <表> --sheet <明细页>` 按现有表形补全。已有本批确认基准时先核对其行身份。可附加同品同规格、已确认的历史图片来源 `--confirmed-history <表>`。已知 SCC 原件的无标题品类列用 SCC 入口或原表补列识别。 |
| 只补指定字段 | 如 `fill --batch <批次> --file <表> --sheet <页> --fields ip purchase_price`。字段还有 name、specification、channel、yd、category、material、material_reference、pack_reference、box_size、blind。图片用 image_url（实际查图和嵌入），网站材质用 website_material。差异保存在字段依据中，原值保留。表头重复时继续处理其余字段，按实际含义消歧。 |
| 只看表头或一条真货 | headers 用下表 preview；任何已识别明细页可用 `preview --view example --file <表> --sheet <页>`。示例引用实际原表行。 |
| 找回按需处理的表 | `workbook-current --batch <批次>`。有未完步骤用 `resume-workbook --batch <批次>`。工作副本、原附件、字段依据和任务回执均在本机。一个批次同时有整批和局部任务时，按当前指令选对应回执。 |
| 处理回传及特殊明细 | 带本机批次标识的表由 submit 核对。已确认 A–X 资料和重量页可走 confirmed；SCC 原表或追加页用 scc_workbook。其他布局收到明确提交指令后使用 `map-return --batch <批次> --file <外部已确认表> --sheet <页>`，按箱号、编码、日文名、数量逐行对应已登记的本批基准；重名、规格、数量、已有值或重量差异集中待核。完整对应才进入标准回传计算。新增行保存归属和实际价额依据，无法核清的行单列待核。 |

费用和数量只用已核实的业务依据。文件名、摘要、表内标识可以帮助定位批次；无法定位旧会话时仍可独立查看、补资料和生成核对副本。核价和双表计算按已确认的来源规则执行。

## 批次接续

在 WorkBuddy 的本机工具里用 Python 运行 `scripts/launch.py` 的绝对路径，参数按下表选择。先从本机 PATH 找 Python。PATH 没有时，读取 `%LOCALAPPDATA%\JapanArrival\install.local.json` 指向的业务目录和版本，再取该目录下 `workbuddy-runtime/<版本>/runtime.local.json` 的 `python` 路径执行。运营在对话里只需发送文件或路径。新装后执行 `preflight`，日常按回执接续。

```powershell
& '<本机 Python.exe>' -I -B -X utf8 '<Skill 目录>\scripts\launch.py' current --batch '<批次号>'
```

运营可上传附件或在对话框粘贴本机路径。WorkBuddy 解析成工具可访问的路径。`identify` 只识别用途、批次和建议动作，真正的保存仍按对应动作的业务校验执行。已登记原件重复发送时查回执；确认表即使改名也按表内标识定位批次。新会话无批次线索时用 `current` 列出本机批次或返回唯一批次。能查到就接续，只问需要消歧的批次。

| 场景 | 参数 |
|---|---|
| 识别附件 | `identify --file <附件.xlsx>`，只在有可靠会话上下文时传 `--batch` |
| 上传日方原件 | `prepare --batch <批次> --file <原件.xlsx>` |
| 补当前批次的授权资料 | `supplement --batch <批次> --source-role <角色> --file <资料.xlsx>` |
| 复用同批已确认的历史字段 | `supplement --batch <批次> --source-role confirmed_review --file <历史确认表.xlsx>` |
| 补本批实际卸价货单 | `supplement --batch <批次> --source-role actual_wholesale --file <日方货单.xlsx>` |
| 单独补入库 | `supplement --source-role <角色> --file <资料.xlsx>` |
| 运营保存并回传确认表 | `submit --batch <批次> --file <回传.xlsx>` |
| 新批次接收明确已确认的资料表 | `confirmed --batch <批次> --file <已确认资料.xlsx>` |
| 找回进度和文件 | `current [--batch <批次>]` |
| 接续未完成一步 | `resume --batch <批次>` |
| 导入运营指定的新版主表 | `update-master --file <至今报单汇总.xlsx>` |
| 检查并刷新已登记飞书产品卡 | `product-card`。新批原件匹配会自动执行 |
| 按需取得运行规则 | `rules --file <本机范围.json>` |
| 只生成表头 | `preview --view headers` |
| 只生成 SCC 表头和一行原件示例 | `preview --view example --file <SCC原件.xlsx>` |
| 在 SCC 原表副本右侧加业务填写列 | `preview --view append --file <SCC原件.xlsx>` |
| 补 SCC 已填写的原表副本、其他页或独立资料 | `supplement --batch <批次> --source-role scc_workbook --file <资料.xlsx>` |

资料角色按附件实际用途选 `purchase_list` 采购清单、`order_detail` 订单明细、`purchase_order` 采购单、`product_catalog` 商品目录、`daily_material` 当日材质、`prior_material` 历史材质或 `product_card` 产品卡。可先在授权目录查找并识别表头。文件格式需要转换时另存到业务工作区，保持原列含义、编码文本和值，记录原文件、页签和转换方式。按来源权限和字段证据入库。对本批已发出的确认表，只按该次资料补允许补充的空白格。人工设置与明确清空的格保留。一个文件用途不明时先标记这份资料待核，继续处理已明确的材料。

批次专用确认表按下述规则回传。人工整理表、其他供应商表及补充商品页可独立核对或补列。Excel/WPS 保存和文件改名均可。保留 AB1 版本标识、原始数量与金额、公式和重量页。清空已有值需要明确运营意图，通过 `--clear-cells` 传入具体地址。使用较早副本回传时，程序只采纳相对当时基准的修改，同一格有更新且值冲突时保留当前值，反馈 `review_issues` 并提供 `workcopy`。新会话按批次查回执，避免重复计算已经保存的结果。

确认表 AA1 为「IP」，N 列是「品类」。需要判断或核对 IP 时加载 F02。先看含品牌、角色及系列词的完整日文品名及已核对的商品名称，作品名可能在中间。JAN 4570194459930 的「刀剣乱舞ONLINE」填「刀剑乱舞」。只有待核文字时保持待核。已保存的人工 IP 只在编码、日文品名和规格均匹配时供新批次预填，有冲突则交运营。运营交回已清掉的旧 IP 时，可在对话说明「第某行 IP 清空待核」，再将明确的 AA 格传给回传入口。

本批已生成确认表时，用户明确认可的同批历史确认表用 `confirmed_review`。程序校验行序、商品编码、描述、箱号和原数量，已有实际价额时还校验逐行价额。可补尚空的名称、规格、渠道、YD、资料参考、材质、品类及装箱字段。规格或 YD 冲突限制相关字段复用。AA「IP」需核对规格。采购价要凭具备计价依据的采购资料补入。当前表已有值、人工清空、原字段和重量页保留。

SCC 使用 `packing` 业务明细和箱号区间，对照 `invoice` 的日元金额与数量及重量页。预览和补列独立可用。运营补料可通过已有装箱页、额外工作表或独立工作簿回传。商品编码、箱号、原日文名称和数量唯一对应时可补空，已有人工字段保留。新增的代购行和有冲突的资料保存为待核，需有实际单据确认汇总归属、数量、单位及报价口径。KMT 的实际卸价货单入口不适用于 SCC。

原件明确填写的品类带入确认表 N，后续可由运营更正。原件里的 JAN 文本副本不作为独立 JC 来源。程序按唯一的 `卸価額` 和 `合計` 表头识别 KMT 实际卸价位置，逐行验核价额。原件缺少实际卸价时，基础资料匹配、补资料及运营回传仍可接续。确认表 L/M 保持空白，日方原单价、原金额和原始公式保存在原件及原始字段证据中。遇到 `WHOLESALE_SOURCE_REQUIRED`，在授权资料中查找同批实际卸价货单，或请运营补传。用 `actual_wholesale` 补传后，程序核对箱号、商品、日文品名、数量、逐行日元金额和整票合计。已回传的批次接续计算。卸价证据记录于交付回执。

回执 `product_card.status=local_fallback` 表示线上暂不可读，本批已用已校验的本地库接续。可先核对确认表，同时在接续时重试飞书。有效更新只补可补字段。已有人工值及明确清空的内容保留。资料查无结果、查到冲突、线上读取失败分别以匹配记录、待核字段和产品卡回执为依据。

直接出表接收用户已确认、具有 A–X 原布局、明细末行日元合计和重量页的资料。历史表缺 AA 时保留 IP 待核，生成草稿，并提供本批可填写 AA 的编辑副本。已存在日方原件的批次沿用本批回传，原行保护和差异校验仍适用。

## 异常与交付

| 回执 | WorkBuddy 处理 |
|---|---|
| A 可恢复 | 短暂占用先查 `current`，再重新尝试，最多两次。保存动作已成功时按回执接续，用户还在编辑时只请保存并关闭该表。 |
| B 缺资料 | 从授权目录找回附件，或请运营补传指定文件，保留当前进度。 |
| C 业务冲突 | 提示具体字段、行或批次。保留已接受的字段，继续不依赖该冲突的工作。 |
| D 硬性阻断 | 安装文件或原件摘要不符时保留证据，校验到本机可信材料再继续。程序错误在重试后仍发生时附回执提交 Codex 修复。 |

`operator_workcopy` 是给运营编辑的副本。`draft_pending` 是带待核说明的双表，汇总和逐行原因见 `receipt`，回传字段冲突见 `review_issues`。`ready_for_operator` 表示双表业务校验通过，可交付运营。`formal_output` 用于标记正式发布状态。按 `deliverables.internal_arrival` 和 `deliverables.customs_draft` 发出对应文件。申报资料的业务交付范围是报单草稿。运营回复只写完成事项、真正要补的资料和文件链接，详细原因保留在回执或本机诊断。没有双表而有 `correction_file` 时，把该表和具体待核原因发给运营。原 Qty、卸价日元合计、出荷行、件数及箱重由程序核对，缺必要依据的结果保留草稿状态。

## 按需规则

需要字段或来源判断时，将对应 JSON 写到临时业务文件，然后用 `rules` 获取 `rules_root` 与 `required_files`，按相对路径读取。常用范围如下。

```json
{"task":"matching","action":"prepare"}
```

```json
{"task":"review_return","action":"resume","fields":["O","AA"]}
```

```json
{"task":"confirmed_delivery","action":"prepare","schemas":["arrival-confirmed-delivery/1"]}
```

本地优先查《至今报单汇总》，缺项再查其他本地资料。网站按 F04 独立核对，已有 O 或 S 的商品仍核对空白 R。飞书产品卡只作补充参考。第一阶段自动复用同品同规格历史图，下载核实的采购图片并嵌入运营确认表 E 列。数据库保留在运营电脑。

## 网站材质一轮处理

上传原件启动本批网站后台任务。只有嵌图等交表工作尚未完成才对 first_stage_in_progress 接续 resume。收到 operator_workcopy 就发 business_files 中唯一的嵌图表，回传直接 submit。无需在对话循环等待网站。运行中自动分段保存图片下载进度，在同一次调用内连续处理多段。网站后台按本批次复用运行组件，每次访问仍保存进度。首次生成时把已经核实的网站证据补入空白 R；已交付的文件继续有效。后到的证据保存在 website_material.evidence_file 指向的本批网站参考结果，独立于人工回传及双表。current 查询进度；重新启动或网络恢复后用 resume 恢复后台任务。不要把阶段结果或轻量基准作为另一份运营确认表。

按需独立补查时，使用 `material --batch <批次> --file <任务资料.json>`，由 WorkBuddy 生成 JSON。

- `{"action":"prepare","input_file":"<本批确认表>","sheet":"<实际明细页>"}` 返回 `material_task`。只识别网站材质参考列，已有值保留。
- 用 `{"action":"fetch","material_task":"<回执编号>"}` 续查。返回 `needs_external_fetch` 时，用能取得原始响应的授权工具访问，然后提交 `action:submit`、`material_task`、`request_id`、实际 `http_status`、原始 `body` 及 `final_url`。网络失败提交 `transport_error` 与状态 0。遇到短暂访问间隔按回执时间继续。
- 一轮结束以 `query_finished` 为准。七站默认按 Animate → anime-store → colleize → amiami → 1999 → JumpCS（适用编码）→ surugaya 顺查。单站打不开、身份不匹配或无材质就换下一站。查到可信材质或整轮查完就处理下一个商品。站点访问失败的原因留在回执。Animate 韩国节点可访问据使用方反馈。
- 有已查得材质时用 `{"action":"writeback","material_task":"<回执编号>"}` 生成确认表副本。仅补 R 空格，保留已有值。产品卡只作 S 列补充参考，产品卡有值的商品仍可补查网站。新会话可用 `current` 找回本批材料任务回执。

## 安装、更新及回退

维护人员解压 Skill ZIP。首次安装另解压运营资料 ZIP。用本机 Python 3.11 或更新版本启动，表格组件随包离线安装。安装和业务启动都直接运行 Python，沿用现有 Windows 执行策略。

```powershell
& '<本机 Python.exe>' -I -B -X utf8 '<Skill目录>\scripts\setup.py' --data-directory '<资料目录>' --expected-skill-manifest-sha256 '<Skill清单摘要>' --expected-data-manifest-sha256 '<资料清单摘要>'
```

默认使用当前用户的本地应用数据目录。在首次安装时可传 `--home-directory` 选择其他目录。预检返回 `ready` 后导入同一 ZIP。升级沿用当前数据目录，只需传新版 Skill 的清单摘要。库、批次和旧运行配置保留。已有在途批次仍使用其绑定的原版，新版本接收新批次。执行 `setup.py --rollback` 后重新导入对应旧 ZIP 可恢复已登记的上一版本。隔离试跑传 `--no-activate` 和独立的 `--home-directory`，验证时在启动器上指向同一目录。

在运营电脑配置可从 PATH 调用的飞书 CLI，并用有「周边商品产品卡汇总表」读取权限的账号登录。用 `product-card` 验证读取。新批次匹配前会检查线上版次，版次变化才读取并校验「产品卡明细」和「缺材质补数-20261111」，更新本地库后继续。已有批次和人工记录沿用已绑定的资料。
同批历史确认表随原件提供时，用 prepare 的 --confirmed-history 参数附上该表。程序按同批字段规则采用采购和包装依据，图片按编码、原日文、规格和 YD 核对。单独补来的已确认表仍用 confirmed_review。收到图片或网站查询进行中的回执时，由 WorkBuddy 自动 resume。所有原件和改名回传件留在本批目录。
