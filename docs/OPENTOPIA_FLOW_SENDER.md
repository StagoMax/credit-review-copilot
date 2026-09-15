# OpenTopia Flow 全链路手工测试（OAuth Connection）

这套测试使用企业 SaaS 常见的长期链路：OpenTopia 作为 MCP/OAuth 客户端连接业务系统；业务系统保存 OpenTopia 注册的签名 Webhook。浏览器既不持有 OpenTopia API Token，也不选择或传递 Connection ID。

本文只提供手工创建步骤，不会导入 Agent 或 Flow。

## 1. 启动业务系统

请运行 `.cmd`，它只对本次进程绕过 PowerShell 脚本策略，不会修改系统设置：

```powershell
cd "J:\Project\信贷审核助手"
.\scripts\start-flow-sender.cmd
```

它同时启动：

- OAuth 远程 MCP：`http://127.0.0.1:8031/mcp`
- 案件发送页：`http://127.0.0.1:8030/opentopia-flow`

无需配置 `OPENTOPIA_API_TOKEN`、事件 source/type 或 Connection ID。加 `-NoBrowser` 可禁止自动打开页面。

这两个本地进程提供真实的 OAuth/MCP 协议形状，但演示授权账号保存在进程内；重启本项目后，请在 OpenTopia 中重新点击一次「连接账号」。生产环境应把这部分替换为企业现有的身份服务，Flow 和业务网页无需改造。

## 2. 在 OpenTopia 手工创建并授权 Connection

1. 打开「插件 → MCP servers」，新建 MCP Server。
2. Transport 选择 `Streamable HTTP`，URL 填 `http://127.0.0.1:8031/mcp`，保存。
3. OpenTopia 会为该远程 MCP 投影一个 OAuth Connection。打开「连接」，找到它并点击「连接账号」。
4. 浏览器会进入本项目的授权页；点击「允许并连接」。
5. 回到 OpenTopia，等待状态变为已验证并刷新能力。

OAuth access/refresh token 只存于 OpenTopia 加密凭据库；不会进入 Flow State、Prompt 或发送页。Webhook 签名密钥由 OpenTopia 生成，分别保存在其加密凭据库和本项目的服务端订阅文件中，用来签名并验证 `case.submitted`，同样不会下发给浏览器。

## 3. 手工创建 Flow

1. 新建 Flow。在 Trigger 节点选择「Connection 事件」。
2. 「触发 Connection」选择刚授权的信贷 Connection。
3. 「触发事件」选择 `信贷案件已提交 · case.submitted`。事件 Schema 会自动生成事件字段。
4. 在 Trigger 的「关联数据」选择推荐项「装载完整信贷案件」。确认参数 `case_id ← @Trigger.event.案件编号`、结果 `/case → @State.case`。该读取只在 Flow Run 真正启动时发生；选择“先人工确认”后，事件进入待处理时不会提前调用。
5. 添加/选择 Agent 节点，先绑定同一个 Connection，并授权以下原子审核操作：

   - `prepare_credit_facts`
   - `verify_credit_sources`
   - `analyze_credit_cashflow`
   - `evaluate_credit_consistency`
   - `plan_credit_review_actions`

6. 在 Agent 的「模型与知识」中选择运行模型，并绑定 SAG 命名空间 `opentopia.audit.credit-review.v1`，然后填写下面的 Prompt。数据准备完成不等于处理规则完成：审核顺序、判断规则、证据要求、知识检索和转人工边界仍必须明确写给 Agent。完整案件直接引用 `@State.case`，原始事件引用 `@Trigger.event`，Action 从 `@Action` 进入，信贷政策检索从 `@Knowledge.library_search.opentopia.audit.credit-review.v1` 进入。

