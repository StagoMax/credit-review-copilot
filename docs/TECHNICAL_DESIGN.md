# 信贷材料智能审核与风险识别 Copilot 技术方案

## 1. 技术目标

本系统采用 LLM-first 架构，目标不是构建传统阈值风控系统，而是让大模型参与信审员最难自动化的工作：理解材料语义、抽取事实、发现跨材料矛盾、解释异常流水、引用证据并生成可复核的审核报告。

规则引擎只作为基线、护栏和可审计约束，用于简单硬规则、数值计算、输出校验和人工复核追踪。所有高价值风险解释都必须绑定证据，不允许模型直接输出审批结论。

## 2. 系统架构

```text
Web 审核工作台
  -> API Gateway / BFF
  -> FastAPI 应用后端
  -> Evidence-driven Review Harness
  -> LangGraph 工作流 runtime
  -> 材料上传与对象存储
  -> 后台任务队列
  -> 文档智能处理服务
  -> OCR / PDF 解析 / 表格解析
  -> 证据切片与结构化抽取
  -> LLM 审核编排服务
  -> 跨材料一致性分析 / 异常流水解释
  -> 政策库 RAG / 规则护栏
  -> 风险卡片 / 审核报告
  -> 人工复核反馈 / 审计日志
```

### 2.1 前端工作台

- 案件列表和案件详情。
- 上传申请表、收入证明、银行流水、征信摘要。
- 材料预览、证据高亮、风险卡片、报告草稿。
- 人工采纳、驳回、补件、核验和升级复核操作。
- 企业实现建议采用 React + TypeScript + Ant Design Pro 或 Arco Design，贴近真实中后台系统开发习惯。
- 前端只展示 AI 结果和人工操作，不直接承载审核规则和模型推理逻辑。

### 2.2 后端服务

- FastAPI App：案件、材料、风险点、人工复核、报告状态等核心业务接口。
- Document Pipeline：文件元数据、对象存储地址、解析状态、版本管理。
- Evidence Service：证据片段、页码、表格行号、bbox、原文摘录。
- AI Orchestration：字段抽取、跨材料推理、RAG、报告生成的统一编排。
- Guardrail Module：硬规则、数值校验、输出校验和审批边界控制。
- Audit Module：模型输入输出摘要、人工修改、风险采纳/驳回、报告导出审计。

MVP 推荐采用 Python / FastAPI 做主后端。原因是本项目定位是大模型应用工程和文档智能，不是传统银行 Java 后端岗位作品；Python 能同时覆盖 OCR、PDF、表格处理、RAG、LLM 编排、评测脚本和 API 服务，开发速度更快，作品主线更集中。Java / Spring Boot、Kafka、Kubernetes 可以作为生产演进说明，不进入两周 MVP 必做范围。

### 2.2.1 Harness Layer

在 FastAPI 应用内部增加 `Evidence-driven Review Harness`，作为信审、政务、医疗等行业审核项目的可复用层。

Harness 负责：

- LangGraph 工作流加载与执行。
- 统一 state schema。
- domain pack 加载。
- tool registry。
- evidence store。
- guardrails。
- human review interrupt。
- trace / replay。
- eval runner。

信审项目只是第一个 `credit_review` domain pack，不把 harness 写死在金融场景里。

### 2.3 存储组件

- 文件存储：本地目录或 MinIO，保存原始 PDF、图片、Excel、CSV、报告文件。
- 关系数据库：PostgreSQL，保存案件、材料、字段、交易行、风险点、人工反馈。
- 向量检索：Milvus，用于规模化政策库、审核口径、培训材料、监管摘要和历史质检案例检索；JSONL 只作为可审计的源切片构建产物和开发兜底。
- SQL 工具：受控 SQL/ORM 查询用于案件字段、交易流水、征信摘要、规则命中、人工复核记录等结构化事实，不用 RAG 替代数据库查询。
- 后台任务：FastAPI BackgroundTasks、RQ/Celery + Redis，承载 OCR、LLM 分析、报告生成等异步任务。
- 审计日志：PostgreSQL 审计表 + 文件日志，保存模型调用、提示词版本、输出校验结果、人工修改轨迹。

MVP 已实现每个 run 独立的 SQLite fact store，路径为 `workspace/runs/<run_id>/credit_review_facts.sqlite3`。它不是为了替代生产 PostgreSQL，而是为了在求职 Demo 中真实展示企业项目会有的结构化事实层、受控查询工具、证据回查和审计边界；后续迁移到 PostgreSQL 时可复用表结构和工具接口。

