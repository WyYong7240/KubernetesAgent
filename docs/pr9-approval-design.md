# PR9：精确审批与暂停恢复设计

2026-10-31 更新：代码实现及验证见 [PR9 验收记录](pr9-acceptance.md)。以下保留设计时的基线和要求，实际部署状态以验收记录为准。

日期：2026-10-30。状态：设计完成，尚未实现。代码基线：本地 `dev` 的 `6cde4fc`（PR8）。本文细化总体方案的 PR9 部分；接口、状态和验收以本文为后续实现基线，不表示审批已上线。

用户已确认：允许提交人审批自己的方案，但必须具有 `approver` 权限。沿用 PR7 单账户认证，不新增账户管理系统。PR8 正式业务环境启用工作仍见 [PR8 验收记录](pr8-code-acceptance-20261030.md)。

## 1. 交付结果与边界

PR9 完成申请、审阅、批准、拒绝、撤回、撤销、过期及恢复路径，授权对象是一个封存方案和指定的两份有效报告。等待审批仅保存数据库状态，不占用上下文 Worker、验证租约或 Agent Session。

审批通过后，工单仍处于 `PENDING_APPROVAL`，审批记录显示 `APPROVED`。这里的工单状态表示审批阶段尚未被执行阶段消费；页面明确显示“审批已通过，执行功能尚未开放”。不新增含义重复的工单 `APPROVED` 状态，不进入 `EXECUTING`。

PR9 不创建执行任务、不接入写凭据，不改变 `OperationPolicy.execution_enabled: Literal[False]`。PR10 接入执行领取、最新集群事实检查和原子变更前置条件；PR11 接入健康确认及补偿。PR9 提供可复用的审批资格检查，不能将其返回值作为跳过 PR10 检查的通行证。

## 2. 已核实的实现衔接点

| 当前代码 | PR9 必须一起修改的内容 |
| --- | --- |
| `app/validation/service.py:check_binding` 将 PASSED 限定在 DRY_RUN_PASSED | 拆开绑定内容检查与阶段检查；PASSED 在 DRY_RUN_PASSED、PENDING_APPROVAL 都可有效，其他条件照常校验 |
| `app/validation/worker.py` 只调度 auto_validate，且主动扫描 PASSED | 接入 approval_required；过期时同时关闭审批资格，不能因进入待审批而误作废报告 |
| `app/work_orders/transitions.py` 待审批仅能执行/取消/升级 | 增加 PENDING_APPROVAL → PLAN_READY；PR9 不调用通往 EXECUTING 的转换 |
| `app/security/middleware.py` 将所有普通 POST 限为 operator | 按明确路由/动作匹配审批角色；服务层重复检查可信身份，禁止仅改 UI 权限 |
| `app/api/interaction.py` 控制模式只接受三个值 | 人工控制增加 approval_required，auto_execute_limited 继续拒绝 |
| `app/models/api.py` 事件只允许 manual_only/auto_triage | 保留外部事件限制，防止事件来源直接提高推进级别 |
| `app/work_orders/interaction.py` 可修改控制版本 | 控制版本变化时原审批失效；恢复后必须显式重新验证/申请 |
| `app/security/database.py` 只保护 PR7/8 表 | 同步增加审批表、触发器和运行账号权限检查 |
| `k8sAgentUI/src/components/ValidationPanel.vue` | 增加审批面板入口，撤回校验同时解释审批失效后果 |

PR8 Worker 新生成报告中的固定 limitations 文案同步调整为“验证不等于审批或执行”；历史不可变报告保留原文，UI 标明产生时的能力说明，不能改写历史来伪造当时已开放审批。

核查自动分析入口 `app/agent_gateway/dispatch.py`、`app/work_orders/reanalysis.py`、工单建单/模式解析，确保新模式完整经过采集、分析和验证；不能只改验证 Worker 的枚举。

## 3. 身份与部署规则

