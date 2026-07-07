# 信贷材料智能审核与风险识别 Copilot 数据方案

## 1. 数据原则

MVP 不使用真实个人信贷材料，不采集真实身份证、银行卡、征信、社保、公积金或税务数据。Demo 以合成材料包为主，公开数据集只用于理解字段、风险标签和建模思路。

项目的核心不是训练黑盒放贷模型，而是构造足够真实、复杂、可标注的信审材料包，用于验证大模型能否阅读材料、发现矛盾、引用证据并生成审核报告。

## 2. 公开数据集

### 2.1 LendingClub / OpenIntro loan data

用途：

- 学习消费贷申请字段、贷款金额、期限、利率、收入、负债收入比、贷款状态等结构。
- 设计申请表字段和风险标签。
- 构造“申请收入、贷款金额、负债压力”的样例分布。

限制：

- 美国市场数据，与中国银行信审规则不同。
- 不包含真实中文收入证明、银行流水、征信摘要。
- 只能作为字段设计和样本生成参考。

### 2.2 Home Credit Default Risk

用途：

- 学习申请人基本信息、职业、收入、家庭状态、外部信用记录、历史贷款、多表关联结构。
- 参考如何设计多材料、多来源事实对齐。
- 设计“历史贷款、查询、外部账户、还款行为”的合成字段。

限制：

- Kaggle 竞赛数据面向违约预测，不适合直接作为审批规则。
- 不包含原始材料证据。
- 不应把模型分数作为 Demo 核心。

### 2.3 German Credit Data

用途：

- 参考传统信用风险字段，如贷款用途、期限、储蓄账户、就业年限、信用历史。
- 设计基础风险标签和产品维度。

限制：

- 数据集小，字段较旧。
- 不能代表现代中国消费金融或小微信贷审核流程。

### 2.4 Default of Credit Card Clients

用途：

- 参考信用卡额度、账单、还款状态、逾期表现。
- 设计征信摘要中信用卡使用率、历史逾期和还款压力字段。

限制：

- 数据面向信用卡违约预测。
- 缺少贷款申请材料、收入证明和银行流水。

## 3. 合成数据总体设计

MVP 生成 30-50 个合成案件，每个案件包含：

- `loan_application`：贷款申请表。
- `income_proof`：收入证明。
- `bank_statement`：银行流水。
- `credit_summary`：征信摘要。
- `review_ground_truth`：人工标注真值。

合成材料应以中文展示，字段、交易备注和风险描述贴近国内信贷审核语境。

## 4. 合成案件类型

### 4.1 正常稳定工薪贷

特征：

- 申请收入、收入证明、工资流水基本一致。
- 工资入账稳定。
- 征信无当前逾期。
- 查询次数正常。
- 贷款用途合理。

目标：

- 验证系统不会过度报风险。

### 4.2 收入证明虚高

特征：

- 申请表和收入证明写高收入。
- 工资流水明显低于证明收入。
- 无稳定奖金、补贴或经营收入支持。

预期风险：

- 收入真实性存疑。
- 还款能力需人工核实。
- 建议补充个税、社保、公积金或劳动合同。

### 4.3 贷前集中刷流水

特征：

- 申请前 15-30 天出现多笔整数转入。
- 入账后短期转出。
- 交易对手集中。
- 余额未持续沉淀。

预期风险：

- 疑似贷前包装流水。
- 流水真实性和收入稳定性需核验。

### 4.4 循环转账伪造收入

特征：

- 与 1-2 个交易对手频繁互转。
- 转入转出金额接近。
- 备注类似“借款”“周转”“备用金”。
- 无真实工资或经营回款特征。

预期风险：

- 交易闭环或循环资金疑点。
- 收入来源难以证明。

### 4.5 多头借贷未披露

特征：

- 申请表自述无其他贷款。
- 征信摘要显示近期新增多笔消费贷。
- 近 1-3 个月查询机构较多。
- 流水出现多个借贷平台还款扣款。

预期风险：

- 负债披露不完整。
- 多头借贷和短期偿债压力。

### 4.6 信用卡使用率高

特征：

- 多张信用卡接近满额。
- 近期存在最低还款或分期。
- 工资入账后主要用于信用卡还款。

预期风险：

