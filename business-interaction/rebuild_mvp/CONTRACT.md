# MVP公共接口索引

本文件只定义接口归属，不重复业务规则；执行规则由references/rule-catalog.json唯一登记，不因03-B重解释旧数据。
内部入口business-interaction/run.py，workflow=rebuild_mvp_v1；日常仅经03-A可信宿主及固定绑定调用。
prepare/current/resume返回task_id、status、step、business_files、summary、issues、error、next_action。
review_return继续revision/reference_sha256和reviewed_source；数量v2见QUANTITY_V2_CONTRACT.md，价格v2见PRICE_TAX_V2_CONTRACT.md；旧箱重/双表见LOGISTICS_CONTRACT.md、DUAL_PROJECTION_CONTRACT.md。
既有错误码、检查点及公共保护由COMMON和程序执行。v1/v2独立，新v2不进入旧箱重/双表。
新增arrival-sop-catalog/1、arrival-task-sop-map/1和arrival-sop-load-plan/1不增加业务字段、计算或回传权限。
原接口全文和历史列义见源码根docs/history/03B/business-interaction/rebuild_mvp/CONTRACT.md，旧冻结任务仍用原接口。批准快照仅作来源证据，不竞争默认执行权威。
