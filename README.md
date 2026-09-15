<div align="center">

# Credit Review Copilot

### 信贷材料智能审核与风险识别工作台

<p>证据驱动、人在回路、可审计的行业审核 Harness。<br>
把结构化事实、政策 RAG、LLM Agent 与人工复核串成一条可落地的信贷审核链路。</p>

<p>
  <a href="https://github.com/StagoMax/credit-review-copilot/stargazers"><img alt="GitHub Stars" src="https://img.shields.io/github/stars/StagoMax/credit-review-copilot?style=flat-square&logo=github&label=Stars"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/github/license/StagoMax/credit-review-copilot?style=flat-square&label=License"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-compatible-1C3C3C?style=flat-square">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-ready-6C5CE7?style=flat-square">
</p>

<p>
  <a href="#quick-start">快速开始</a> ·
  <a href="#architecture">系统架构</a> ·
  <a href="#capabilities">核心能力</a> ·
  <a href="#mcp">MCP Server</a> ·
  <a href="#docs">文档</a> ·
  <a href="#roadmap">路线图</a>
</p>

</div>

> [!IMPORTANT]
> 本项目是**审核辅助系统**，不执行自动放贷决策，也不输出通过、拒绝、额度或利率。每条正式风险都必须绑定可回查证据，最终判断由授权审核人员完成。

![信贷材料智能审核工作台：案件队列、风险证据、复核详情与审核报告](docs/assets/workbench-overview.png)

<p align="center"><sub>同一工作台内完成案件队列、风险解释、证据回查、人工复核、政策引用与报告生成。</sub></p>

---

## 为什么做这个项目

传统材料审核常被拆成字段、规则、文档检索和人工判断等孤立环节。Credit Review Copilot 以“**事实可查询、结论有证据、过程可复盘、异常交给人**”为核心，把这些环节组织成统一工作流。

<table>
  <tr>
    <td width="25%"><strong>🔎 证据可追溯</strong><br><sub>每条风险绑定 evidence_id，可回查原始字段、交易行和材料片段。</sub></td>
    <td width="25%"><strong>🧠 Agent 有边界</strong><br><sub>LLM 负责理解与解释，规则负责确定性计算，Guardrail 负责输出约束。</sub></td>
    <td width="25%"><strong>🙋 人在回路</strong><br><sub>高风险、低置信度和证据不足自动进入复核、补件与电话核验流程。</sub></td>
    <td width="25%"><strong>📊 全链路治理</strong><br><sub>Trace、评测、审计、成本、队列和模型 fallback 均可查看与复盘。</sub></td>
  </tr>
</table>

| 项目内置资产 | 当前规模 |
| --- | ---: |
| 合成审核案例 | 35 个 |
| 政策 / SOP / 监管知识源 | 26 个 |
| 可检索政策切片 | 194 个 |
| 运行入口 | Web、CLI、REST API、MCP |

<a id="capabilities"></a>

## 核心能力

| 审核工作流 | Agent 与知识 | 工程与治理 |
| --- | --- | --- |
| 跨材料一致性核验 | OpenAI-compatible LLM Agents | LangGraph-compatible Harness |
| 收入、流水、征信与用途风险 | 风险分析 / 证据 Critic / 报告 Agent | FastAPI + 后台任务队列 |
| 外部验真结果适配 | Milvus 混合检索与重排 | 批次取消、失败重试、RPM 限流 |
| 证据定位与政策引用 | 结构化风险信号驱动 RAG | Trace、审计、成本与运行指标 |
| 人审、误报、补件与重审 | Baseline / Template 确定性降级 | MCP Tools、OAuth Connection 与事件触发 |
| Markdown 审核报告 | Agent-aware 模型路由 | 合成评测与 POC 人审对比评测 |

### 设计原则

- **结构化事实不用 RAG 猜**：申请表、收入证明、流水、征信和规则命中进入 SQLite fact store，并通过受控 SQL 工具查询。
- **政策知识不硬编码进 Prompt**：政策、制度、SOP 和审核口径进入可版本化 RAG，引文保留来源和标签。
- **LLM 失败时仍可运行**：未配置模型或调用失败时，工作流回退到 baseline、模板报告和确定性证据校验，并记录原因。
- **风险结论必须可解释**：风险卡同时携带证据、政策依据、严重度、建议动作和人工复核状态。
- **隐私优先**：持久化数据仅保留已去标识化审核事实和安全来源引用；生产环境必须注入独立的假名化密钥。

<a id="architecture"></a>

## 系统架构

```mermaid
flowchart LR
    subgraph IN[进件与事实层]
        A[上游进件 / JSON / ZIP / CSV] --> B[去标识化与标准化]
        B --> C[(Run Fact Store)]
    end

    subgraph FLOW[审核 Harness]
        C --> D[确定性特征与规则]
        C --> E[Risk Analysis Agent]
        D --> E
        E --> F[Evidence Citation Critic]
        F --> G{Guardrail / Human Review}
    end

    subgraph KNOW[政策知识层]
        H[监管 / 政策 / SOP] --> I[Chunk + Embedding]
        I --> J[(Milvus / JSONL Fallback)]
        J --> E
        J --> F
    end

    subgraph OUT[交付与治理]
        G --> K[风险卡与审核报告]
        G --> L[复核 / 补件 / 电话核验]
        K --> M[Web / REST / CLI / MCP]
        L --> N[审计 / Trace / Eval / Metrics]
        K --> N
    end
```

