# MCP Server：结构化事实层协议入口

本项目提供一个 MCP server，把信贷审核 run 的结构化事实、证据回查、政策检索和报告读取暴露给外部 LLM/Agent Host。

设计边界：

- MCP 只包装受控数据工具，不重写审核业务逻辑。
- 结构化事实仍来自每个 run 的 SQLite fact store，后续迁移 PostgreSQL 时优先保持工具接口稳定。
- RAG/政策检索仍由现有 `retrieve_policies()` 负责，MCP 只是协议入口。
- 每次查询必须带 `run_id`，证据回查必须带 `evidence_id`。
- `run_readonly_sql` 仅允许单条 `SELECT/WITH`，并会截断返回行数；生产环境可以用 `--disable-sql` 关闭。

## 启动

开发环境中直接运行：

```powershell
python -m credit_review.mcp_server --transport stdio --workspace workspace/runs
```

也可以通过主 CLI 启动：

```powershell
python -m credit_review.cli mcp --transport stdio --workspace workspace/runs
```

如果安装了 console scripts：

```powershell
credit-review-mcp --transport stdio --workspace workspace/runs
```

HTTP transport：

```powershell
python -m credit_review.mcp_server --transport streamable-http --host 127.0.0.1 --port 8011
```

默认 streamable HTTP 路径为：

```text
http://127.0.0.1:8011/mcp
```

关闭 SQL 工具：

```powershell
python -m credit_review.mcp_server --transport stdio --disable-sql
```

## MCP 客户端配置示例

stdio 客户端可以这样配置：

```json
{
  "mcpServers": {
    "credit-review": {
      "command": "python",
      "args": [
        "-m",
        "credit_review.mcp_server",
        "--transport",
        "stdio",
        "--workspace",
        "workspace/runs"
      ]
    }
  }
}
```

## Tools

- `list_cases`：列出合成案例。
- `run_case`：运行一个合成案例并保存 run history。
- `list_recent_runs`：列出最近 run。
- `get_run_summary`：读取 run 摘要。
- `get_run_facts`：读取申请表、收入证明、征信、工资统计、快进快出等聚合事实。
- `get_application_facts`：读取申请表字段和字段证据。
- `get_income_facts`：读取收入证明字段和字段证据。
- `get_credit_summary`：读取征信摘要。
- `get_salary_stats`：读取工资类入账统计。
- `find_fast_in_fast_out`：读取快进快出交易组合。
- `get_evidence`：按 `evidence_id` 回查证据片段。
- `describe_fact_schema`：查看事实库表、字段和索引。
- `run_readonly_sql`：运行受控只读 SQL。
- `search_policies`：检索政策/SOP/监管切片。
- `list_policy_chunks`：列出本地政策 corpus 切片。
- `get_run_report`：读取生成的 Markdown 审核报告。

## Resources

- `credit-review://runs`
- `credit-review://runs/{run_id}/summary`
- `credit-review://runs/{run_id}/state`
- `credit-review://runs/{run_id}/facts`
- `credit-review://runs/{run_id}/schema`
- `credit-review://runs/{run_id}/report`
- `credit-review://policies`

## 推荐调用流程

```text
list_cases
  -> run_case(case_id)
  -> get_run_facts(run_id)
  -> describe_fact_schema(run_id)
  -> get_evidence(run_id, evidence_id)
  -> search_policies(query, tags)
  -> get_run_report(run_id)
```

外部 LLM 应把 MCP 返回的 facts/evidence/policies 当作唯一事实来源，不应自行编造材料字段、交易流水、政策条款或审批结论。
