# PR3 工单工作台 API

2026-10-24 PR7 更新：已实现本地单账号登录、角色及 cluster/namespace 范围授权、DAGGER 防重放、个人会话归属和审计保护。当前迁移 head 为 `20261024_0010`；部署步骤、验证及尚待启用事项见 [PR7 交付记录](pr7-acceptance.md)。PR8–PR12 待实施，RAG 继续延期。下文早期交付记录保留为历史事实。

2026-10-24 实现更新：PR6A 已新增阶段门控、模式配置、工单 Chat 会话与多轮草案交互；实际交付范围和验收状态见 [PR6A 交付记录](pr6a-acceptance.md)。后续章节包含历史交付记录和目标设计，当前实现以交付记录为准；沙箱／dry-run、审批和执行仍未开放。

## 2026-10-24 PR6A 交付与后续范围

PR6A 已按 [工单自动／人工处理与会话交互设计](work-order-interaction-design.md) 交付模式配置、人工接管、阶段启动与可交互会话。自动工单的分析与草案记录可从 Chat 的工单会话目录访问；人工逐阶段启动，开始分析后自动注入上下文并给首版草案，同 Session 可多轮讨论或生成新版。当前自动上限到草案，提交候选校验的 UI 入口禁用、API 返回 501；PR8 接入校验后，人工选择版本并显式提交，自动模式按配置推进。PR7 已补齐可信身份、权限与审计约束；后续校验、审批与执行依赖 PR8–PR11。

以下保留原有接口与页面的交付记录，实际行为以各版本说明为准。

控制面入口为 `app.main:app`，开发端口为 `38889`。工单与 Chat 使用独立后端；Chat 默认代理独立 Agent 服务的 `/api/chat`；工单会话经控制面绑定访问，不将普通聊天线程作为工单 Session。

## 当前身份接口（PR7）

- `POST /api/v1/auth/login`：`{username, password}`，要求允许的 Origin，返回身份、角色和 csrf_token，同时设置 HttpOnly Cookie。
- `GET /api/v1/auth/me`：读取当前登录身份和 CSRF；未登录或过期返回 401。
- `POST /api/v1/auth/logout`：要求 Cookie、Origin、X-CSRF-Token，撤销服务端会话。
- 读取工单要求 viewer，修改和 Chat 要求 operator，处理策略要求 admin；权限不足为 403。工单列表和总数先做 SQL 范围过滤，详情越范围统一 404。
- 后续人工 POST 均需 Cookie、精确 Origin 和 X-CSRF-Token；请求体过大为 413，五次登录失败触发 60 秒锁定（429）。DAGGER 和内部服务使用各自凭据，不能替代用户身份。

## 分页查询

`GET /api/v1/work-orders/search?page=1&page_size=12&status=WAITING_MANUAL&source=dagger`

| 参数 | 规则 |
| --- | --- |
| `page` | 从 1 开始，最大 1000000，默认 1 |
| `page_size` | 1–100，默认 12 |
| `status` | 可选，精确匹配工单状态枚举，不传表示所有状态 |
| `source` | 可选，最长 64 字符，去除首尾空白、转小写后精确匹配来源 |

响应为 `{ "items": [...], "total": 15, "page": 1, "page_size": 12 }`。每项包含原工单字段，以及 `source`、`root_cause_summary`、`scope`、`allowed_actions` 和 `is_demo`。摘要取最早接收的关联事件，按 `received_at, id` 确定；来源过滤匹配任一关联事件，不重复计数。分页数据与总数在同一 SQL 语句中读取；空页也返回正确总数。

列表按 `created_at DESC, id DESC` 稳定排序。当前使用实时页码分页，新增工单或状态变化会改变各页内容，不承诺跨多次请求冻结快照。前端每 5 秒重新读取当前页与选中详情；切换到 Chat、页面不可见、打开操作窗口时暂停轮询。用户也可暂停自动刷新。

原 `GET /api/v1/work-orders?limit=50` 保留裸数组响应，原详情路由保持不变。新增字段不改变事件入口、领取队列或状态机语义。