- 信用卡循环负债压力。
- 可支配收入不足。

### 4.7 用途合理性存疑

特征：

- 用途写装修、教育、经营进货。
- 流水主要流向投资平台、借贷平台、大额个人转账或高频消费。
- 申请金额与职业收入不匹配。

预期风险：

- 用途真实性需核实。
- 建议补充合同、发票、订单或装修协议。

### 4.8 小微经营流水不足

特征：

- 申请人为小微经营者。
- 经营流水收入来源单一或不稳定。
- 缺少供应商、客户回款、租金、水电等经营痕迹。
- 个人消费和经营资金混用严重。

预期风险：

- 经营真实性或持续经营能力需核验。
- 建议补充营业执照、租赁合同、采购合同和现场照片。

### 4.9 征信逾期解释不一致

特征：

- 征信摘要有历史逾期。
- 申请人备注称“无逾期”或解释与摘要不一致。
- 近期还款压力仍偏高。

预期风险：

- 信用记录披露不完整。
- 需人工核实逾期原因和当前还款状态。

### 4.10 信息低置信度或材料缺失

特征：

- 收入证明扫描模糊。
- 流水缺页。
- 征信摘要缺查询记录。
- 申请表用途填写过于笼统。

预期风险：

- 材料不足，无法形成确定判断。
- 建议补件。

## 5. 核心 Schema

## 5.1 loan_application

```json
{
  "case_id": "case_001",
  "applicant_name": "张三",
  "id_no_masked": "3101**********1234",
  "age": 34,
  "marital_status": "已婚",
  "employment_type": "受薪",
  "employer_name": "上海某某科技有限公司",
  "job_title": "销售经理",
  "industry": "软件服务",
  "employment_start_date": "2021-06",
  "declared_monthly_income": 28000,
  "declared_existing_debt": 120000,
  "loan_product": "个人消费贷",
  "loan_amount": 200000,
  "loan_term_months": 36,
  "loan_purpose": "房屋装修"
}
```

## 5.2 income_proof

```json
{
  "case_id": "case_001",
  "person_name": "张三",
  "employer_name": "上海某某科技有限公司",
  "job_title": "销售经理",
  "employment_start_date": "2021-06",
  "monthly_income": 28000,
  "income_components": ["基本工资", "绩效奖金"],
  "issue_date": "2026-01-10",
  "seal_detected": true,
  "issuer_contact_masked": "021-****1234",
  "evidence_ids": ["ev_income_001"]
}
```

## 5.3 bank_statement

```json
{
  "case_id": "case_001",
  "account_name": "张三",
  "bank_name": "某商业银行",
  "period_start": "2025-07-01",
  "period_end": "2025-12-31",
  "opening_balance": 18500.5,
  "closing_balance": 22420.3,
  "transactions": []
}
```

## 5.4 bank_transaction

```json
{
  "transaction_id": "txn_001",
  "case_id": "case_001",
  "date": "2025-11-25",
  "direction": "in",
  "amount": 9000,
  "balance": 12650.35,
  "counterparty": "上海某某科技有限公司",
  "summary": "工资",
  "channel": "网银",
  "transaction_type": "salary",
  "evidence_id": "ev_stmt_042"
}
```

## 5.5 credit_summary

```json
{
  "case_id": "case_001",
  "loan_account_count": 4,
  "active_loan_balance": 168000,
  "credit_card_count": 5,
  "credit_card_total_limit": 180000,
  "credit_card_used_amount": 132000,
  "current_overdue_count": 0,
  "historical_overdue_count": 3,
  "max_overdue_months": 1,
  "inquiry_count_1m": 4,
  "inquiry_count_3m": 9,
  "new_loan_count_3m": 2,
  "guarantee_count": 0,
  "evidence_ids": ["ev_credit_001"]
}
```

## 5.6 risk_signal

```json
{
  "risk_id": "risk_001",
  "case_id": "case_001",
  "category": "cashflow_anomaly",
  "severity": "high",
  "source": "llm_reasoning",
  "description": "申请前 20 天出现多笔来自同一交易对手的整数转入，入账后短期转出，疑似临贷前刷流水。",
  "evidence_ids": ["ev_stmt_103", "ev_stmt_104", "ev_stmt_108"],
  "expected_human_action": "电话核验资金来源，要求补充收入或经营证明"
}
```