### 2.4 企业级部署视图

```text
浏览器
  -> Nginx / Ingress
  -> FastAPI 应用服务
       -> PostgreSQL + Milvus
       -> MinIO 或本地文件存储
       -> Redis / RQ / Celery 可选
       -> OCR / Parser Worker
       -> LLM Review Worker
       -> RAG Retrieval
       -> Audit Log
  -> Observability Lite
       -> structured logging / metrics endpoint
```

MVP 可以单机 Docker Compose 部署，也可以先本地进程启动。重点不是搭完整微服务，而是把模块边界、数据表、异步状态、证据追踪和模型审计做清楚。生产演进时再拆分独立 AI Worker、消息队列、对象存储、统一认证和监控系统。

### 2.5 LangGraph 工作流

LangGraph 用作 harness 的工作流 runtime。它通过 State、Nodes、Edges 表达可控工作流，并支持 checkpoint、human-in-the-loop 和持久化状态。信审审核不是单轮问答，而是多步骤、可中断、可复盘的审核流程，因此适合用 LangGraph 管理。

信审图：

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

节点分工：

- `intake_documents`：识别材料类型、检查缺失材料。
- `parse_documents`：OCR、PDF、表格解析，生成 evidence spans。
- `extract_facts`：抽取申请表、收入证明、征信摘要字段。
- `analyze_bank_statement`：分析银行流水指标和异常模式。
- `cross_document_consistency`：做收入、单位、负债、用途跨材料核验。
- `retrieve_policy`：检索产品政策和审核口径。
- `risk_critic`：检查风险描述是否证据充分、是否越权、是否需要人工复核。
- `evidence_guardrail`：拦截无证据风险。
- `human_review_interrupt`：高风险或证据不足时暂停，等待人工确认。
- `draft_report`：生成审核报告草稿。
- `report_guardrail`：拦截自动审批结论、无依据金额、臆造政策。

### 2.6 多 Agent 设计边界

MVP 使用“workflow-first + 局部多 agent”，不做自由协作式 swarm。

合理 agent：

- Document Agent：材料解析和证据生成。
- Statement Analyst Agent：流水异常解释。
- Consistency Agent：跨材料一致性分析。
- Policy RAG Agent：政策检索与依据匹配。
- Risk Critic Agent：证据充分性和审批边界质检。
- Report Agent：报告草稿生成。

这些 agent 作为 LangGraph 节点或子图运行，共享统一 state，通过 evidence_id 协作，而不是互相聊天转述。

当前 MVP 已接入 OpenAI-compatible `report_agent`：它读取事实层、风险候选、证据片段、RAG 政策依据和人工复核请求，生成面向信审员的 Markdown 报告草稿。风险候选仍由确定性 baseline、SQL fact tools 和 RAG 引用提供，LLM 负责组织信审语言、解释风险链条和生成补件/核验建议；若 LLM 未启用、接口失败或输出触碰自动审批禁词，系统会回退到模板报告并记录 fallback 原因。

LLM 调用层支持两种模式：

- `chat_completions`：默认模式，面向大多数 OpenAI-compatible `/v1/chat/completions` 服务，不发送 reasoning 参数。
- `responses`：面向官方 OpenAI Responses API 或兼容 `/v1/responses` 的服务；如果配置 `CREDIT_REVIEW_LLM_REASONING_EFFORT`，请求会按官方格式发送 `reasoning: {"effort": "high"}`。

### 2.7 Sandbox-lite

第一阶段不做完整多用户容器沙箱，也不做通用 coding harness。

MVP 只实现：

- 每个 run 独立 workspace。
- 输入材料目录只读。
- 报告、trace、评测结果目录可写。
- 工具调用必须经过 tool registry。
- 禁止任意 shell 执行。
- 工具只能访问当前 case/run 的材料和产物。

容器级多用户沙箱作为 v2/v3 生产演进，只有在需要执行不可信工具、第三方插件或代码生成任务时才引入。

### 2.8 结构化事实层与 SQL Tool

信审 workflow 中大量事实是结构化数据：申请表字段、收入证明字段、流水交易行、征信摘要、风险点、人工复核记录。这些内容应进入关系数据库，通过受控 SQL/ORM 工具查询，而不是进入 RAG。

当前 MVP 的事实库包含：