新增严格的部署级审批策略，独立于服务器已部署的 PR8 动作策略，避免改变 PR8 policy digest 及 validator 契约。建议入口 `APPROVAL_POLICY_FILE`，默认使用内置 `pr9-default-v1`：

- `require_distinct_approver=false`，允许同人提交和审批。
- `allow_restore_replicas=false`，默认无反向写入授权。
- 审批期限以封存验证的 `expires_at` 为上限；用户只能缩短，不能延长。
- 策略采用严格类型、未知字段拒绝、规范摘要；内容变化立即使旧审批失效。

`require_distinct_approver=true` 时，与申请人的真实身份比较；自动申请与验证提交若无可信人工发起身份，当前单账户实现不能证明双人复核，直接阻止批准并说明部署能力不足。禁止用 `auto_validate` 等系统 actor 字符串冒充第一位人工审批人。启用双人规则需要未来多用户认证支持，不是 PR9 默认部署条件。

角色不隐含继承：admin 不自动等于 approver；批准/拒绝必须明确持有 approver。人工提交需要 operator；撤回申请需要 operator；撤销批准允许当前 approver，或具备 operator 的申请人。所有动作必须在当前工单及精确目标授权范围内。审批页读取允许 viewer 或 approver，避免纯 approver 账号无法审阅；优先由 GET /approvals 返回完整审阅投影，纯 approver 可通过工单链接进入此视图，不要求顺便开放工单列表、Chat 或其他读取 API。

开发模式可用于界面/测试，但其审批带 `development=true`，任何真实执行资格检查必须拒绝。服务身份不能批准、拒绝或撤销人工批准；系统只能申请待审批项和执行失效处理。

## 4. 不可变审批绑定

新增 `app/approvals/{schemas,policy,binding,service,reconciler}.py`。采用 `canonical_hash` 和 UTC 时间，不接受客户端自报报告摘要或集群事实。审批绑定 schema 固定为 `pr9-approval-1`，至少包含：

| 内容 | 来源与约束 |
| --- | --- |
| work_order_id、analysis_generation、attempt_count | 当前工单，不能跨重试或分析代次复用 |
| plan_id、plan_version、plan_hash | 当前静态接受的变更方案；同时重算内容摘要，防止仅比较数据库字段 |
| validation_id、validation_binding_hash | 指定 PASSED 验证任务；复核其完整封存内容 |
| sandbox_report / dry_run_report 的 id、attempt、content_hash | 同一验证任务中实际被接受的成功阶段报告；不能任意挑选历史成功报告 |
| cluster、namespace、kind、name、UID、resourceVersion | 从封存目标提取，禁止只按名称授权 |
| command_spec、dry_run_request、expected_diff | 使用 PR8 封存规范请求；重启沿用同一 restartedAt |
| context_version/hash、snapshot_hash、input_hash | 追溯原事实及输入，不另造或覆盖上下文 |
| operation_binding、静态/能力版本、审批策略摘要 | 复核当前许可与能力身份，不接受审批覆盖硬拒绝 |
| risk_level、verification、recovery | 封存控制面校验后的风险、候选健康判据及注册表恢复类型 |
| compensation、expires_at、submitted_control_revision | 明确授权范围、期限和控制版本 |

报告内容摘要定义为 `canonical_hash({validation_id, attempt, stage, outcome, payload})`，字段按 JSON 规范值序列化；数据库插入时间不作为远端事实时间。验证绑定摘要、方案摘要、审批摘要是不同层级，不能互相代替。重算方案摘要应抽出 PR8 现有构造函数共用，避免另写一套不一致算法。

当前验证报告未单独持久保存“被接受报告 ID”，实现时增加严格选择器：sandbox 成功必须先于最终成功 dry-run，dry-run 必须对应任务最终完成 attempt；两份报告的 binding_hash 必须一致，强制校验阶段必需 checks、capability/tool/image 及清理证据。遇到含糊、缺失或失败之后错误选中历史成功的情况一律拒绝申请。

