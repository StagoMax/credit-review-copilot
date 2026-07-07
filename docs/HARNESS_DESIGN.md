# 证据驱动的行业审核 Harness 设计

## 1. 定位

本项目不做通用 coding harness，也不复刻 Codex、Claude Code、Trae、Cursor 这类代码代理产品。目标是抽象一个面向政务、金融、医疗等行业审核场景的“证据驱动审核 harness”，用于承载复杂业务工作流、多 agent 分工、证据追踪、人审复核、trace/replay 和评测。

信贷材料智能审核 Copilot 是第一个 domain pack，用来验证 harness 是否能处理真实业务中的材料理解、跨材料核验、政策 RAG、风险解释和审核报告生成。

## 2. 设计原则

- Evidence-first：agent 不能只输出结论，所有正式风险、审核意见和报告段落必须绑定证据。
- Workflow-first：行业审核流程以可控工作流为主，局部使用 agentic 推理，不做完全自由的 agent swarm。
- Domain-pack：通用 harness 不包含行业规则，金融、政务、医疗分别以 domain pack 方式提供 schema、prompt、tools、RAG 知识库、报告模板和评测集。
- Human-in-the-loop：高风险结论、证据不足、政策冲突、报告导出前均可进入人工复核。
- Traceable：每次 run 都记录状态、工具调用、模型输入输出摘要、证据引用、guardrail 结果和人工反馈。
- Replayable：同一材料、同一配置、同一模型版本应能回放关键步骤，支持失败复盘和评测对比。
- Sandbox-lite：第一阶段只做任务级 workspace、工具白名单、只读材料区和可写产物区，不做完整多用户容器沙箱。

## 3. 为什么使用 LangGraph

LangGraph 适合作为本 harness 的工作流 runtime，因为它提供显式 state、nodes、edges、持久化 checkpoint、人审中断和长流程编排能力。行业审核流程通常不是一次性问答，而是“解析材料 -> 抽取事实 -> 检索政策 -> 多角色分析 -> 质检 -> 人审 -> 报告”的可恢复流程。

本项目采用 workflow-first，而不是 agent swarm-first。多 agent 只在专业分工明确、上下文需要隔离、输出需要独立质检时使用，并作为 LangGraph 节点或子图运行。

参考：

- LangGraph overview: https://docs.langchain.com/oss/python/langgraph/overview
- LangGraph Graph API: https://docs.langchain.com/oss/python/langgraph/graph-api
- LangGraph persistence: https://docs.langchain.com/oss/python/langgraph/persistence
- LangChain multi-agent patterns: https://docs.langchain.com/oss/python/langchain/multi-agent

## 4. 分层架构

```text
Domain App: 信审 Copilot / 政务审核 / 医疗审核
  -> Domain Pack
       -> schema
       -> prompts
       -> tools
       -> RAG corpus
       -> report templates
       -> eval cases
  -> Evidence-driven Review Harness
       -> LangGraph runner
       -> state schema
       -> tool registry
       -> evidence store
       -> artifact workspace
       -> guardrails
       -> human review interrupts
       -> trace / replay
       -> eval runner
  -> Infrastructure
       -> FastAPI
       -> PostgreSQL + Milvus
       -> file storage
       -> optional Redis worker queue
```

## 5. Harness 核心模块

### 5.1 Graph Runner

负责加载 domain pack，创建 LangGraph `StateGraph`，执行审核流程，并将每个节点输出合并到统一 run state。

职责：

- 初始化 run。
- 调用节点和工具。
- 写入 checkpoint。
- 处理中断和恢复。
- 输出最终 artifacts。

### 5.2 State Schema

所有 agent 和工具共享一个显式 state，而不是依赖隐式聊天历史。

核心字段：

```json
{
  "run_id": "run_001",
  "case_id": "case_001",
  "domain": "credit_review",
  "documents": [],
  "extracted_facts": {},
  "evidence_spans": [],
  "risk_candidates": [],
  "policy_refs": [],
  "guardrail_results": [],
  "human_review_requests": [],
  "report_draft": null,
  "artifacts": [],
  "trace_events": []
}
```

### 5.3 Tool Registry

工具必须声明输入、输出、权限、是否可写、是否需要证据回传。

第一阶段工具：

- `parse_document`：解析 PDF、图片、Excel、CSV。
- `extract_fields`：结构化抽取申请表、收入证明、征信摘要字段。
- `analyze_statement`：计算流水指标和异常候选。
- `retrieve_policy`：从行业政策库中检索审核口径。
- `lookup_evidence`：根据 evidence_id 获取原文、页码、行号。
- `validate_risk`：检查风险是否有证据和政策依据。
- `draft_report`：生成审核报告草稿。
- `request_human_review`：触发人工复核中断。