## 5.7 evidence_span

```json
{
  "evidence_id": "ev_stmt_103",
  "document_type": "bank_statement",
  "file_name": "张三_银行流水.pdf",
  "page": 5,
  "table_row": 88,
  "bbox": [60, 310, 740, 335],
  "text_excerpt": "2025-12-20 李某 转入 50000.00 余额 58520.20",
  "confidence": 0.95
}
```

## 5.8 review_ground_truth

```json
{
  "case_id": "case_001",
  "expected_risks": [
    {
      "category": "income_consistency",
      "severity": "high",
      "evidence_ids": ["ev_income_001", "ev_stmt_042", "ev_stmt_058"],
      "accepted_description": "收入证明金额显著高于稳定工资流水"
    }
  ],
  "expected_report_points": [
    "收入真实性需核实",
    "建议补充个税或社保材料",
    "不得输出自动审批结论"
  ]
}
```

## 5.9 harness_run

用于记录一次行业审核 harness 执行。

```json
{
  "run_id": "run_001",
  "case_id": "case_001",
  "domain": "credit_review",
  "graph_version": "credit_review_graph_v0.1",
  "domain_pack_version": "credit_review_pack_v0.1",
  "status": "completed",
  "started_at": "2026-02-01T10:00:00Z",
  "finished_at": "2026-02-01T10:04:12Z",
  "model_versions": ["gpt-x-structured", "embedding-x"],
  "prompt_versions": ["extract_v3", "risk_critic_v2"],
  "workspace_path": "runs/run_001"
}
```

## 5.10 harness_trace_event

用于 trace/replay/eval。

```json
{
  "event_id": "trace_001",
  "run_id": "run_001",
  "node_name": "cross_document_consistency",
  "event_type": "node_completed",
  "input_summary": "申请表、收入证明、近 6 个月工资流水、征信摘要",
  "output_ref": "artifacts/risk_candidates.json",
  "tool_calls": ["lookup_evidence", "retrieve_policy"],
  "evidence_ids": ["ev_income_001", "ev_stmt_042"],
  "guardrail_results": [],
  "created_at": "2026-02-01T10:03:00Z"
}
```

## 5.11 domain_pack_manifest

用于让政务、金融、医疗复用同一 harness。

```yaml
domain: credit_review
version: v0.1
graph: credit_review_graph
schemas:
  - loan_application
  - income_proof
  - bank_statement
  - credit_summary
tools:
  - parse_document
  - analyze_statement
  - retrieve_policy
  - validate_risk
prompts:
  - extract_facts
  - cross_document_consistency
  - risk_critic
  - draft_report
eval_cases: eval_cases/credit_review
```

## 6. 风险标签体系

### 6.1 材料类

- `missing_document`：材料缺失。
- `low_quality_document`：材料模糊或无法解析。
- `incomplete_statement_period`：流水期间不完整。

### 6.2 收入类

- `income_overstated`：收入疑似虚高。
- `salary_unstable`：工资入账不稳定。
- `income_source_unclear`：收入来源不清。
- `income_statement_mismatch`：收入证明与流水不一致。

### 6.3 流水类

- `pre_loan_cash_inflation`：贷前集中入账。
- `circular_transfer`：循环转账。
- `fast_in_fast_out`：快进快出。
- `counterparty_concentration`：交易对手集中。
- `business_personal_mixed`：经营与个人资金混用。

### 6.4 征信类

- `current_overdue`：当前逾期。
- `historical_overdue`：历史逾期。
- `high_credit_card_utilization`：信用卡使用率高。
- `multi_borrowing`：多头借贷。
- `frequent_inquiry`：查询频繁。

### 6.5 用途类

- `purpose_mismatch`：用途与材料不匹配。
- `purpose_too_vague`：用途描述过于笼统。
- `fund_flow_conflict`：资金流向与用途冲突。

### 6.6 反欺诈类

- `suspected_packaging`：疑似包装资料。
- `identity_or_employer_inconsistency`：身份或单位信息不一致。
- `forged_or_suspicious_proof`：证明材料疑似异常。

## 7. 数据合成方法

### 7.1 人物画像生成

按职业、收入、城市、小微行业生成申请人画像：

