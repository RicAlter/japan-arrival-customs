---
name: japan-arrival-matching-mvp
description: "日本到货重建：按可信绑定调用程序，依规则清单分阶段交付。"
---

使用可信宿主及包外固定摘要核验发布、Python和runtime绑定；缺绑定或预检失败交开发，不改配置、回退旧Skill或直接调用内部run.py。
先由resolve-rules按任务、动作、schema和字段取得[规则清单](references/task-sop-map.json)所需文件；范围不明先待补，不读全部SOP或历史正文。
参数见[发布接口](RELEASE_INTERFACE.md)；仅用scripts/launch-verified.ps1及包外binding摘要调用prepare/current/resume；current看状态，resume续未完成部分。按状态、错误和business_files交付，partial不是失败或业务批准。
requests中name_search_query只回传带来源的中文检索词，经responses续做，不提交模型业务结论。
收到已确认运营表并需最终双表时选择confirmed_delivery。
遵守授权；不自行恢复暂停业务、查询下载，不安装、迁库、整批重算或启动后续开发。当前隔离候选未采纳，真实Agent加载验收另行开展。