## 人工操作

`POST /api/v1/work-orders/{id}/trigger`、`/retry`、`/cancel` 继续可不带请求体调用；新增可选请求体：

```json
{ "reason": "已确认影响范围，开始处理" }
```

提供请求体时 `reason` 为必填字符串，最长 1000 字符；去空白后不能为空，不接受额外字段。原因写入对应审计事件的 `details.reason`，与业务状态变更在同一事务内提交。actor 从已认证主体产生，客户端 `X-Actor-Id` 不参与身份或审计决策；审计详情记录服务端生成的 request ID。

工作台要求填写操作原因，操作者显示当前登录账号，并阻止重复提交。网络中断或服务端错误可能意味着操作结果尚未确认，此时不自动重发，提示先关闭窗口并刷新确认。状态冲突返回 409，前端展示冲突并刷新实际状态；404 与 422 分别展示不存在和输入错误提示。

`allowed_actions` 来自后端现有状态约束：

| 条件 | 操作 |
| --- | --- |
| `WAITING_MANUAL` | `trigger` |
| `FAILED`、`ESCALATED` | `retry` |
| 现有状态机允许进入 `CANCELED` 或 `CANCEL_REQUESTED` | `cancel` |

按钮仅提供操作提示，服务端在锁定工单后重新校验。人工操作不会扩展允许的状态迁移。`is_demo` 根据服务端内部 `demo:` 队列判断，不根据事件来源名称或前端参数推断。

## 前后端连接

Vite 开发代理将 `/api/v1` 转发至 `CONTROL_API_TARGET`（默认 `http://127.0.0.1:38889`），将 `/api/chat` 转发至 `CHAT_API_TARGET`（默认 `http://127.0.0.1:38900`）。浏览器默认同源请求，无需打开 CORS。部署静态页面时，可由反向代理继续分流两个路径，或构建时分别配置 `VITE_CONTROL_API_BASE`、`VITE_CHAT_API_BASE`。

直接跨域访问控制面时，设置服务端 `CORS_ORIGINS`，用逗号分隔明确的来源；默认为空。允许 GET/POST、`Content-Type` 和 `X-CSRF-Token`，启用凭据；AUTH_ALLOWED_ORIGINS 同时必须精确允许前端来源。推荐同源反向代理。

## 页面与能力边界

- 工单详情 URL 为 `#/orders/{uuid}`，刷新后从数据库重新读取；Chat 与工单视图切换保留聊天内容、未发送输入及工单选择。
- 事件、审计和原因使用文本插值/JSON 展示；Chat Markdown 经 DOMPurify 净化。根因置信度标注为事件来源报告，不作为控制面校验结论。
- 页面明确标识演示工单、待接入的上下文采集和 Agent Session。PR3 不启动真实处理器、创建分析 Session、运行 LLM 或执行集群命令。
- 无新增数据表或字段；数据库仍使用 `20261020_0002`，无需新增迁移（这是 PR3 交付时的状态）。

![桌面工单与审计](images/pr3-workbench.png)

窄屏布局见 [移动端截图](images/pr3-workbench-mobile.png)。截图为独立测试 schema 中的合成事件，未包含现有业务工单。

## PR4 增量（2026-10-21）

PR4 在详情响应中追加两个可选字段，原有字段与路径不变：

- `context`：最新 `FaultContext` 版本，含 `version`、`completeness`（`complete` / `partial`）、`collected_at`、`context_hash`、`workload`、`payload`、`evidence`（每项含 `source`、`operation`、`status`、`duration_ms`、`bytes`、`error_code`）与 `errors`。
- `analysis_request`：最新 Outbox 行，含 `run_id`、`status`（当前只会是 `PENDING` 或 `CANCELED`/`FAILED`）、`context_version`、`context_hash`、`input_hash`、`dispatch_attempts` 与 `agent_session_id`（PR5 前为 `null`）。

