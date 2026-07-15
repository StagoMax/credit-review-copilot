# 信贷材料智能审核与风险识别 Copilot

这是一个 **证据驱动的行业审核 harness** MVP。当前实现以信贷材料审核为第一个 `credit_review` domain pack，演示如何用可复用 harness 承载材料解析、字段抽取、流水分析、跨材料核验、政策引用、风险质检、人工复核中断和报告生成。

核心边界：

- 不做自动放贷模型。
- 不输出审批通过/拒绝/额度/利率。
- 不做通用 coding harness。
- 不做完整多用户容器沙箱。
- 每条正式风险必须绑定证据。

## 快速运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .[dev]
python scripts/build_knowledge_base.py
python -m credit_review.cli run --case data/synthetic_cases/case_income_mismatch.json
python -m credit_review.cli eval --cases data/synthetic_cases --output workspace/eval_report.json
pytest
```

如果暂时不安装依赖，核心 CLI 和测试仍尽量只依赖标准库运行；安装依赖后可启动 API：

```powershell
uvicorn credit_review.api:app --host 127.0.0.1 --port 8010
```

如果本机有 Docker/WSL Docker，可以一条命令启动 app + Milvus：

```powershell
wsl bash -lc "cd '/mnt/j/Project/信贷审核助手' && docker compose -p credit-review-copilot up -d --build"
```

启动后访问：

```text
http://127.0.0.1:8010
```

## 目录

- `src/review_harness/`：通用证据驱动审核 harness。
- `src/credit_review/`：信审 domain pack 和 CLI/API。
- `data/synthetic_cases/`：合成信审材料包。
- `data/imported_cases/`：从上游进件系统或材料文件导入后生成的标准 case。
- `tests/`：harness 与信审流程测试。
- `docs/`：项目规划、技术方案、数据方案、评测方案和 harness 设计。

## 当前 MVP 能力

- LangGraph-compatible harness：显式 state、节点顺序、trace event、artifact、guardrail。
- LangGraph adapter：同一批节点可以编译为 LangGraph app。
- Credit review domain pack：申请表、收入证明、银行流水、征信摘要、外部系统核验结果。
- 风险识别：收入证明与工资流水不一致、贷前快进快出、征信负债压力、用途不匹配、电子票据/流水/身份等外部核验异常。
- 证据链：每条风险绑定 `evidence_id`，报告引用证据原文。
- 案件队列工作台：按案件状态筛选搜索，点击案件展示该案件最新历史记录，运行中在风险复核区显示节点流、转圈和计时。
- 外部核验适配层：接收生产系统已有的身份二要素、流水验真、电子票据二维码、工商、司法、多头借贷等接口返回，不把 Copilot 重点放在重复 OCR/验真上。
- 结构化事实层：每个 run 生成独立 SQLite fact store，保存案件、材料、字段、流水行、征信摘要、风险点和政策引用；schema 按 PostgreSQL 可迁移方式设计。
- 受控 SQL 工具：workflow 通过 `CreditFactTools` 查询申请表、收入证明、工资流水统计、快进快出交易和证据原文，避免用 RAG 处理结构化事实。
- OpenAI-compatible LLM Agents：配置 key/base URL 后，`risk_analysis_agent` 会基于事实层、证据链、baseline 风险和 RAG 政策输出结构化风险卡；`evidence_citation_critic_agent` 会检查风险描述是否被 evidence_id 和 policy_id 支撑；`report_agent` 会基于最终风险卡生成审核报告。未配置或失败时回退到 baseline/template/确定性证据校验并记录 fallback 原因。
- Guardrails：风险必须有证据，报告不得包含自动审批结论。
- Human review：高风险或证据不足触发人工复核请求，并生成补件任务、电话核验问题；人审确认、误报、补件、任务状态会追加到 JSONL 审计日志。
- 进件导入适配器：支持标准 JSON、ZIP、CSV 流水、TXT/MD 摘要导入，统一转为 `credit_review_case_v2` 标准 case；持久化内容仅保留已去标识化审核事实和 `source_document_ref`，不保留原始文件名或全文材料；定位是接银行/消金已有进件系统，不是借款人上传端。
- 补件闭环：风险点可转补件，工作台支持导入补件材料并生成补件版案件进入重审队列。
- 生产批次控制：支持批次取消未开始任务、只重试失败任务、worker 心跳、provider RPM 粗粒度限流和批次成本摘要。
- 治理中心：工作台将评测、审计、RAG 检索测试和系统运行指标从案件复核详情中拆出，集中展示风险识别 Precision/Recall、证据覆盖率、RAG Recall/MRR、LLM fallback 和 worker 指标。
- POC 人审对比评测：治理页支持展示 10 个样例案件下人工基线与 Copilot 辅助的耗时、报告生成时间、风险召回、证据正确率、人审采纳率、RAG top-k 和失败修复前后指标；样例数据仅用于演示评测方法，不代表真实生产结论。
- 轻量 RBAC/审计：Demo 通过请求头模拟 operator/role，案件导入、人审、批次、补件重审等关键动作写入 JSONL 审计日志。
- Eval：输出 precision、recall、guardrail failures、trace event 数量、证据覆盖率、外部核验异常数、复核任务数、电话核验问题数。

## API

```powershell
uvicorn credit_review.api:app --host 127.0.0.1 --port 8010
```

- `GET /`：直接打开审核工作台。
- `GET /health`
- `GET /cases`
- `POST /cases/import`
- `POST /cases/import/file`
- `POST /cases/{case_id}/supplements`
- `POST /cases/{case_id}/supplements/jobs`
- `GET /policies`
- `GET /rag/status`
- `GET /rag/search?q=收入证明高于工资流水&tags=income,statement`
- `GET /rag/eval`
- `GET /llm/status`
- `POST /runs/sample`
- `POST /runs/{case_id}`
- `POST /runs/{case_id}/jobs`
- `GET /jobs/{job_id}`
- `POST /jobs/{job_id}/cancel`
- `POST /jobs/{job_id}/retry`
- `GET /queue/status`
- `POST /batches`
- `GET /batches`
- `GET /batches/{batch_id}`
- `GET /batches/{batch_id}/jobs`
- `POST /batches/{batch_id}/cancel`
- `POST /batches/{batch_id}/retry-failed`
- `GET /eval/summary`
- `GET /eval/cases`
- `GET /poc-eval/summary`
- `POST /poc-eval/observations`
- `GET /audit`
- `GET /auth/session`
- `GET /ops/metrics`
- `GET /runs/{run_id}/facts`
- `POST /runs/{run_id}/sql`
- `GET /runs/{run_id}/evidence/{evidence_id}`
- `GET /cases/{case_id}/history`
- `GET /history`
- `GET /history/{run_id}`
- `GET /history/{run_id}/report`
- `GET /history/{run_id}/json`
- `POST /runs/{run_id}/risks/{risk_id}/review`
- `POST /runs/{run_id}/review-tasks/{task_id}`

当前工作台已在本地服务中可用：

```text
http://127.0.0.1:8010
```

## LLM Agent 配置

默认不开启真实 LLM，避免误调用和测试不稳定。默认 API 模式是 `chat_completions`，适合大多数 OpenAI-compatible 服务：

可以在项目根目录创建 `.env`，系统启动时会自动读取；真实系统环境变量优先级更高，不会被 `.env` 覆盖。

`.env` 示例：

```env
CREDIT_REVIEW_LLM_ENABLED=1
CREDIT_REVIEW_LLM_API_KEY=your-api-key
CREDIT_REVIEW_PSEUDONYMIZATION_KEY=store-a-random-secret-in-your-secret-manager
CREDIT_REVIEW_LLM_BASE_URL=https://your-provider.example.com/v1
CREDIT_REVIEW_LLM_MODEL=your-model-name
CREDIT_REVIEW_LLM_API_MODE=chat_completions
```

也可以临时用 PowerShell 环境变量：

```powershell
$env:CREDIT_REVIEW_LLM_ENABLED="1"
$env:CREDIT_REVIEW_LLM_API_KEY="your-api-key"
$env:CREDIT_REVIEW_PSEUDONYMIZATION_KEY="a-random-secret-from-your-secret-manager"
$env:CREDIT_REVIEW_LLM_BASE_URL="https://your-provider.example.com/v1"
$env:CREDIT_REVIEW_LLM_MODEL="your-model-name"
uvicorn credit_review.api:app --host 127.0.0.1 --port 8010
```

`CREDIT_REVIEW_PSEUDONYMIZATION_KEY` 用于生成稳定假名。开发环境未设置时会使用进程内临时密钥并在案件隐私元数据中标记；生产环境必须通过密钥管理服务注入随机密钥，且不得与 LLM API Key 共用。

如果使用官方 OpenAI Responses API 或兼容 Responses API 的服务，并希望启用官方 reasoning effort，增加：

```powershell
$env:CREDIT_REVIEW_LLM_API_MODE="responses"
$env:CREDIT_REVIEW_LLM_REASONING_EFFORT="high"
```

兼容变量：

- `OPENAI_API_KEY`
- `OPENAI_BASE_URL`
- `OPENAI_MODEL`

`CREDIT_REVIEW_LLM_API_MODE` 支持 `chat_completions` 和 `responses`。只有 `responses` 模式会按官方格式发送 `reasoning: {"effort": "high"}`；`chat_completions` 模式不会发送 `reasoning_effort`，避免严格兼容服务报未知参数。

`CREDIT_REVIEW_LLM_REASONING_EFFORT` 是可选项，支持 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`，也支持中文别名 `无`、`低`、`中`、`高`、`超高`。不是所有模型都支持所有档位；如果服务报参数不支持，删掉这一行或改成服务支持的档位。

