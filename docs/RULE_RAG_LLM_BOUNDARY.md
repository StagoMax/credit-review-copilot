# 规则、RAG 与 LLM 边界

本项目不把 LLM 当作黑盒审批模型，也不让 LLM 替代传统风控规则打分。当前链路按企业信审系统更常见的职责边界拆分：

```text
材料解析/事实库
-> 结构化规则信号 risk_code / rule_id / feature_values
-> policy taxonomy 生成受控 tags 和 RAG query
-> Milvus 召回政策/SOP chunk + reranker
-> LLM 解释风险、组织证据链、生成报告草稿
-> 人工信审员最终复核
```

## 规则层做什么

规则层负责可复现的结构化判断，例如：

- `RULE_INCOME_003`：收入证明金额明显高于稳定工资流水。
- `RULE_STATEMENT_001`：同一交易对手大额转入后短期转出。
- `RULE_CREDIT_002`：信用卡使用率、查询次数或新增贷款超过复核阈值。
- `RULE_PURPOSE_002`：贷款用途与流水资金流向不匹配。

规则输出不是自然语言结论，而是结构化信号：

```json
{
  "risk_code": "INCOME_PROOF_GT_SALARY_FLOW",
  "rule_id": "RULE_INCOME_003",
  "feature_values": {
    "income_proof_monthly_income": 28000,
    "salary_avg": 9033.33,
    "proof_to_salary_ratio": 3.1
  },
  "evidence_ids": ["ev_xxx"]
}
```

## RAG 层做什么

RAG 不再依赖“风险标题 + 描述”这种展示文案检索，而是基于：

- `risk_code`
- `rule_id`
- `feature_values`
- 证据摘要
- `policy_taxonomy.json` 中的受控 tags 和检索意图

系统会生成可追踪的检索计划，并从 Milvus 的 `credit_policy_chunks` collection 召回政策/SOP 片段。UI 的 RAG 页会展示 query、tags、backend、vector/hybrid/rerank/final 分数。

## LLM 层做什么

LLM 只负责信审员 Copilot 的认知工作：

- 把结构化规则信号翻译成信审员能读懂的风险解释。
- 把多条材料证据组织成证据链。
- 根据 RAG 政策依据生成补件和核验建议。
- 生成报告草稿。

LLM 不负责：

- 自动审批/拒绝。
- 最终额度、利率、放款决策。
- 替代规则引擎或模型分。
- 编造 evidence_id、policy_id 或材料事实。
