# MCP Server：OpenTopia Flow 数据与原子审核工具

本项目的 MCP Server 只向 OpenTopia Flow 提供案件读取和确定性信贷审核 Action。Flow Agent 负责编排、知识检索、证据质检和报告生成；MCP 不启动内部 Runner，也不发布运行历史、只读 SQL、本地政策库或报告读取接口。

## 启动

本地 stdio：

```powershell
python -m credit_review.mcp_server --transport stdio
```

供 OpenTopia OAuth Connection 使用的 HTTP 服务：

```powershell
python -m credit_review.mcp_server --transport streamable-http --oauth --host 127.0.0.1 --port 8031
```

MCP endpoint 为 `http://127.0.0.1:8031/mcp`。

## 当前工具

- `list_cases`：列出测试案件。
- `get_credit_case`：按 `case_id` 读取完整案件，并声明 `case.submitted` 事件及推荐 Trigger Loader。
- `prepare_credit_facts`：校验材料并建立规范化 `review_context`，只执行一次。
- `verify_credit_sources`：执行身份、流水、票据和多头借贷核验。
- `analyze_credit_cashflow`：计算工资稳定性、交易对手集中度和快进快出信号。
- `evaluate_credit_consistency`：执行跨材料一致性规则并生成知识检索问题。
- `plan_credit_review_actions`：根据显式风险生成补件与人工复核任务。

## 数据传递边界

MCP 调用之间没有隐藏共享状态。`prepare_credit_facts` 返回的 `review_context` 是规范化审查快照；每个下游 Action 返回更新后的快照，下一步按工具 Schema 原样使用。这样中间事实属于 OpenTopia Flow 运行轨迹，而不是 MCP 内部不可见的 Runner 状态。

政策知识由 Flow Agent 通过绑定的 `@Knowledge.library_search.opentopia.audit.credit-review.v1` 查询；完整后缀作为 `library_search` 的 `namespace` 参数。案件事实只能来自 Trigger 装载的 `@State.case` 和上述 Connection Actions；Agent 不得自动给出通过、拒绝、额度或利率决定。