- `cases`：案件和 run 元数据。
- `documents`：材料类型和原始 JSON。
- `evidence_spans`：证据片段、页码/行号、原文摘录、解析值。
- `extracted_fields`：申请表、收入证明、征信摘要字段及其 evidence_id。
- `bank_transactions`：银行流水交易行、金额、方向、余额和行证据。
- `credit_summaries`：征信摘要的负债、查询、逾期和新增贷款字段。
- `risk_candidates`：风险点、证据列表、政策引用和人工复核状态。

`CreditFactTools` 暴露给 workflow/agent 的工具包括：

- `application_facts()`：查询申请表结构化字段。
- `income_facts()`：查询收入证明结构化字段。
- `salary_stats()`：从流水行统计工资类入账均值、笔数和交易对手。
- `fast_in_fast_out()`：查找同交易对手短期转入转出的可疑组合，并返回证据 id。
- `evidence(evidence_id)`：回查证据原文和解析值。
- `readonly_sql()`：仅允许单条 `SELECT/WITH` 查询，拒绝 `INSERT/UPDATE/DELETE/DROP` 等变更语句。

这层的价值是把“事实计算”和“语言推理”分开：数据库负责可复现的数值查询和证据定位，LLM 负责理解非标准材料、解释异常模式、组织风险叙事和生成补件建议。

## 3. 模块设计

## 3.1 OCR 与文档解析

### 输入

- PDF 扫描件。
- 图片。
- Excel / CSV 银行流水。
- 文本化征信摘要。

### 处理

- PDF 文本层优先解析；无文本层时使用 OCR。
- 对收入证明、申请表、征信摘要进行版面块识别。
- 对流水表格进行表头识别、列对齐、日期和金额标准化。
- 保留页码、行号、bbox、原文片段，供证据引用。

### 输出

```json
{
  "document_id": "doc_income_001",
  "document_type": "income_proof",
  "pages": [
    {
      "page": 1,
      "blocks": [
        {
          "block_id": "b1",
          "text": "兹证明张三为我司员工...",
          "bbox": [120, 220, 680, 260],
          "confidence": 0.94
        }
      ]
    }
  ]
}
```

## 3.2 银行流水结构化

流水是 MVP 中最重要的材料之一。系统需要将流水转换为交易行，并为每行保留原始证据位置。

### 字段

- 交易日期。
- 摘要。
- 交易对手。
- 收入金额。
- 支出金额。
- 余额。
- 渠道或备注。
- 原始行文本。
- 页码、行号、bbox。

### 标准化

- 统一日期格式。
- 金额转为数值。
- 借贷方向归一。
- 识别工资、经营回款、借贷平台、信用卡还款、现金存取、大额转账等交易类型。

### LLM 价值点

传统表格解析只能得到交易行，LLM 负责解释交易模式：

- “工资”备注缺失但交易对手符合单位或劳务公司特征。
- 多笔整数入账与申请时间高度集中。
- 转入和转出金额、时间、交易对手形成循环。
- 经营贷申请的交易摘要缺少经营活动特征。
- 流水备注与申请用途不一致。

## 3.3 申请表、收入证明、征信摘要字段抽取

### 申请表字段

- 申请人姓名、证件号脱敏值、手机号脱敏值。
- 年龄、婚姻、学历、居住地。
- 单位名称、岗位、行业、入职时间。
- 月收入、自述负债、贷款用途、申请金额、期限。

### 收入证明字段

- 证明对象。
- 单位名称。
- 岗位。
- 入职时间。
- 月收入或年收入。
- 薪资构成说明。
- 出具日期。
- 公章/签章描述。

### 征信摘要字段

- 贷款账户数量。
- 当前贷款余额。
- 信用卡账户数量。
- 信用卡额度与已用额度。
- 当前逾期。
- 历史逾期。
- 近 1/3/6 个月查询次数。
- 新增贷款记录。
- 对外担保。

### 抽取策略

- 结构化表单优先使用模板或表格解析。
- 非标准文本使用 LLM 抽取为 JSON。
- 低置信度字段进入人工确认队列。
- 每个字段必须记录来源证据。

## 3.4 LLM 材料理解链路

### Step 1：事实抽取

模型从每份材料中抽取关键事实，并严格输出结构化 JSON。禁止在事实抽取阶段做风险结论。

### Step 2：事实对齐

系统将同一事实维度进行对齐：