期限为 `min(validation.expires_at, requested_expires_at)`，未指定则使用 validation.expires_at。不得超过原始事实采集后 15 分钟；数据库时间 `now >= expires_at` 即失效。validator 的“缓存成功仅允许 60 秒内重新取回”是同 ID 传输恢复限制，不是把已接收审批报告的期限统一改成 60 秒，也不能通过重复取回延长期限。

补偿绑定默认 `{kind: "none"}`。部署策略明确允许时，scale_up 可在申请时选择 `restore_pre_execution_replicas`，上限一次，目标 UID 不变，授权期限不晚于本次审批期限，且只允许恢复 PR10 记录的执行前副本数。封存基准副本数，PR10 执行前必须确认该基准仍成立。不能授权任意 rollback.command_spec、任意缩容值或跨目标恢复。restart 只能人工升级，拒绝补偿选项。修改补偿范围必须重新验证并创建新审批。批准人只能同意或拒绝整个绑定，不能在批准时改变范围。过期后即使健康验证尚未完成，也禁止补偿写入并升级人工；未来如需更长补偿窗口须另行设计。

## 5. 数据与追加历史

迁移接在 `20261027_0011` 后，具体 revision 日期以实现当天为准，交付独立 `deploy/pr9-runtime-grants.sql`。

| 表 | 主要字段与保护 |
| --- | --- |
| approval_requests | id、request_key、work_order_id、plan_id、validation_id、binding、binding_hash、requester 身份/类型、reason、expires_at、created_at。整行不可变；validation_id 唯一，一个验证只允许一次申请 |
| approval_events | id、approval_id、sequence、request_key、action、actor_id/kind、可信授权摘要、reason、input_hash、previous/effective_state、resulting_control_revision、created_at。只追加，(approval_id,sequence) 和 request_key 唯一 |
| approval_states | approval_id、work_order_id、state、last_sequence、closed_at。可更新的查询/调度投影，不保存授权正文；每工单最多一个未关闭审批，PENDING 和 APPROVED 都占位 |

请求、事件采用 RESTRICT 外键；运行账号仅 SELECT/INSERT；UPDATE/DELETE/TRUNCATE 由 grants 和触发器共同拒绝。投影仅开放必要列 UPDATE，禁止运行身份删除及更改关联 ID。启动检查识别缺表、表所有者/超级用户/继承绕过权限、禁用保护触发器能力。降级遇到审批历史则拒绝直接删除数据。

事件包括 REQUESTED、APPROVED、REJECTED、WITHDRAWN、REVOKED、EXPIRED、INVALIDATED。APPROVED 事件记录批准人的当前角色/范围及 credential_version 的摘要供追溯；实时资格仍重新核验当前部署身份配置，不能把快照当作永久角色许可。credential_version 变化保守作废旧批准，包括密码轮换；重新登录不会自动恢复旧授权。

状态投影只用于查询和候选筛选；授权检查复核不可变请求、合法事件序列与投影一致性。发生不一致时拒绝资格并告警，不根据投影单独认定批准。新增表不改变 PR8 报告内容。

## 6. 生命周期与状态衔接

| 事件 | 审批有效状态 | 工单状态及处理 |
| --- | --- | --- |
| 人工申请 / 自动提交申请 | PENDING | DRY_RUN_PASSED → PENDING_APPROVAL，释放阶段占用 |
| 有效批准 | APPROVED | 保持 PENDING_APPROVAL；PR9 无执行任务 |
| 拒绝 | REJECTED | 回 PLAN_READY，关闭该验证并保留报告，要求显式重新校验/规划 |
| operator 撤回待审批申请 | WITHDRAWN | 同上；不能用新 request_id 重开原 validation |
| 撤销已批准 | REVOKED | 同上；以后恢复必须新验证、新审批 |
| 报告/审批到期、目标漂移、策略/身份变化 | EXPIRED / INVALIDATED | 同上，显示精确原因 |
| 取消工单 | INVALIDATED（历史批准事件不改写） | CANCELED，取消与关闭资格同事务 |
| 修改控制模式/人工接管/暂停或恢复 | INVALIDATED | 有在途审批时退回 PLAN_READY，关闭验证；不自动恢复旧授权 |

