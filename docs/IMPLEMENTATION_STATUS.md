# P0-P2 功能实施状态

本文记录当前作品集版本已经落地的生产化切片，避免把项目误讲成“银行全栈系统”。

## 已完成的 P0-P2 能力

### 1. 进件系统导入适配器

- 新增标准 case schema：`credit_review_case_v2`，仅保留已去标识化审核事实和安全来源引用。
- 支持标准 JSON、上游 case payload、ZIP、CSV 银行流水、TXT/MD 摘要导入。
- Excel 和文本层 PDF 通过可选解析库接入；扫描件 OCR 不作为本项目主线。
- 导入后的案件写入 `data/imported_cases/`，并进入工作台案件队列。

### 2. 补件闭环

- 风险点和复核任务可标记为确认、误报、需补件、处理中、已核实、关闭。
- 工作台支持补件材料回收。
- 补件会生成补件版 case，并触发重新审核。
- 原案件和补件版案件通过 `metadata.source_case_id` 关联。

### 3. 评测产品化

- 新增 `/eval/summary` 和 `/eval/cases`。
- 工作台新增独立“治理”页，评测、审计、RAG 检索测试和系统运行状态不再混在单案复核详情中。治理页展示：
  - 风险识别 Precision/Recall。
  - 证据引用覆盖率。
  - RAG Recall/MRR。
  - LLM fallback rate。
  - Worker 心跳、并发、限流状态。
- 当前评测基于合成案例标签和历史运行结果；生产环境应接入人工质检标签。

### 4. 生产批量处理增强

- 持久化 SQLite 队列已支持批次、任务、事件分表。
- 支持单任务取消、批次取消、只重试失败任务。
- 支持 worker 心跳。
- 支持 `CREDIT_REVIEW_PROVIDER_RPM` 粗粒度限流。
- 批次详情展示 LLM 调用次数、估算 tokens、模型列表和平均耗时。

### 5. 轻量 RBAC 与审计

- Demo 使用请求头模拟 `operator` / `role`。
- 新增 `/auth/session` 展示当前模拟权限。
- 新增 `/audit` 查询审计日志。
- 案件导入、人审反馈、补件回收、补件重审、批次启动、取消、重试都会写入 JSONL 审计日志。

## 明确不做或只做适配层

- 不做借款人 App 或完整上传端。
- 不做重 OCR 平台。
- 不做电子票据二维码验真系统。
- 不做银行核心信贷系统。
- 不做 Java 微服务大工程。
- 不做自动通过/拒绝/额度/利率决策。

## 生产替换路径

- `data/imported_cases/` -> PostgreSQL case/material tables + 对象存储。
- SQLite job store -> PostgreSQL / Redis / Temporal。
- Demo header RBAC -> 企业 IAM/SSO。
- 本地 JSONL 审计 -> PostgreSQL audit table + SIEM/日志平台。
- 本地估算成本 -> 模型网关真实 token/cost。
- CSV/TXT 轻解析 -> 上游 OCR/影像/流水验真平台结构化结果。