- 申请收入 vs 收入证明收入 vs 工资流水。
- 申请单位 vs 收入证明单位 vs 工资入账方。
- 申请负债 vs 征信负债。
- 申请用途 vs 流水资金去向。

### Step 3：矛盾识别

模型识别字段、时间线、交易行为和语义之间的不一致，并输出疑点候选。

### Step 4：风险解释

模型将疑点组织成信审语言，说明事实、疑点、影响、建议核验动作。

### Step 5：证据绑定

每条风险必须绑定至少一个证据片段。无法绑定证据的内容只能进入“待人工核实线索”，不得进入正式风险结论。

## 3.5 政策库 RAG

RAG 的定位是可扩展政策记忆与引用层。它解决的是“政策、制度、口径、培训材料、监管摘要和历史质检案例太多，无法全部稳定放进上下文”的问题，而不是替代结构化业务库。案件事实、流水交易、字段抽取结果、规则命中和人工反馈应进入 PostgreSQL，由 SQL/ORM 工具查询；RAG 只负责检索自然语言制度文本并返回可引用依据。

在小规模 Demo 或单产品场景中，几十条核心口径可以作为版本化 policy pack 注入 prompt；当知识规模扩大到多产品、多地区、多版本、多来源和权限隔离时，再启用 Milvus + embedding + reranker。

### 知识来源

- 产品准入规则。
- 审核作业指导书。
- 贷前尽职调查要求。
- 补件规范。
- 培训材料和质检案例。
- 内部常见风险案例。
- 公开监管文件摘要。

### 检索方式

- 按风险类别检索。
- 按材料类型检索。
- 按产品类型检索。
- 按人工复核动作检索。

### 输出原则

- 只引用检索到的条款或审核口径。
- 不臆造政策。
- 条款引用要短，重点说明与当前证据的关系。
- 政策引用不能替代人工审批。
- 不用 RAG 查询结构化案件事实；事实查询走 SQL 工具，政策依据查询走 RAG 工具。

## 3.6 规则护栏

规则不作为核心产品价值，但用于保障系统可控。

### 规则能做的部分

- 材料是否齐全。
- 额度、期限、年龄等基础校验。
- 数值指标计算：月均收入、收入波动、余额低点、负债收入比、信用卡使用率。
- 简单阈值提示：查询次数过多、逾期次数超限、月供收入比偏高。
- 输出校验：风险点必须有证据、报告不得出现审批结论。

### 规则不能替代的部分

- 非标准材料语义理解。
- 申请用途与交易行为的合理性判断。
- 流水异常模式解释。
- 跨材料弱信号串联。
- 信审语言报告生成。

## 3.7 风险评分设计

MVP 不做黑盒授信评分。系统只生成“风险关注等级”，用于排序人工复核优先级。

### 风险等级

- High：存在明确跨材料矛盾、疑似伪造/包装、当前逾期、用途明显不匹配等。
- Medium：存在需要补件或人工核验的疑点。
- Low：轻微不一致或信息不足。
- Info：仅提示材料缺失、字段低置信度或需补充确认。

### 评分来源

- LLM 风险解释置信度。
- 证据数量和质量。
- 规则护栏命中情况。
- 政策条款相关性。
- 人工反馈历史。

评分只用于展示排序，不用于自动审批。

## 4. 核心数据结构

### 4.1 风险点

```json
{
  "risk_id": "risk_001",
  "case_id": "case_001",
  "category": "income_consistency",
  "severity": "high",
  "source": "llm_reasoning",
  "title": "收入证明金额与工资流水不匹配",
  "description": "收入证明显示月收入 28000 元，但近 6 个月工资类入账均值约 9000 元，未见稳定奖金或补贴入账。",
  "evidence_ids": ["ev_income_01", "ev_stmt_12", "ev_stmt_19"],
  "policy_refs": ["policy_income_verify_01"],
  "suggested_action": "建议补充个税、社保、公积金或劳动合同，并电话核验单位收入真实性。",
  "human_review_status": "pending"
}
```

### 4.2 证据片段

```json
{
  "evidence_id": "ev_stmt_12",
  "document_id": "doc_statement_001",
  "document_type": "bank_statement",
  "file_name": "bank_statement_2025H2.pdf",
  "page": 3,
  "table_row": 42,
  "bbox": [64, 412, 730, 438],
  "text_excerpt": "2025-11-25 工资 9000.00 余额 12650.35",
  "confidence": 0.96
}
```

### 4.3 规则护栏