关闭验证指设置 PR8 任务为 WITHDRAWN 或 EXPIRED 并撤销租约，保留全部请求/报告。以上转换一律通过 WorkOrderService，工单 control_revision 递增一次。审批申请和决定也递增 control_revision，让其他页面的并发操作及时冲突；绑定的 submitted_control_revision 用于追溯，不要求批准后工单仍等于申请前版本。资格检查比较最后一个合法审批事件确定的控制版本；审批自身递增被记录，其余控制变更不能静默通过。

新增 PENDING_APPROVAL → PLAN_READY，允许待审批期间只读追问（加入 DISCUSSION_STATUSES）；禁止新诊断、方案替换、上下文刷新。需要改方案先撤回/撤销；之后沿用 PLAN_READY 的显式重新分析或刷新路径。重试旧工单不得继承批准。

验证 Worker、审批服务、取消、控制模式切换共享一个事务内的资格关闭函数，避免各自重复修改状态和 revision。PR10 引入执行后，若执行已领取则撤销不能宣称“已阻止所有写入”，改走取消/对账路径；这一执行竞态由 PR10 验收，PR9 不模拟已执行状态。

## 7. 有效性检查与集群事实

`evaluate_approval` 返回 `effective_state`、`binding_valid`、`invalid_reasons`、`expires_at`、最后一次目标观察及 `execution_enabled=false`。失败原因用固定代码，页面本地化说明。至少覆盖 report_expired、binding_changed、target_drift、policy_changed、identity_changed、scope_denied、control_changed、revoked、canceled。

任何批准必须先复核工单/计划/报告及当前权限，再通过现有只读 MCP 读取精确 Deployment 的 UID/resourceVersion。新增受限 TargetObserver，复用连接、范围校验和输出解析，固定 get 单个 Deployment；不调用模型，不执行用户命令，不重做全量上下文采集，不申请新集群写权限。

采用两阶段处理：先取审阅快照并结束数据库事务，在事务外限时读取目标，再用短事务按锁顺序重读和比较版本。目标观察从读取开始计龄，提交决定时最多 30 秒；远端超时不写批准，可用同 request_id 重试。观察只由服务器内部生成，不能通过 DTO 传入。目标不匹配即失效；MCP 不可用则保持待审批并显示不可确认，不把不可用误判为目标已漂移。

查询不会每次同步读取集群，也不把历史观察显示成实时保证。批准后仍可能发生外部变化；本地有效性是必要条件，PR10 写入前必须再次实时检查并使用 UID/resourceVersion 原子前置条件。文案不得宣称 PR9 能持续监听或原子锁住集群对象。

审批人权限核验从当前 SecuritySettings 解析：当前 user_id、approver、精确 scope、credential_version 必须与授权身份相容。不能通过请求者当前 Principal 替代原批准人核验；如果身份配置无法解析，资格关闭。多进程配置更新要求 API/Worker 一起重启并在恢复扫描时作废旧资格，不声称当前进程能实时感知另一进程的环境变量变化。

新增无外部调用的短事务 Reconciler，建议独立 `python -m app.approvals.reconciler [--once]`，周期 2 秒、每批最多 50 项，处理到期、策略/身份/绑定失效及漏掉的自动申请。即使未启动扫描器或服务刚重启，每个读写资格检查也要即时计算失效；不能依赖后台及时改状态才能阻止使用旧批准。外部目标漂移在批准观察或 PR10 实时检查时发现，后台不轮询整个集群。

## 8. API 与并发协议

统一前缀 `/api/v1/work-orders/{order_id}`；新增 `app/api/approvals.py`，复用 local_only、可信 actor、范围和 CSRF。DTO 全部拒绝未知字段；reason 去空白后 1–1000 字，UUID/摘要/整数严格校验。请求体 request_id 是业务幂等键，响应头 X-Request-ID 继续作为独立调用追踪标识。