```text
你是运行在 OpenTopia Flow 中的信贷材料审核 Agent。完整案件只从 @State.case 读取；@Trigger.event.摘要 只是事件提示，不是案件事实。所有模型推理、政策检索、证据质检和报告整理都由当前 Flow Agent 通过 OpenTopia Agent Core 完成。

执行约束：@Action.prepare_credit_facts 只调用一次。之后每个 Action 按自己的输入 Schema 直接使用 @State.case 或紧邻上游 Action 的原始返回值，不要在 Prompt 中复制、摘要后回填或重写中间 JSON，也不要把事件摘要混入工具参数。

按顺序执行完整审核：
1. 调用 @Action.prepare_credit_facts，以 @State.case 初始化规范化审查上下文、材料完整性、申请表/收入证明/征信/流水事实和逐字段证据；不得根据 @Trigger.event.摘要 补造事实。
2. 依次调用 @Action.verify_credit_sources、@Action.analyze_credit_cashflow 和 @Action.evaluate_credit_consistency。每一步直接承接上一步原始返回，不自行拼装中间事实。
3. 针对每个 external_knowledge_query 调用 @Knowledge.library_search.opentopia.audit.credit-review.v1。`library_search.` 后面的完整后缀会作为 namespace 参数，检索 query 使用该项的 query，结果必须与 risk_id、risk_code 和 rule_id 对应，不能用知识库结果改写案件事实。
4. 调用 @Action.plan_credit_review_actions，使用一致性评估的原始返回生成补件任务、人工复核任务和电话核验问题。
5. 当前 Agent Core 对所有风险执行证据质检：每条风险至少引用一个工具返回的 evidence_id；没有证据的判断标记为“证据不足”。最后综合结构化事实、风险、政策引用和复核任务生成报告，但不得作出自动通过、拒绝、额度或利率决定。

最终输出 JSON 必须包含 case_id、run_id、status、material_completeness、application_facts、income_facts、credit_summary、salary_stats、cashflow_findings、external_verifications、risk_findings、review_tasks、phone_verification_questions、evidence_citations、policy_citations、processing_steps 和 report。run_id 必须使用当前 OpenTopia Flow 运行上下文中的运行 ID；processing_steps 按实际成功调用顺序列出工具和知识检索步骤。案件事实只能来自 Connection 工具，政策依据只能来自 @Knowledge.library_search.opentopia.audit.credit-review.v1；两类依据必须分开列出并保留引用，不得自行编造申请材料、流水、征信、政策或审批结论。
```

7. 输出 Schema 按上面最终字段声明，将 Agent 输出写入 `@State.review_result`。连接 Trigger → Agent；如需人工放行，再连接 Agent → Human approval → Output，最后校验并激活 Flow。运行 ID、Trigger 装载轨迹、Agent 节点轨迹和每次工具调用都由 OpenTopia Flow 运行记录保存，不再由 MCP 创建第二个隐藏运行。

当前信贷 Connection 只发布案件读取与五个原子审核 Action，不再发布整案运行、运行历史、只读 SQL、项目内 RAG 或报告读取工具，因此不会从 Flow 进入第二套项目 Harness。

## 4. 从业务网页手工发送

1. 打开 `http://127.0.0.1:8030/opentopia-flow`。
2. 页面只读取本项目 `data/synthetic_cases` 中的案件，不会自动发送。
3. 看到「链路已授权」后，选择案件、检查事件预览并生成幂等键。
4. 点击「手动发送信贷案件事件」。
5. 页面显示 OpenTopia 的接收回执；节点进度、人工审批与最终输出请在 OpenTopia「运行记录」查看。

## 链路边界

```text
业务网页 -> 本项目 API -> 已注册的签名 Webhook -> OpenTopia Connection Trigger
         -> get_credit_case -> @State.case -> Flow Agent / Agent Core -> 原子 MCP 审核工具
         -> Agent 调用已绑定 SAG -> Flow Human approval -> Output
```

事件只携带案件编号、摘要和 `credit-review://` 引用。完整材料由 Trigger 在 Run 启动时通过同一 Connection 的只读 `get_credit_case` 装载进 `@State.case`，因此事件摘要不能绕过 Connection 权限成为事实来源。MCP 不决定审核步骤顺序、运行 Agent、检索知识、执行证据质检或生成最终报告；这些规则仍由 Flow 中的 Agent 处理指令定义。