```json
{
  "rule_id": "guardrail_no_auto_decision",
  "name": "禁止输出自动审批结论",
  "condition": "report_text contains any of ['同意放款', '审批通过', '拒绝放款']",
  "action": "block_and_rewrite",
  "severity": "critical"
}
```

## 5. 提示词设计

### 5.1 抽取提示词

- 只抽取材料中明确出现的信息。
- 不推断缺失字段。
- 每个字段必须返回证据 ID。
- 不输出风险结论。

### 5.2 分析提示词

- 只基于已抽取事实、交易指标和证据片段分析。
- 区分“确定事实”“疑点”“需人工核实”。
- 风险描述必须引用证据。
- 禁止输出审批结论。

### 5.3 报告提示词

- 面向信审员写作。
- 使用客观、审慎、可复核的语言。
- 每个风险段落包含事实、疑点、影响、建议动作。
- 保留人工审核结论占位。

## 6. 证据引用机制

### 6.1 证据粒度

- 文本材料：段落或字段级证据。
- 流水材料：交易行级证据。
- 表格材料：单元格或行级证据。
- 征信摘要：指标项或段落级证据。

### 6.2 引用校验

- 风险点必须至少引用一个证据 ID。
- 引用证据的材料类型必须与风险类别相关。
- 证据原文不得被模型改写后作为引用。
- 报告中的数值必须能回溯到抽取字段或计算指标。

## 7. 审核报告生成

报告模板：

1. 案件基本信息。
2. 上传材料与解析质量。
3. 收入与还款能力分析。
4. 银行流水真实性与稳定性分析。
5. 征信与负债压力分析。
6. 贷款用途合理性分析。
7. 需补件或人工核验事项。
8. 人工审核结论占位。

报告生成后进入规则护栏校验：

- 是否存在自动审批结论。
- 是否存在无证据风险点。
- 是否存在无法回溯的金额、日期、账户数量。
- 是否把推测写成确定事实。

## 8. 安全与合规设计

- Demo 使用合成数据和脱敏数据。
- 不存储真实身份证、手机号、银行卡号明文。
- 模型输入中使用脱敏标识。
- 所有模型输出保留版本、提示词、输入摘要和人工修改记录。
- 对高风险结论采用“疑似”“建议核实”“需补充材料”等审慎表达。
- 认证与授权采用企业常见 RBAC：信审员、复核员、风控主管、系统管理员分角色授权。
- MVP 可先使用简单账号和角色表；OAuth2 / OIDC、Keycloak 作为生产演进，不作为两周开发必做。
- 文件上传必须进行类型、大小、病毒扫描和敏感字段脱敏处理。
- 所有案件查看、报告导出、人工复核动作写入审计日志。
- 对模型调用设置租户、案件、用户维度的访问边界，避免跨案件数据污染。
- 对提示词、政策库、模型版本建立版本号，保证同一案件结果可复现和可追溯。

## 9. 可观测性

- 文档解析成功率。
- 字段抽取置信度分布。
- 风险点生成数量。
- 无证据风险拦截数量。
- 人工采纳率、驳回率、修改率。
- 报告生成耗时。
- 模型调用成本。
- 异步任务积压、失败率、重试次数。
- OCR、LLM、RAG、报告生成各阶段耗时。
- 外部模型 API 超时率和错误率。
- MVP 使用结构化日志、请求耗时、任务耗时、模型调用耗时和错误率即可；OpenTelemetry、Prometheus/Grafana、ELK/OpenSearch 作为生产演进说明。

## 10. 技术选型建议

求职作品应体现真实企业研发场景，但不能为了“全能技术栈”牺牲 AI 主线。建议采用“AI 应用主栈 + 必要工程化”的组合：能跑、能演示、能解释生产演进，但两周 MVP 不堆 Java 微服务、Kafka、Kubernetes、统一认证和完整监控平台。

### 10.1 MVP 推荐技术栈

