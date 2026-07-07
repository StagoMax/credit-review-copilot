# 生产级批量审核与模型路由设计

## 目标

本项目当前补齐的是“可演示、可测试、可迁移”的生产化基础，而不是一次性堆满企业基础设施。

核心目标：

- 支持一批案件进入后台队列，避免前端同步等待。
- 支持 100 个左右案件的批量处理演示，通过 worker 并发逐步消化。
- 审核记录、批次、任务、事件全部落盘，服务重启后可以恢复排队任务。
- LLM 调用走 agent-aware 模型路由，默认便宜模型优先，必要时可给风险分析 agent 单独配置更强模型。
- 保持“信审员 Copilot”边界：系统输出风险提示、证据链、政策引用和复核建议，不输出自动审批结论。

## 当前实现

### 持久化队列

当前使用 SQLite 实现本地持久化任务队列：

- 默认路径：`workspace/jobs/review_jobs.sqlite3`
- 可配置：`CREDIT_REVIEW_JOB_DB`
- 队列表：
  - `review_batches`：批次状态、总数、完成数、失败数、模型 profile。
  - `review_jobs`：单个案件任务、状态、重试次数、结果 JSON、运行成本摘要。
  - `review_job_events`：任务事件流，用于前端展示“正在解析、RAG 检索、风险分析、报告生成”等过程。

这不是最终企业架构，但表结构刻意按 PostgreSQL 可迁移方式设计：批次、任务、事件分离，状态字段显式，任务结果和审计事件可追溯。

### 后台 Worker

API 启动时会启动 `ReviewJobWorkerPool`：

- 并发数：`CREDIT_REVIEW_WORKER_CONCURRENCY`，默认 `4`。
- 单个 worker 从队列 claim `queued` 任务，置为 `running`。
- 任务完成后保存：
  - `workspace/runs/<run_id>/traces/run_state.json`
  - `workspace/runs/<run_id>/reports/report.md`
  - `workspace/runs/run_index.json`
  - `review_jobs.result_json`
- 服务重启时，处于 `running` 的任务会恢复为 `queued`。

### API

新增接口：

- `GET /queue/status`：查看 worker、队列和批次概况。
- `POST /batches`：创建批量审核任务。
- `GET /batches`：查看最近批次。
- `GET /batches/{batch_id}`：查看单个批次进度。
- `GET /batches/{batch_id}/jobs`：查看批次内任务。
- `POST /jobs/{job_id}/retry`：失败任务重试。
- `POST /jobs/{job_id}/cancel`：取消尚未开始的任务；运行中任务记录取消请求，不强杀模型调用。
- `POST /batches/{batch_id}/cancel`：批次级取消，将 queued 任务置为 cancelled。
- `POST /batches/{batch_id}/retry-failed`：只重试 failed 任务，不影响已完成任务。

`POST /runs/{case_id}/jobs` 也已经切到同一个持久化队列，不再只依赖进程内存。

### 工作台

工作台新增“批次”视图：

- 案件页可对当前筛选结果发起批量审核。
- 批次页显示总任务、完成、运行、排队、失败。
- 单个 job 显示 case_id、run_id、耗时、模型 profile、失败原因、取消和重试按钮。
- 批次详情展示 LLM 调用次数、估算 prompt tokens、使用模型和平均耗时。
- 正在运行的任务会被定时刷新。

## 模型路由

当前 LLM 仍然使用 OpenAI-compatible API，但新增 agent-aware routing：

通用配置：

```env
CREDIT_REVIEW_LLM_ENABLED=1
CREDIT_REVIEW_LLM_API_KEY=...
CREDIT_REVIEW_LLM_BASE_URL=https://your-provider.example.com/v1
CREDIT_REVIEW_LLM_MODEL=base-model
CREDIT_REVIEW_LLM_PROFILE=cheap_first
```

可选成本路由：

```env
CREDIT_REVIEW_LLM_CHEAP_MODEL=cheap-model
CREDIT_REVIEW_LLM_STRONG_MODEL=strong-model
CREDIT_REVIEW_LLM_PROFILE=balanced
```

可选 agent 专属模型：

```env
CREDIT_REVIEW_LLM_RISK_MODEL=strong-risk-model
CREDIT_REVIEW_LLM_CRITIC_MODEL=cheap-critic-model
CREDIT_REVIEW_LLM_REPORT_MODEL=cheap-report-model
```

路由优先级：

1. agent 专属模型优先。
2. `strong_all`：全部使用 strong model。
3. `balanced`：风险分析 agent 优先 strong model，证据质检和报告默认 cheap model。
4. `cheap_first`：全部优先 cheap model。
5. 未配置 cheap/strong 时使用 `CREDIT_REVIEW_LLM_MODEL`。

这对应真实企业里的 model gateway 思路：不是所有步骤都用最贵模型，而是按任务风险、输出价值和成本约束路由。

## 为什么暂不做完整生产基础设施

现在不直接上完整多用户容器沙箱、Temporal、Kubernetes、PostgreSQL、Redis、对象存储，是为了控制开发速度和作品聚焦。

当前作品最该展示的是：

- 行业审核 workflow。
- 证据驱动 harness。
- RAG 政策引用。
- LLM 负责跨材料推理和报告组织。
- 批量处理、持久化队列、失败重试和可观测事件流。

生产替换路径很清晰：

- SQLite job store -> PostgreSQL job store。
- 进程内 ThreadPool -> Celery/RQ/Temporal/Argo Workflows。
- 本地 `workspace/runs` -> S3/MinIO/OSS + PostgreSQL 元数据。
- 单机 worker -> Kubernetes HPA + 限流队列。
- 直接调用 LLM provider -> 企业 model gateway，统一鉴权、限流、审计、成本分摊。

## 面试讲法

可以这样解释：

> 我没有把项目做成单次请求的 demo，而是补了一个持久化批处理层。信贷审核在真实业务里是队列型工作，案件会按批次进入审核池，后台 worker 按并发和模型预算逐步处理。每个任务有状态、事件流、运行结果和失败重试。LLM 不直接审批，只作为风险分析、证据质检和报告生成 agent；模型层做 cheap-first/balanced 路由，避免所有步骤都用昂贵模型。

## 后续生产增强

下一步如果继续做，优先级建议：

1. PostgreSQL job adapter：把当前 SQLite 队列表平移到 PostgreSQL。
2. 暂停/恢复：支持批次级暂停和恢复。
3. 精细速率限制：按模型 provider 的 TPM/RPM、不同 agent 和不同模型分别限流。
4. 真实成本统计：接入模型网关返回的 prompt tokens、completion tokens、单任务成本和批次成本。
5. Worker 心跳回收：超过心跳时间的 running job 自动回收。
6. 权限模型：从 Demo header RBAC 迁移到企业 IAM/SSO，区分信审员、复核员、管理员。