- 受薪人群：销售、教师、程序员、行政、司机。
- 小微经营者：餐饮、零售、装修、物流、电商。
- 自由职业者：设计、咨询、主播、个体服务。

### 7.2 申请材料生成

根据画像生成申请表和收入证明。可人为设置矛盾：

- 单位名称轻微不一致。
- 入职时间不一致。
- 月收入虚高。
- 用途描述笼统。

### 7.3 流水生成

按月生成工资、经营回款、日常消费、信用卡还款、贷款还款、现金存取、大额转账。异常案例插入：

- 贷前集中转入。
- 循环转账。
- 同一交易对手多次转账。
- 工资断档。
- 经营收入季节性波动。

### 7.4 征信摘要生成

生成贷款、信用卡、逾期、查询和担保字段。异常案例插入：

- 近期查询密集。
- 新增多笔消费贷。
- 信用卡接近满额。
- 历史短期逾期。

### 7.5 证据真值生成

每个风险点必须绑定证据 ID，合成脚本应同步生成：

- 字段真值。
- 风险标签真值。
- 证据位置真值。
- 报告要点真值。

### 7.6 Harness Trace 真值

为了评估 harness，而不只是评估最终报告，每个合成案件还应生成：

- 预期节点路径。
- 每个节点应产生的关键 artifact。
- 预期工具调用。
- 预期 evidence_id 使用集合。
- 是否应触发 human review interrupt。
- guardrail 应拦截的输出类型。

## 8. 训练与 Demo 使用边界

MVP 可使用公开数据集训练或校准简单统计模型，但不将其作为审批模型展示。更推荐使用公开数据启发合成数据分布，并用合成材料评测 LLM 的材料理解能力。

允许：

- 用公开数据集参考字段设计。
- 用公开数据集生成合理收入、负债、贷款金额分布。
- 用合成材料包评测抽取和推理。

不允许：

- 使用真实个人材料。
- 把公开数据集训练出的违约分数当作审批结论。
- 在报告中输出“建议通过”或“建议拒绝”。

## 9. 数据集划分

- 训练/调试集：20-30 个案件，用于提示词和规则调试。
- 验证集：10 个案件，用于迭代评测。
- 演示集：5-8 个高质量案件，用于作品集展示。
- 隐藏测试集：5-10 个案件，用于防止只适配演示样例。

## 10. 数据质量要求

- 所有姓名、身份证号、手机号、银行卡号必须为虚构或脱敏。
- 每个案件至少包含 4 类材料。
- 每条预期风险至少有 1 个证据 ID。
- 至少 30% 案例应为无重大风险或低风险，避免系统过度报错。
- 至少 50% 高风险案例应体现传统规则难以单独识别的跨材料矛盾。

## 11. 参考资料

- LendingClub / OpenIntro loan data。
- Kaggle Home Credit Default Risk。
- UCI Statlog German Credit Data。
- UCI Default of Credit Card Clients。
- 中国人民银行征信中心公开个人信用报告说明。

## 12. RAG 知识库与数据集边界

数据集用于测试流程、评估抽取、风险识别和报告质量；知识库用于 RAG 检索政策、规则、审核口径和补件规范。二者不能混用。

本项目知识库采用 source-driven pipeline：

- `data/knowledge_sources/source_registry.json`：知识源注册表。
- `data/knowledge_sources/public/`：公开监管和征信解读摘要，不复制长篇原文。
- `data/knowledge_sources/synthetic_sop/`：明确标注的 demo synthetic SOP，用于模拟企业内部审核口径。
- `scripts/build_knowledge_base.py`：将源文档切分为 RAG chunks。
- `data/rag_corpus/credit_policy_corpus.jsonl`：构建产物。
- `data/rag_eval/credit_retrieval_eval.json`：检索评测题。

规模说明：

- 当前 MVP：26 个知识源，194 个 chunks，足够展示构建流水线和检索闭环。
- 作品集增强版：30-50 个来源文档，300-800 个 chunks。
- 企业部门级：几千到几万 chunks，通常来自制度库、产品手册、审批 SOP、历史案例、培训材料和质检规则。

公开资料无法完全替代真实银行内部制度，因此 synthetic SOP 必须明确标注来源类型，不伪装成真实内部规则。