工作台右侧 `LLM 状态` 可查看是否启用；运行案例后 `报告` 页会显示 `llm_report_generation.used`、模型名和 fallback 原因。

运行案例后还可以点击 `风险Agent`，查看：

- `llm_risk_analysis.used`
- `fallback_used`
- LLM 输出的候选风险数
- merge 后 accepted/rejected 数
- 最终风险卡的来源是否包含 `llm_risk_analysis_agent`

点击 `证据Critic` 可以查看：

- 每条风险的 `evidence_grounded`
- `policy_grounded`
- `unsupported_claims`
- `needs_human_review`
- 质检智能体的 `critic_comment`

## 数据规模

- `data/synthetic_cases/`：35 个合成案例，用于测试流程和演示案件队列；包括正常、收入不一致、贷前快进快出、征信负债压力、用途不匹配、外部票据核验异常、系统核验通过但业务逻辑可疑和组合风险。
- `data/knowledge_sources/`：26 个知识源，包括公开监管摘要、征信解读摘要、公开产品材料归纳和明确标注的 synthetic SOP。
- `data/rag_corpus/credit_policy_corpus.jsonl`：由脚本构建的 194 个 RAG chunks，覆盖个人贷款、流动资金贷款、小微经营、消费金融、固定资产贷款、征信合规、申请受理、材料清单、收入核验、流水异常、用途核验、反欺诈、电话核验、资产担保、贷后预警、报告规范和 RAG 治理。
- `data/rag_corpus/build_report.json`：知识库构建质量报告，包含来源数、chunk 数、去重数、chunk 长度、缺失元数据和标签分布。
- `data/rag_corpus/rag_benchmark.json`：RAG 性能与质量评测报告，包含 embedding 吞吐、Milvus 向量召回延迟、reranker 延迟、端到端延迟和检索准确率。
- `data/rag_eval/credit_retrieval_eval.json`：RAG 检索评测问题。
- `data/rag_eval/risk_signal_policy_eval.json`：结构化风险信号到政策引用的评测集，用于验证 `risk_code/rule_id/feature_values` 驱动的 RAG 是否优于纯文本检索基线。
- `data/domain_packs/credit_review/domain.yaml`：信审 domain pack manifest。
- `workspace/runs/<run_id>/credit_review_facts.sqlite3`：单次审核运行的结构化事实库，可用于受控 SQL 查询、证据回查、风险复盘和后续迁移 PostgreSQL。
- `workspace/runs/<run_id>/traces/run_state.json`：完整审核状态快照，包含风险卡、证据、policy refs、agent metadata、guardrail、人审请求和 trace。
- `workspace/runs/<run_id>/reports/report.md`：该次运行生成的审核报告。
- `workspace/runs/run_index.json`：最近运行索引，供工作台 `历史` 按钮回看。