### 5.4 Evidence Store

Evidence Store 是 harness 的核心，不是普通日志。

每个证据包含：

- evidence_id。
- document_id。
- document_type。
- page / row / bbox。
- text_excerpt。
- parsed_value。
- confidence。
- produced_by。
- source_hash。

规则：

- 正式风险点必须引用 evidence_id。
- 报告段落必须能回溯到风险点或证据。
- 模型不得把改写后的文本当作原始证据。
- 证据不足时只能输出“建议核实”。

### 5.5 Artifact Workspace

每个 run 拥有独立 workspace：

```text
workspace/
  runs/
    run_001/
      inputs/
      parsed/
      evidence/
      reports/
      traces/
```

第一阶段不做完整容器沙箱，但采用以下隔离：

- `inputs/` 只读。
- `reports/`、`traces/` 可写。
- 工具只能访问当前 run workspace。
- 禁止任意 shell 执行。
- 工具调用必须经过 registry。

### 5.6 Guardrails

Guardrails 分为三类：

- Evidence guardrail：风险点和报告段落必须有证据。
- Decision guardrail：禁止输出“审批通过”“拒绝放款”“建议放款”等自动决策。
- Policy guardrail：政策引用必须来自 RAG 检索结果，不得臆造条款。

### 5.7 Trace / Replay

每次 run 记录：

- graph_version。
- domain_pack_version。
- prompt_version。
- model_name。
- model_config。
- node 输入摘要。
- node 输出。
- tool calls。
- evidence ids。
- guardrail results。
- human feedback。

Replay 用于：

- 复盘失败案例。
- 比较 prompt 或模型版本。
- 生成评测报告。
- 面试展示 harness 的工程价值。

### 5.8 Eval Runner

Eval Runner 不只评估最终答案，还评估 workflow。

评测维度：

- 节点完成率。
- 工具调用正确率。
- 证据引用正确率。
- 风险召回率。
- guardrail 拦截率。
- 人审采纳率。
- replay 一致性。

## 6. 信审 Domain Pack

信审 domain pack 包含：

- `domain.yaml`：材料类型、风险类别、报告模板、graph 配置。
- `schemas/`：申请表、收入证明、银行流水、征信摘要、风险点、证据 schema。
- `prompts/`：字段抽取、流水解释、跨材料核验、报告生成、critic prompt。
- `tools/`：流水分析、政策检索、证据查询、报告导出。
- `rag_corpus/`：产品政策、贷前尽调要求、补件口径。
- `eval_cases/`：合成案件、字段真值、风险真值、证据真值。

## 7. 信审 LangGraph 工作流

```text
start
  -> intake_documents
  -> parse_documents
  -> extract_facts
  -> analyze_bank_statement
  -> cross_document_consistency
  -> retrieve_policy
  -> risk_critic
  -> evidence_guardrail
  -> human_review_interrupt?
  -> draft_report
  -> report_guardrail
  -> end
```

### 7.1 Agent / Node 分工

- Intake Node：识别材料类型、检查缺失材料。
- Document Agent：解析材料并生成 evidence spans。
- Statement Analyst Agent：分析流水特征和异常模式。
- Consistency Agent：进行收入、单位、负债、用途跨材料核验。
- Policy RAG Agent：检索政策和审核口径。
- Risk Critic Agent：检查风险是否证据充分、是否越权、是否需要人审。
- Report Agent：生成审核报告草稿。

这些 agent 作为 LangGraph 节点或子图运行，不做自由互聊式 swarm。

## 8. 与通用 Coding Harness 的区别

不做：

- 任意代码生成和执行。
- 仓库级代码修改。
- 多语言开发环境管理。
- IDE 插件。
- 完整多用户容器沙箱。
- 类 Codex / Cursor 的 coding agent 产品形态。

要做：

- 行业材料审核 workflow。
- 证据驱动输出。
- RAG 政策引用。
- 人工复核中断。
- 审核报告生成。
- trace/replay/eval。
- 可复用 domain pack。

## 9. 版本路线

### v0.1 Harness-lite

- LangGraph runner。
- State schema。
- Tool registry。
- Evidence store。
- Trace log。
- 信审 domain pack。

### v0.2 Review-grade Harness

- Human review interrupt。
- Replay runner。
- Eval runner。
- Guardrail report。
- 多 domain pack 支持。

### v0.3 Sandbox-lite

- run workspace 权限隔离。
- 工具 allowlist。
- 输入只读、产物可写。
- 敏感字段脱敏。

### v1.0 Production-ready

- 独立 worker。
- 租户隔离。
- 对象存储。
- 统一认证。
- 可观测性。
- 容器沙箱按需引入。