| 方法与路径 | 权限 | 输入 |
| --- | --- | --- |
| GET /approvals | viewer 或 approver | 分页；返回历史、有效性、allowed_actions 和禁止原因 |
| POST /validations/{validation_id}/approvals | operator | request_id、control_revision、plan_version/hash、指定 sandbox/dry_run_report_id、reason、可选 expires_at、compensation |
| POST /approvals/{approval_id}/approve | approver | request_id、control_revision、approval_binding_hash、plan_version/hash、reason |
| POST /approvals/{approval_id}/reject | approver | 同上 |
| POST /approvals/{approval_id}/withdraw | operator | request_id、control_revision、approval_binding_hash、reason |
| POST /approvals/{approval_id}/revoke | approver 或有 operator 的申请人 | 同上 |

成功新建返回 201，决定成功/原幂等操作返回 200；404 隐藏越权工单或跨工单 ID；401/403 身份/角色/CSRF；409 版本变化、已决定或幂等键载荷冲突；422 DTO 错误；503 只读目标暂不可确认。批准以外的拒绝/撤回/撤销无需远程观察。

所有路径按 WorkOrder → ValidationRequest → ApprovalState 顺序加锁，再追加事件，避免与 PR8 锁序反转。不使用跨网络调用的数据库事务。申请插入、状态变化、事件、审计同事务提交，提交失败全部回滚。

幂等载荷摘要包括动作、工单、审批/验证 ID、真实 actor、审阅版本、绑定摘要、revision 和 reason；相同 request_id、actor 与相同载荷返回原结果（附当前有效状态），先于旧 revision 冲突判断，但必须先通过当前身份/范围检查。同键不同内容 409。批准成功后撤销，再重放旧批准仅返回历史结果和当前 REVOKED，不能新增批准或恢复资格。

两人同时批准/一人批准一人拒绝：工单锁串行，首个有效决定成功，后者 409。批准与取消：先取消则批准拒绝；先批准则取消同事务关闭资格。并发唯一约束冲突统一转可理解的 409，不暴露 SQL。自动申请使用持久唯一 validation_id 去重，不循环创建批准请求。

## 9. 自动化与人工门控

| 模式 | 自动停止点 | 人工继续 |
| --- | --- | --- |
| manual_only | 等待人工逐阶段启动 | 人工校验后显式申请、审批；PR9 到此停止 |
| auto_triage | 分析与方案完成 | 后续人工提交验证、启动 dry-run、申请和审批 |
| auto_validate | DRY_RUN_PASSED | 显式申请审批，不能隐含升级为 approval_required |
| approval_required + automatic | 唯一候选验证完成后自动申请，停在待审批 | 人工 approve/reject；PR9 审批后仍停止 |
| approval_required + manual | 当前阶段人工门控 | 不自动提交校验或审批申请 |

自动申请只使用当前唯一封存验证，不重跑 sandbox/dry-run；默认最长期限及 compensation=none。多个备选方案维持人工选择。拒绝/撤回/失效后，即使仍处于 automatic，也不自动重新验证或循环申请；沿用 PR8 “该代次已有选择则不自动再选”的约束，必须人工恢复。

工作流默认/来源策略本期仍只允许 manual_only/auto_triage；更高模式由 operator 对具体工单显式设置。auto_validate 原有停止行为不变，auto_execute_limited 仍不开放。审批事件不重新调度上下文采集或 Agent 分析；PR10 才消费有效批准产生独立执行任务。人工控制时，批准不等于人工点击开始执行。

## 10. 界面

新增 `ApprovalPanel.vue` 集成工单详情，复用现有 API 类型及错误提示；在 WorkflowControls 增加 approval_required 并解释停止点。无需独立审批后台或新导航体系。