重建知识库：

```powershell
python scripts/build_knowledge_base.py
python scripts/build_milvus_index.py
python scripts/evaluate_retrieval.py
python scripts/evaluate_risk_signal_rag.py
python scripts/benchmark_rag.py
python -m credit_review.cli poc-eval --output workspace/poc_eval_report.json
```

## Milvus RAG

RAG 的源文档和切片仍保存在 `data/knowledge_sources/` 与 `data/rag_corpus/credit_policy_corpus.jsonl`，Milvus 负责向量索引和检索存储。这里的 RAG 定位是规模化政策、制度、审核口径、培训材料和质检案例的“政策记忆与引用层”；案件字段、流水交易、征信摘要、规则命中和人工反馈等结构化事实应进入 PostgreSQL/SQL 工具，不用 RAG 替代数据库查询。

小规模 Demo 或单产品场景可以把核心口径作为 policy pack 直接放进上下文；当政策库扩大到多产品、多地区、多版本、多来源时，再由 Milvus RAG 做召回、重排、引用和版本追踪。

当前检索链路：

```text
source registry -> markdown cleaning -> heading/sentence chunking
-> content hash dedup -> metadata/tag reason enrichment
-> BGE sentence-transformers embedding
-> Milvus vector index
-> vector topK + tag/keyword hybrid rank features
-> cross-encoder reranker
-> fused final rank score
-> policy citation explanation
```

