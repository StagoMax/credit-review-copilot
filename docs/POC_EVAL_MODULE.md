# POC 人审对比评测模块

本模块用于演示如何验证“信审员 + Copilot”是否比“信审员单独审核”更高效、更稳定。它不用于证明模型可以自动审批，也不用于宣称 AI 在真实生产中已经优于专家。

## 评测目标

- 评估 Copilot 是否减少单案初审耗时。
- 评估 Copilot 是否提高风险召回，尤其是跨材料矛盾和弱信号组合风险。
- 评估风险点证据引用是否正确。
- 评估报告草稿是否减少人工修改量。
- 评估 AI 风险点的人审采纳率。
- 评估 RAG top-k 是否命中相关政策。
- 评估失败案例修复前后的指标变化。

## 当前 PoC 样例结果

当前内置样例覆盖 10 个案件、20 条观测记录，每个案件包含一条人工基线和一条 Copilot 辅助记录。样例用于展示评测框架，不能代表真实生产结论。

可展示的量化结果包括：

- 10 个案例人工审核 vs Copilot 辅助审核的平均耗时对比。
- 人工报告生成时间 vs Copilot 报告草稿生成与人工编辑时间。
- 风险识别 Precision、Recall、F1。
- 证据引用准确率。
- Copilot 风险点人审采纳率。
- RAG Recall@1 / Recall@3 / Recall@5 / MRR。
- 失败案例数、修复前指标、修复后指标和 lift。

## 数据结构

一条 POC 观测记录包含：

- `case_id`：案件编号。
- `mode`：`human_baseline` 或 `copilot_assisted`。
- `reviewer`：评测人。
- `elapsed_seconds`：完成初审或报告草稿所用时间。
- `report_generation_seconds`：生成可提交报告草稿的时间。
- `detected_categories`：识别出的风险类别。
- `evidence_correct_count`：人工确认正确的证据数。
- `evidence_total_count`：系统或人工引用的证据总数。
- `report_edit_ratio`：报告修改比例，范围 0-1。
- `accepted_risk_count`：人工采纳的 Copilot 风险点数量。
- `total_risk_count`：Copilot 输出的风险点数量。
- `note`：备注。

系统会将 `detected_categories` 与案件 `ground_truth.expected_categories` 对比，计算 Precision、Recall、F1、漏报和误报。

## API

```text
GET /poc-eval/summary
POST /poc-eval/observations
```

`GET /poc-eval/summary` 返回：

- 人工基线平均耗时、Precision、Recall、F1。
- Copilot 辅助平均耗时、Precision、Recall、F1。
- 平均节省时间、节省比例、速度倍数。
- 报告生成时间节省、报告生成提速。
- Recall 提升、证据正确率提升、报告修改率下降。
- Copilot 风险点人审采纳率。
- RAG top-k 命中率和 MRR。
- 失败案例修复前后指标。
- 案例级对账。

`POST /poc-eval/observations` 用于录入一条人工或 Copilot 观测。

## 工作台入口

工作台进入：

```text
治理 -> POC 对比
```

页面展示：

- POC 对比结论。
- 人工基线 vs Copilot 辅助。
- 案例级对账。
- 观测录入表单。

## 样例数据

项目内置：

```text
data/poc_eval/sample_observations.jsonl
data/poc_eval/failure_repairs.jsonl
```

这些数据用于演示评测方法，字段 `source=poc_sample`，不代表真实生产效果。正式对外陈述时应说明：

> 当前 POC 样例用于展示评测框架。真实结论需要使用脱敏历史案件、真实信审员操作记录和人工质检标签验证。

## 正确表述

可以说：

- 项目已有 POC 评测模块，可以比较人工基线和 Copilot 辅助的耗时、风险召回、证据正确率和报告修改量。
- 项目能展示报告生成时间下降、人审采纳率、RAG top-k 命中率和失败修复前后指标变化。
- 当前样例显示 Copilot 有减少阅读和报告整理时间的潜力。
- 生产验证需要接入真实脱敏案件和信审质检标签。

不要说：

- AI 已经比人工审批更准确。
- AI 可以自动拒绝或通过贷款。
- 样例数据能代表真实银行生产效果。

## 生产化扩展

- 从工作台自动记录案件打开时间、提交时间和报告导出时间。
- 接入人工复核采纳、驳回、补件、二级复核记录。
- 接入质检标签，形成 gold label。
- 区分案件复杂度、产品类型、金额区间和风险等级。
- 做 A/B 测试：人工单独审核 vs 人工使用 Copilot。
- 输出统计显著性和置信区间，而不是只看平均值。