审阅展示精确集群/namespace/Deployment/UID/RV、动作与规范差异、方案版本/摘要、风险、事实时间、两份报告及期限、最新目标观察时间、健康判据、恢复类型、补偿授权、申请人及决定时间线。自然语言解释不替代结构化授权内容。倒计时用服务端时间校准，仅用于显示。

按服务端 allowed_actions 显示申请/同意/拒绝/撤回/撤销；批准时提交用户正在审阅的版本和绑定摘要，409 刷新并要求重新审阅，不自动重放新的授权。开发身份、权限不足、报告过期、目标不可确认应显示明确原因。审批通过不显示“已修复”，PR9 不渲染可操作执行按钮。

补偿选项仅在部署策略允许且动作支持时出现，默认不选，提交时封存；不能在 approve 弹窗临时扩大授权。页面关闭/刷新/服务重启后从持久记录恢复，不依赖浏览器保存授权状态。

## 11. 实现顺序与验证门槛

1. 抽取共用绑定检查及哈希函数，加入审批策略/schema、三表迁移/约束、运行 grants 与启动检查。
2. 实现申请、事件、资格计算、幂等与统一失效函数；补合法状态转换，联动验证撤回、取消、控制版本。
3. 接入可信身份、精确路由权限、TargetObserver 和 API；实现短事务 Reconciler 与自动模式衔接。
4. 实现审批面板、工作流模式及失效说明；完成自动恢复与端到端验证。

验收按以下矩阵执行，不能仅凭 SQLite 或前端编译宣布交付：

| 验证层 | 必须覆盖 |
| --- | --- |
| 绑定/策略单测 | 严格 schema、摘要重算、错误报告组合、过期边界、重启固定值、补偿默认拒绝/有限允许、策略变化 |
| API 身份与范围 | approver-only 可审阅/决定；operator-only 不能批准；admin 无隐式审批；service/development 无真实资格；CSRF、跨工单/范围、身份撤权 |
| 真实 PostgreSQL | 迁移和 downgrade 保护、运行角色不可篡改历史、唯一在途、两名主体并发、批准/拒绝/取消/撤销竞态、幂等重放/冲突、事务回滚 |
| 生命周期 | PENDING_APPROVAL 不误使报告失效；过期/控制模式/撤回/新方案关闭资格；复用原 validation 申请失败；暂停恢复不复活授权 |
| Worker 与恢复 | approval_required 全链路、auto_validate 不越级、多候选不自动选、拒绝不循环、API/验证/Reconciler/Agent 重启后历史不丢失、无长期锁或等待租约 |
| 目标观察 | 同 UID/RV 通过、名称相同但重建/版本变更拒绝、超时不批准、慢读超龄、远端调用时并发取消、观察后仍要求 PR10 再核验 |
| 浏览器 | 登录→报告→申请→审阅→批准/撤销，角色按钮、过期、409 刷新、刷新恢复；前端生产构建 |
| 真实只读集成 | 在随机 PostgreSQL schema 用真实 sandbox/dry-run + 只读 MCP，scale/restart 验证后申请并批准；验证目标 metadata/spec 前后相同，无 EXECUTING 或执行任务 |

并发两主体可在测试中注入两个可信身份验证业务规则，但不能据此声称生产已有多账户登录。真实集成使用已有 `k8sagentsystem/pr8-test-web`，不扩大服务器或集群权限。数据库/生产部署启用单独记录，不把隔离验收当作业务库迁移完成。

## 12. 用户介入与交付说明

已确认的自审批规则足够启动实现；补偿默认关闭，策略项保留明确有限授权能力。代码设计与默认测试无需新增服务器、证书或集群写权限。

实现期间若真实接入凭据/服务不可用，或正式部署需要业务库迁移和重启，将说明具体阻塞并发请求。双人认证、扩展补偿期限、生产写入均不是本次默认动作。最终实现交付需列出代码、测试、未完成的外部验收及部署步骤；设计文档完成不等于 PR9 代码已交付。