Windows 下 `milvus-lite` 不可用，因此本项目默认连接真实 Milvus 服务：

```powershell
docker compose -f docker-compose.milvus.yml up -d
python scripts/build_milvus_index.py
```

如果使用当前这台机器的 WSL Docker，可以直接运行：

```powershell
.\scripts\start_milvus_wsl.ps1
```

启动后可检查：

```powershell
Invoke-RestMethod http://127.0.0.1:8010/rag/status
```

当前机器如果没有 Docker，可以连接远程 Milvus：

```powershell
$env:MILVUS_URI="http://your-milvus-host:19530"
$env:MILVUS_COLLECTION="credit_policy_chunks"
python scripts/build_milvus_index.py
```

未启动 Milvus 时，系统会在 `/rag/status` 显示 `jsonl_fallback`，用于本地开发和测试；生产/正式演示应启动 Milvus 并看到 `active_backend=milvus`。

默认 embedding 使用 `BAAI/bge-small-zh-v1.5`，维度 512。当前 reranker 已启用 `BAAI/bge-reranker-base`；如果本地权重不可用，会启用已缓存的 `cross-encoder/ms-marco-MiniLM-L2-v2` 作为可运行神经重排兜底，最后才 fallback 到 metadata/lexical reranker。`/rag/status` 会显示当前 reranker、候选模型、融合权重和 `fallback_reason`。

当前本机 CPU benchmark：BGE embedding 约 21.61 docs/s；Milvus 向量召回 P50 约 50.58ms；BGE reranker 对 40 个候选约 7.89s；端到端 RAG P50 约 7.03s。这个结果说明 Demo 的主要瓶颈在 CPU cross-encoder rerank，生产化应改为 GPU/ONNX rerank 服务、减少候选数或异步缓存。

RAG 升级细节见 [docs/RAG_UPGRADE.md](docs/RAG_UPGRADE.md)。

## 说明

当前版本先用合成结构化材料和进件导入适配器验证 harness 与信审 workflow。OCR/PDF 扫描件识别不作为主线，真实生产中通常由影像/OCR/验真平台返回结构化结果，Copilot 重点处理跨材料一致性、风险解释、证据引用、政策匹配、人审补件闭环和批量运行治理。

## 生产化补充

当前版本已经补齐持久化批量审核队列、后台 worker、批次工作台、失败任务重试、批次取消、运行事件流、worker 心跳、粗粒度 provider RPM 限流、成本摘要和 agent-aware 模型路由。批量任务默认落盘到 `workspace/jobs/review_jobs.sqlite3`，可通过 `CREDIT_REVIEW_WORKER_CONCURRENCY` 调整并发，通过 `CREDIT_REVIEW_PROVIDER_RPM` 控制每分钟启动任务数。

新增 API 包括：

- `GET /queue/status`
- `POST /batches`
- `GET /batches`
- `GET /batches/{batch_id}`
- `GET /batches/{batch_id}/jobs`
- `POST /jobs/{job_id}/retry`
- `POST /jobs/{job_id}/cancel`
- `POST /batches/{batch_id}/cancel`
- `POST /batches/{batch_id}/retry-failed`

模型路由支持 `cheap_first`、`balanced`、`strong_all` 三种 profile，并支持 `CREDIT_REVIEW_LLM_RISK_MODEL`、`CREDIT_REVIEW_LLM_CRITIC_MODEL`、`CREDIT_REVIEW_LLM_REPORT_MODEL` 分别覆盖风险分析、证据质检和报告生成 agent。

详细设计见 [docs/PRODUCTION_BATCHING.md](docs/PRODUCTION_BATCHING.md)。