工单列表与详情响应同时新增 `analysis_generation`，人工重试后递增。工作台新增“故障上下文”页签，展示证据表、目标快照、事件、日志、指标与原始 JSON；未采集时显示空状态，不伪造证据。数据库 head 变为 `20261021_0003`（`fault_contexts`、`agent_analysis_requests` 与 `work_orders.analysis_generation`）。PR4 不创建 Agent Session，也不调用诊断服务。

## PR5 增量（2026-10-21）

新增显式重新分析接口，仅允许 `DIAGNOSED` 工单：

```http
POST /api/v1/work-orders/{id}/reanalyze
Content-Type: application/json
Cookie: k8s_session=<登录会话>
Origin: http://127.0.0.1:5173
X-CSRF-Token: <登录或 me 返回的 token>

{ "reason": "需要更深入排查", "context_version": 1 }
```

- 两个字段都可省略；提供 `context_version` 时必须是该工单已存在的不可变上下文版本，否则返回 409。
- 效果：`analysis_generation` 加一、新建一条 `PENDING` Outbox 绑定所选上下文（新 `run_id`、同一 `context_hash`），工单回到 `CONTEXT_READY`，由 Dispatcher 重新提交；旧 Outbox 行与旧诊断结果保留为历史，不再作为当前结果。
- 非 `DIAGNOSED` 状态返回 409；工单不存在返回 404；非法请求体返回 422。
- 详情响应的 `analysis_request` 增加 `result`、`result_version`、`imported_at`；诊断页签展示摘要、证据引用与命令草案，并明确标注 `simulated`。"

## PR5 增量：关联 Session 历史

`GET /api/v1/work-orders/{id}/session` 返回该工单绑定的 Agent Session 摘要：

```json
{
  "work_order_id": "...",
  "agent_session_id": "ec0755cc-...",
  "run_id": "...",
  "messages": [{ "role": "assistant", "content": "…", "run_id": "...", "sequence": 1, "created_at": "..." }],
  "runs": [{ "run_id": "...", "status": "SUCCEEDED", "attempts": 1, "context_version": 1, "finished_at": "...", "result_version": 1, "error_code": null }]
}
```

- 控制面不直接读 `agent_messages`/`analysis_runs`，而是调用 Agent 服务的 `/internal/v1/sessions/{id}`；这样拆分部署时不需要共享表结构。
- 工单尚未绑定 Session 时返回 404；Agent 服务不可用返回 502；未知工单 404。
- 消息与 Run 数量由服务端限制（默认 50 / 20），工作台在“分析结果”页按需加载并提供刷新。
- Session 消息同样来自 mock 引擎，内容标记 `simulated`，不代表真实诊断。
- 页签可直接通过地址打开：`#/orders/{id}?tab=analysis`（也可用 `overview`、`context`、`events`、`audit`），便于分享与浏览器验收。

![PR5 分析结果与 Session 历史](images/pr5-analysis.png)

![PR5 故障上下文证据](images/pr5-context.png)


## PR6 计划投影（2026-10-23）

`GET /api/v1/work-orders/{id}` 与 `GET /api/v1/work-orders/{id}/session` 新增 `command_plans`，包含 `id/version/run_id/analysis_generation/accepted/intent/plan_hash/current/payload/created_at`。payload 保存候选、控制面规范参数、拒绝原因、风险、预期差异、绑定及快照。Session 接口通过 HTTP 读取 Agent 历史，再附加控制面自己的决策，不跨服务写消息表。

`current` 只表示属于当前分析轮次且工单停在 DIAGNOSED/PLAN_READY，不表示仍满足未来执行条件。每项候选为独立备选计划，查询不会进入变更链；存在拒绝时保留诊断和全部决策。`POST /api/v1/work-orders/{id}/reanalyze` 支持 DIAGNOSED/PLAN_READY，生成新 Run/计划版本并保留旧版本；已经进入后续验证/审批状态则拒绝。此接口复用原上下文，不刷新过期快照。

详见 [PR6 交付记录](pr6-acceptance.md)。