主流程遵循清晰的职责边界：

```text
进件标准化 → 事实入库 → 特征与规则 → LLM 风险分析 → 证据质检
           → Guardrail → 人工复核 / 补件 → 报告 → 审计与评测
```

<a id="quick-start"></a>

## 快速开始

### 1. 本地运行

要求：Python 3.11+。Milvus 和真实 LLM 均为可选项，默认配置可直接用 JSONL RAG fallback 和确定性审核链路运行。

```powershell
git clone https://github.com/StagoMax/credit-review-copilot.git
cd credit-review-copilot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

python scripts/build_knowledge_base.py
uvicorn credit_review.api:app --host 127.0.0.1 --port 8010
```

打开以下地址：

- 工作台：<http://127.0.0.1:8010>
- POC 评测台：<http://127.0.0.1:8010/poc-tester>
- OpenAPI：<http://127.0.0.1:8010/docs>

### 2. Docker Compose

一条命令启动应用、Milvus、etcd 和 MinIO：

```bash
docker compose -p credit-review-copilot up -d --build
```

### 3. 运行一个案例

```powershell
credit-review run --case data/synthetic_cases/case_income_mismatch.json
```

没有安装 console script 时可使用：

```powershell
python -m credit_review.cli run --case data/synthetic_cases/case_income_mismatch.json
```

运行产物保存在 `workspace/runs/<run_id>/`：

```text
credit_review_facts.sqlite3   # 结构化事实与证据索引
traces/run_state.json         # 完整状态、Agent 元数据与 Trace
reports/report.md             # 审核报告草稿
```

<details>
<summary><strong>启用真实 LLM Agent</strong></summary>

默认不调用真实模型。项目根目录可创建 `.env`：

```env
CREDIT_REVIEW_LLM_ENABLED=1
CREDIT_REVIEW_LLM_API_KEY=your-api-key
CREDIT_REVIEW_LLM_BASE_URL=https://your-provider.example.com/v1
CREDIT_REVIEW_LLM_MODEL=your-model-name
CREDIT_REVIEW_LLM_API_MODE=chat_completions
CREDIT_REVIEW_PSEUDONYMIZATION_KEY=store-a-random-secret-in-your-secret-manager
```

也兼容 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL`。如使用 Responses API，可设置：

```env
CREDIT_REVIEW_LLM_API_MODE=responses
CREDIT_REVIEW_LLM_REASONING_EFFORT=high
```

模型路由支持 `cheap_first`、`balanced` 和 `strong_all`，也可分别配置风险分析、证据质检和报告生成模型。生产环境中，`CREDIT_REVIEW_PSEUDONYMIZATION_KEY` 必须来自密钥管理服务，且不得与 LLM API Key 共用。

</details>

<details>
<summary><strong>启用 Milvus RAG</strong></summary>

```powershell
docker compose -f docker-compose.milvus.yml up -d
python scripts/build_knowledge_base.py
python scripts/build_milvus_index.py
```

默认 embedding 为 `BAAI/bge-small-zh-v1.5`，默认 reranker 为 `BAAI/bge-reranker-base`。Milvus 未启动时，系统自动使用本地 JSONL corpus；`GET /rag/status` 会返回当前后端、模型、融合权重和 fallback 原因。

RAG 的职责是检索政策、制度、审核口径和质检知识，不替代案件事实数据库。详细设计见 [RAG 升级说明](docs/RAG_UPGRADE.md)。

</details>

<a id="mcp"></a>

## MCP Server

项目提供面向 OpenTopia Flow 的 MCP Server，只负责读取案件和执行无隐藏运行状态的确定性审核步骤。Flow Agent 负责步骤编排、知识检索、证据质检和报告生成。

```powershell
credit-review-mcp --transport stdio
```

也可以启动 Streamable HTTP：

```powershell
credit-review-mcp --transport streamable-http --host 127.0.0.1 --port 8011
```

当前 Connection 工具只有：

- 案件读取：`list_cases`、`get_credit_case`
- 事实准备：`prepare_credit_facts`
- 确定性审核：`verify_credit_sources`、`analyze_credit_cashflow`、`evaluate_credit_consistency`、`plan_credit_review_actions`

MCP 不再发布整案运行、运行历史、SQL、项目内 RAG 或报告读取接口。完整 Connection 配置和数据边界见 [MCP Server 文档](docs/MCP_SERVER.md)。

## 评测与质量保障

```powershell
# 单元与集成测试
pytest

# 35 个合成案例的审核评测
credit-review eval --cases data/synthetic_cases --output workspace/eval_report.json

# 结构化风险信号到政策引用的 RAG 评测
credit-review rag-eval --output data/rag_corpus/risk_signal_rag_eval.json