- 前端：React + TypeScript + Ant Design Pro，模拟信贷中后台工作台。
- 后端：Python + FastAPI，统一承担业务 API、文档处理编排、LLM 编排和报告生成。
- Agent workflow：LangGraph，用于显式 state、节点编排、人审中断、trace/replay。
- 数据库：PostgreSQL，保存案件、材料、交易、风险、证据、人工反馈、审计日志。
- 向量检索：优先 Milvus；本地开发没有 Milvus 服务时允许 JSONL fallback，但正式演示和生产设计走 Milvus。
- 文档解析：PyMuPDF、pdfplumber、pandas、openpyxl。
- OCR：PaddleOCR 或云 OCR，MVP 可先支持文本 PDF / CSV / Excel，OCR 作为增强。
- 后台任务：FastAPI BackgroundTasks 起步；任务变复杂后升级 Celery/RQ + Redis。
- 文件存储：本地目录起步；需要更像企业部署时使用 MinIO。
- LLM：支持结构化输出、长上下文、工具调用或 JSON Schema 的模型 API。
- 评测：pytest + 自定义评测脚本，覆盖抽取、风险识别、证据引用和报告质量。
- 部署：先本地脚本或 Docker Compose，保证面试演示稳定。

### 10.2 可选增强

- Redis：缓存任务状态、做 Celery/RQ broker。
- MinIO：替代本地文件目录，展示对象存储思维。
- Docker Compose：一键启动前端、后端、PostgreSQL、MinIO、Redis。
- OpenTelemetry / Prometheus：展示基础可观测性，但不要优先于 AI 功能。
- Elasticsearch：政策库需要关键词倒排、监管原文全文检索和高亮时再引入；当前向量库直接使用 Milvus。

### 10.3 暂不建议放入两周 MVP

- Java / Spring Boot 业务中台：除非目标岗位明确要求 Java，否则会显著增加开发时间，且稀释 AI 应用亮点。
- Kafka / RabbitMQ：MVP 的任务量用 Celery/RQ 足够，Kafka 更适合高吞吐事件流，不是当前瓶颈。
- Kubernetes：作品集可以画生产演进图，不需要真的部署 K8s。
- Keycloak / 完整 IAM：MVP 用简单 RBAC 表即可。
- ELK 全套日志平台：MVP 用结构化日志和审计表更划算。

### 10.4 为什么这样选

- 目标岗位如果是大模型应用、AI 产品工程、智能文档处理、RAG 工程，企业更看重 Python、LLM 编排、RAG、OCR、结构化抽取、评测、证据链和可落地业务理解。
- FastAPI 足够展示 API 设计、异步任务、数据建模、审计和工程边界，同时不会陷入 Java 后端岗位的同质化竞争。
- PostgreSQL 负责业务数据、审计日志、人工复核状态和可 SQL 查询的结构化事实；Milvus 负责政策、制度、审核口径、培训材料和质检案例等非结构化知识索引，边界更贴近企业 RAG 服务分层。
- 保留生产演进说明能体现企业思维，但真正开发优先级仍然放在智能审核效果和可演示闭环。

## 11. RAG 知识库构建

知识库不应手写少量 JSON 充数，而应从来源文档构建。RAG 不一定在所有 workflow 中都是核心，但当政策、制度、口径和案例库规模变大时，它是必要的“政策检索与引用服务”：

```text
source_registry
  -> public regulation summaries
  -> synthetic SOP docs
  -> chunk builder
  -> metadata tags
  -> retrieval corpus
  -> retrieval eval
```

当前实现：

- `data/knowledge_sources/source_registry.json` 注册知识源。
- `data/knowledge_sources/public/` 放公开监管和征信解读摘要。
- `data/knowledge_sources/synthetic_sop/` 放明确标注为 demo 的审核 SOP。
- `scripts/build_knowledge_base.py` 生成 `data/rag_corpus/credit_policy_corpus.jsonl`。
- `scripts/evaluate_retrieval.py` 使用 `data/rag_eval/credit_retrieval_eval.json` 评测检索命中。

当前 MVP 为 194 个 chunks。生产级知识库应继续接入更多公开产品说明、监管问答、内部制度、培训材料、质检案例和补件规范，并用 Milvus 做 embedding 检索。

与传统数据库的边界：

- PostgreSQL：案件、材料、字段、流水交易、征信摘要、规则命中、人工操作、审计日志。
- Milvus/RAG：监管摘要、产品政策、SOP、审核口径、培训材料、历史质检案例、补件话术。
- LLM tool calling：先用 SQL 工具取事实，再用 RAG 工具取政策依据，最后在 LangGraph 节点中做跨材料推理和报告生成。

## 12. 参考资料

- 国家金融监督管理总局：《个人贷款管理办法》。
- 国家金融监督管理总局：《流动资金贷款管理办法》。
- 中国银行保险监督管理委员会：《商业银行互联网贷款管理暂行办法》。
- 中国人民银行征信中心：个人信用报告相关公开说明。