# 人工基线与 Copilot 辅助的 POC 对比摘要
credit-review poc-eval --output workspace/poc_eval_report.json
```

治理页集中展示风险识别 Precision / Recall、证据覆盖率、RAG Recall / MRR、LLM fallback、Worker 心跳、并发、限流和批次成本摘要。

> [!NOTE]
> 仓库内评测使用合成案例和演示观测，仅用于验证方法、接口与工程链路，不代表真实生产效果或信贷业务结论。

## 项目结构

```text
credit-review-copilot/
├── src/review_harness/       # 通用审核 Harness、Runner、Guardrail、LangGraph 适配
├── src/credit_review/        # 信审 Domain Pack、API、Agent、RAG、MCP、工作台
├── data/synthetic_cases/     # 35 个带风险真值的合成案例
├── data/knowledge_sources/   # 监管摘要、公开材料与明确标注的 Synthetic SOP
├── data/rag_corpus/          # 构建后的政策切片与 Benchmark
├── data/domain_packs/        # 信审领域 Manifest 与策略分类
├── scripts/                  # 知识库构建、索引、检索评测与 Benchmark
├── tests/                    # 单元测试与端到端流程测试
├── docs/                     # 产品、架构、数据、评测和生产化设计
└── workspace/                # 本地运行产物、队列数据库和模型缓存
```

<a id="docs"></a>

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [产品需求](docs/PRD.md) | 业务目标、用户、流程与功能边界 |
| [技术设计](docs/TECHNICAL_DESIGN.md) | 系统分层、数据流与服务职责 |
| [Harness 设计](docs/HARNESS_DESIGN.md) | 通用审核 Harness 的抽象与运行模型 |
| [规则 / RAG / LLM 边界](docs/RULE_RAG_LLM_BOUNDARY.md) | 三类能力的职责划分与组合方式 |
| [MCP Server](docs/MCP_SERVER.md) | Flow Tools、OAuth、事件触发与安全限制 |
| [OpenTopia Flow 全链路测试](docs/OPENTOPIA_FLOW_SENDER.md) | OAuth Connection、手工建 Flow 与案件事件发送 |
| [RAG 升级](docs/RAG_UPGRADE.md) | Milvus、Embedding、Reranker 与检索链路 |
| [生产批处理](docs/PRODUCTION_BATCHING.md) | 队列、批次、限流、成本和模型路由 |
| [评测计划](docs/EVAL_PLAN.md) | 风险、证据、检索与 Guardrail 评测 |
| [实施状态](docs/IMPLEMENTATION_STATUS.md) | 已落地能力、明确不做项与生产替换路径 |
| [技术问答](docs/TECHNICAL_QA.md) | 关键架构决策与常见问题 |

## 安全与使用边界

- 仅使用合成或已合法授权、已去标识化的数据进行开发和演示。
- 不要把真实客户材料、身份信息、征信报告、API Key 或生产密钥提交到仓库。
- Demo RBAC、SQLite 队列和 JSONL 审计适用于本地验证；生产环境应替换为企业 IAM、数据库、对象存储、密钥管理与集中审计设施。
- OCR、电子票据验真、身份二要素、工商、司法和多头借贷能力在本项目中是上游适配层，不重复建设专业平台。
- 本项目不构成信贷政策、法律、合规或自动化审批建议。

<a id="roadmap"></a>

## 路线图

- [x] 证据驱动审核 Harness 与信审 Domain Pack
- [x] Web 工作台、REST API、CLI 与运行历史
- [x] 结构化事实层、受控 SQL 与证据回查
- [x] LLM 风险分析、证据 Critic、报告 Agent 与确定性降级
- [x] Milvus RAG、混合检索、Reranker 与离线评测
- [x] 人工复核、补件重审、批次队列、审计与治理中心
- [x] MCP Tools、OAuth、事件触发、stdio 与 Streamable HTTP
- [ ] PostgreSQL / 对象存储 / 企业 IAM 生产适配
- [ ] GPU 或 ONNX Reranker 服务与跨请求缓存
- [ ] 多产品、多地区、多版本政策治理与灰度发布
- [ ] 真实人工质检标签闭环与持续评测流水线

进度与取舍详见 [实施状态](docs/IMPLEMENTATION_STATUS.md) 和 [Roadmap](docs/ROADMAP.md)。

## 参与贡献

Issue、功能建议和 Pull Request 都欢迎。提交前请：

1. 保持 Harness 与 `credit_review` Domain Pack 的职责边界。
2. 为新增行为补充或更新测试。
3. 运行 `pytest` 并确保 `git diff --check` 通过。
4. 不提交真实信贷材料、个人敏感信息、密钥或本地运行产物。

如需讨论设计，请在 [GitHub Issues](https://github.com/StagoMax/credit-review-copilot/issues) 中说明使用场景、预期行为和安全边界。

## License

本项目基于 [MIT License](LICENSE) 开源。

---

<div align="center">
  <sub>Built for evidence-grounded, human-in-the-loop credit review.</sub>
</div>
