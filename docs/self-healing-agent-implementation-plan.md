# Kubernetes 自检自愈 Agent：PR 实现计划

2026-10-31 PR10 实现与隔离集群验收完成，迁移 `20261031_0013`、账本/互斥、独立 mTLS executor、阶段授权/恢复和 UI 见 [PR10 实现与启用](pr10-execution.md)。真实扩容/重启、提交前后取消和响应丢失只读恢复通过，验收后重新锁定并停用测试 executor。业务写入仍关闭，PR10 已本地提交（本记录随 PR10 提交）；PR9 基线 `8df5805`，业务部署与 PR11 待办。下文保留历史状态。

2026-10-30 PR8 最新状态：外部环境已验收，控制面两个 mTLS adapter、Worker 配置与恢复语义已完成。扩容/重启在隔离 PostgreSQL/API 工单经真实服务达到 DRY_RUN_PASSED、目标不变。正式业务库迁移/授权、部署配置及浏览器复验待完成，PR8 尚未在业务环境启用。首读 [PR8 代码收尾验收](pr8-code-acceptance-20261030.md)；审批与执行仍属后续阶段。下文保留历史。

2026-10-28 PR8-A 代码完成：固定动作注册、严格版本化策略、动作/策略摘要绑定、旧版本拒绝与失效、动作目录及管理员草稿校验导出已实现，详见 [PR8-A 交付说明](pr8a-operations.md)。未部署；外部适配器和真实验收仍属 PR8-B，PR8 整体未完成。

2026-10-28 设计确认：用户已确认完整自愈流程，具体实施以 [自愈工作流具体实现方案](self-healing-workflow-implementation-design.md) 为后续开发基线。PR8 分为 A（固定动作注册表、严格版本化策略、绑定收敛）与 B（真实沙箱及集群 dry-run 接入）；PR9 实现精确审批，PR10 实现受限执行与不确定结果对账，PR11 实现健康确认及有限补偿。新方案已列入计划，尚未因此实现或启用相关能力；已有代码程度以交付记录为准。

2026-10-27 PR8 代码更新：已实现控制面任务/不可变报告、租约恢复、阶段门控及 API/UI，迁移 head 为 `20261027_0011`，尚未部署到业务环境。Linux 沙箱、HTTPS 远程适配器、集群 validator 与准入策略待后续接入和真实验收；默认不产生模拟通过。详见 [PR8 控制面实现](pr8-control-plane.md)。下文同日的“尚未实现”记录属于本轮前的准备阶段。

2026-10-27 进度同步：PR7 已在当前环境完成账号初始化、业务库迁移至 `20261024_0010`、受限运行账号与 Checkpoint 切换，用户确认真实登录及 Chat 只读查询成功；真实上下文采集为 complete 且无错误。新环境的事件入库至候选展示全链路尚待复验。PR8 环境准备已归档至本地 `dev` 的 `9f79d4a`，专用 namespace 为 `k8sagentsystem`，测试 Deployment 两副本就绪；沙箱、dry-run validator、准入策略、校验报告及 UI 流程尚未实现。具体环境与剩余工作见 [PR8 实施准备](pr8-implementation-plan.md)。本轮未重跑历史 317 项全量回归，RAG 和 DAGGER 正式发送端继续延期。

2026-10-24 PR7 更新：已实现本地单账号登录、角色及 cluster/namespace 范围授权、DAGGER 防重放、个人会话归属和审计保护。当前迁移 head 为 `20261024_0010`；部署步骤、验证及尚待启用事项见 [PR7 交付记录](pr7-acceptance.md)。PR8–PR12 待实施，RAG 继续延期。下文早期交付记录保留为历史事实。

2026-10-24 实现更新：PR6A 已新增阶段门控、模式配置、工单 Chat 会话与多轮草案交互；实际交付范围和验收状态见 [PR6A 交付记录](pr6a-acceptance.md)。后续章节包含历史交付记录和目标设计，当前实现以交付记录为准；沙箱／dry-run、审批和执行仍未开放。

> 更新日期：2026-10-31
>
> 设计基线：[self-healing-agent-design.md](self-healing-agent-design.md)
>
> 状态：PR1–PR4 已完成并验证；PR5 核心链路与本轮可靠性修复已通过回归及真实模型 HTTP 闭环验收，RAG 迁移按用户要求延期、不属于本轮范围，详见第 6.2 节。PR6 已交付版本化计划、受限写候选与控制面静态策略闭环，详见第 7.1 节；PR7–PR10 已完成代码与对应隔离验收，PR8–PR10 业务环境启用待办；PR11–PR12 待实施。PR 编号是项目交付序号，不是 GitHub Pull Request 编号。

2026-10-24 设计修订：新增 PR6A，补齐逐阶段人工控制与可从 Chat 访问的工单 Session；详见第 7.2 节及 [工单交互设计](work-order-interaction-design.md)。PR6A 基础交互已交付；后续验证能力不因 PR6A 完成而提前开放。此前 PR5／PR6 验收记录保留为历史交付事实。

交接入口：[Agent 交接说明](agent-handoff.md)。当前本地 `dev` 已包含 PR1–PR10 的交付提交（PR10 为本轮本地提交），下一开发阶段为 PR11；PR4 验证记录见第 5.1 节，PR5 增量记录见第 6.1 节。

2026-10-20 架构修订：上下文 Worker 只做故障上下文预填充与持久交接；诊断、规划与 Chat 由独立部署的 KubernetesAgent 服务提供，每张工单关联独立 Session。PR2 实现与验证记录见第 3.1 节；真实上下文预填充、Outbox 和独立 Agent Session/服务仍按 PR4/PR5 交付，不能将 PR1/PR2 验证视为已完成这些能力。

## 1. 当前基线与 PR1 验证

PR1 已提供独立的 `app/` 控制面、PostgreSQL 持久化、Alembic 初始迁移、版本化事件入口、工单查询、人工触发、取消、重试和状态迁移审计。FastAPI 与 Alembic 共用项目根目录 `.env` 配置，进程环境变量优先；ORM 枚举按 `.value` 持久化。

2026-10-20 的 PR1 验证记录如下（本次架构文档修订未重新执行这些检查）：

| 检查 | 结果 | 覆盖范围 |
| --- | --- | --- |
| 默认测试 | 12 passed，4 skipped | 未提供 `TEST_DATABASE_URL` 时跳过 PostgreSQL 测试 |
| 指定本地测试连接后的全部测试 | 16 passed | 真实 PostgreSQL、HTTP ASGI 路由、单元与配置测试 |
| `python -m alembic current` | `20261019_0001 (head)` | 当前开发数据库迁移版本 |
| `python -m alembic check` | 无新增迁移操作 | 当前 ORM 与数据库结构一致 |
| `git diff --check` | 通过 | 验证开始时工作区无未提交改动 |

真实数据库测试通过 Alembic 在随机 `pr1_test_*` schema 中建表，验证重复迁移、模型一致性、事件首次创建、重复投递、六请求并发幂等、脱敏、人工触发与取消、失败重试、不支持模式拒绝，以及新应用实例读取既有数据；完成后清理测试 schema，不修改现有业务工单。测试中有一条 Starlette/httpx 弃用提示，不影响断言结果。

上述验证通过 ASGI 测试调用 API，未额外启动独立 Uvicorn 进程或浏览器。验证结论限定于 PR1：尚无 Worker、工单关联 Agent Session、诊断、审批或集群执行能力。人工操作接口仍是开发接口，`X-Actor-Id` 只记录调用者声明，正式身份认证安排在 PR7。

## 2. 交付顺序与里程碑

Phase 是设计中的能力阶段，一个 Phase 可以拆成多个 PR。以下拆分优先保持每个 PR 能单独演示、测试和回归。

| PR | 主题 | 设计阶段 | 前置依赖 | 可演示的交付结果 |
| --- | --- | --- | --- | --- |
| PR1 | 工单基础与事件接收，已完成 | Phase 0 / 1 | 无 | 事件持久化、幂等、工单人工操作 |
| PR2 | 上下文 Worker、租约与交接契约，已完成 | Phase 1 | PR1 | 两个 Worker 安全竞争，只读任务可恢复，固化独立 Agent 服务接口 |
| PR3 | Chat UI 内的工单工作台，已完成 | Phase 1 | PR1；进度联调依赖 PR2 | 保留聊天，浏览工单、审计、触发、取消、重试，预留 Session 关联 |
| PR4 | 只读上下文预填充与持久交接意图，已完成 | Phase 2 | PR2 | 真实 FaultContext 落库后释放租约，待分析请求可持久等待 |
| PR5 | 独立 Agent 服务、工单 Session 与诊断草案，核心闭环已验收（RAG 延期） | Phase 2 / 3 | PR2 契约、PR3、PR4 | Chat/工单双入口，Session 异步诊断与命令草案，跨服务结果恢复 |
| PR6 | 结构化计划与命令策略，已实现并验收 | Phase 3 | PR5 | 候选动作转为可审查的 CommandSpec，危险计划被拒绝 |
| PR6A | 工单阶段控制与可交互 Session，已实现并验收 | Phase 3 补充 | PR3–PR6 | 自动分析会话可从 Chat 访问，人工逐阶段启动、同会话生成新版并选择提交 |
| PR7 | 身份认证、权限与审计约束 | 跨阶段部署门槛 | PR3；与 PR4–PR6 可分别开发 | 人工操作绑定可信用户与权限 |
| PR8 | 沙箱与真实集群 dry-run | Phase 4 | PR6、PR6A、PR7 | 计划通过静态、沙箱和目标 API 校验 |
| PR9 | 审批与暂停恢复 | Phase 4 | PR8 | 审批绑定不可变计划，过期与变更使审批失效 |
| PR10 | 受控执行与执行记录 | Phase 5 | PR9 | 在隔离测试集群执行受限动作并记录实际结果 |
| PR11 | 效果验证、补偿回滚与试点 | Phase 5 | PR10 | 从审批到执行、验证、回滚或升级人工完整闭环 |
| PR12 | 灰度与新增动作 | Phase 6 | PR11 稳定运行 | 按单动作增加资源调整、Revision 回退等能力 |

里程碑 A（PR5）：DAGGER 事件 → 工单 → 上下文 Worker 预填充 → 持久化交接 → 独立 Agent 服务的工单 Session → 诊断与命令草案 → 控制面导入与前端展示。普通 Chat 同时可用，后台分析不依赖页面在线。

里程碑 B（PR9）：形成通过验证并绑定审批的计划，仍未开放生产写入。

里程碑 C（PR11）：在明确接入的试点范围完成受控自愈，生产默认 `approval_required`。`auto_execute_limited` 的启用必须另行通过动作、环境与服务范围验收，不能随着执行器上线而默认开放。

### 2.1 贯穿后续 PR 的部署与任务边界

- 工单 API、上下文 Worker 与 KubernetesAgent 服务具有独立生命周期；Worker 不导入或运行诊断/规划图，只通过 HTTP 交接给 Agent 服务。初期可运行一个 Worker，双 Worker 是并发安全验收，不是最低部署数量。
- Agent 服务同时承接 Chat 与工单后台分析，复用诊断/规划能力；每张工单固定关联一个 `work_order` Session，每轮分析有独立 `run_id`。人工重试保留 Session 历史，重新分析使用新 Run；传输重试沿用原 Run。
- 控制面持有工单、FaultContext、Outbox、计划和审计；Agent 服务持有 Session、消息、AnalysisRun、结果与 Checkpoint。可共用 PostgreSQL 实例，但通过服务接口交接，不依赖跨服务事务或跨服务直接写表。
- 控制面的 Dispatcher 提交任务，Reconciler 轮询导入结果；二者可在同一后台进程实现，每次操作持有短任务租约。分析期间不保留上下文 Worker 租约；审批/执行由后续业务任务调度。
- 详细输入绑定、内部 API、取消与恢复协议以设计文档第 5.2–5.4 节为准。结果导入只产生诊断/命令草案，不授权实际集群写入。

## 3. PR2：PostgreSQL 上下文 Worker、租约与交接契约

**目标**：让 `QUEUED` 工单被可靠领取，为上下文预填充建立可恢复框架，并固化与独立 Agent 服务的边界；本 PR 不实现真实采集、模型分析或 Agent 服务部署。

工作内容：

1. 增加独立上下文 Worker 启动入口和处理器接口；API 只提交工单。处理器声明只读与可重入能力，返回上下文准备结果/交接描述，不在 Worker 中加载 LangGraph、诊断 Agent 或规划 Agent。
2. 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 领取到期工单，在短事务内写入租约、状态与审计；远端采集请求在事务之外执行，`WAITING_MANUAL`、未到期、审批中与终态工单不领取。
3. 增加租约续期、到期回收、优雅退出和最大处理时长；使用数据库时间判断租约，避免机器时钟差异。
4. 定义领取代次/令牌（fencing token），续期和结果提交必须同时匹配当前令牌、处理状态与有效租约；租约一旦过期，即使尚未被重新领取，旧 Worker 的续期和结果提交也被拒绝。
5. 保持 `attempt_count` 为人工重试次数，初始为 0；新增独立的自动重试计数与上限，人工重试重置本轮自动预算。领取代次每次领取递增且不重置，不能与上述两种重试计数混用。同步字段迁移、API 说明和回归测试。
6. 对只读、可重入的上下文任务实现有上限的退避重试，通过受控 `PROCESSING → QUEUED` 路径恢复；永久错误进入 `FAILED`，预算耗尽记录原因。取消须清理采集调度并使旧处理器续租和提交失效，不将此回收规则用于分析或集群写任务。
7. 实现开发用确定性处理器和故障注入；只验证任务框架，不能伪造 `FaultContext` 或把测试任务标成真实故障 `RESOLVED`。尚未配置业务处理器的 Worker 默认不消费真实工单。
8. 固化版本化 Agent 网关接口与契约样例：提交/查询/取消、稳定 Run ID、工单到 Session 的绑定、上下文版本/哈希、完整输入哈希、处理轮次及分析代次；提供测试替身验证幂等输入与响应语义。PR2 不发送真实分析请求，不提前声称实现 Outbox 或 Session 持久化。
9. 明确后续采集成功的事务边界：保存 `FaultContext + CONTEXT_READY + audit + Outbox` 后释放采集租约，由独立 Dispatcher/Reconciler 交接；真实表结构与流程在 PR4/PR5 实现。PR2 的开发演示结果仅以隔离测试数据、框架审计与断言呈现，不推进真实业务成功状态。

期望结果与验收：

- 两个独立数据库会话并发领取，同一租约周期内只有一个 Worker 获得工单。
- `WAITING_MANUAL`、未到 `next_run_at` 及终态工单不会被领取。
- 中断 Worker 后，只读任务在租约到期后恢复；旧 Worker 的迟到写入被拒绝。
- 取消与结果提交并发发生时，取消状态不被覆盖；失败与重试都有审计。
- 真实 PostgreSQL 测试覆盖行锁竞争、租约回收和故障恢复，不能用 SQLite 代替这些断言。
- 测试替身验证重复提交使用同一 Run ID、相同 ID 不同输入应冲突，以及分析提交/查询不要求持有上下文租约；这些属于契约验证，真实跨服务验收在 PR5。
- 启动说明区分工单 API、上下文 Worker 与未来独立 Agent 服务；未配置真实处理器时不会领取既有业务工单。

主要交付位置：`app/work_orders/`、独立 Worker 入口、`app/agent_gateway/` 契约、必要的迁移与 PostgreSQL 集成测试。PR4 接真实上下文处理器和 Outbox，PR5 接独立 Agent 服务；不能将其合并为 Worker 内调用 Agent 的实现。

### 3.1 PR2 实施与验证记录（2026-10-20）

已交付 `app/worker.py`、`app/work_orders/{config,handlers,queue,worker}.py`、`app/agent_gateway/contracts.py` 与迁移 `20261020_0002`；复用 PR1 工单服务、人工操作和查询路径。原 API 核心字段保留，增量返回 `auto_retry_count`、`lease_generation`、`processing_deadline_at`、`last_error_code`。`attempt_count` 仍仅计人工重试，自动恢复单独计数；业务队列与演示队列分离，处理器版本不匹配的租约不会被当前 Worker 回收。

| 检查 | 结果 | 范围 |
| --- | --- | --- |
| 默认测试，未设置测试数据库连接 | 26 passed，26 skipped | 跳过需要真实 PostgreSQL 的 API/Worker 测试 |
| 全量测试，指定本地 PostgreSQL 测试连接 | 52 passed | PR1 API 回归、真实 Worker 锁竞争/故障恢复、配置和网关契约 |
| 真实进程中断 | 通过 | 子进程领取后强制终止，租约自然过期后由新 Worker 接管 |
| 空库与 PR1 升级 | 通过 | 随机 schema 使用 Alembic 建表、重复升级、ORM 检查及旧数据保留 |
| 本地开发数据库升级 | `20261020_0002 (head)` | 原工单/事件/审计摘要升级前后一致，ORM 无新增迁移操作 |
| 默认 Worker 启动 | 不消费工单并退出 | 未配置真实业务处理器，明确输出说明 |
| 独立 CLI 四种故障演示 | 通过 | 正常返回、临时错误重试、永久错误、超时预算耗尽 |
| PR1 详情 API 读取演示结果 | 通过 | 四张独立演示工单均可读取新增计数和 Worker 审计 |
| 编译与差异格式检查 | 通过 | `compileall`、`git diff --check`，新增文档的空白、代码围栏与本地链接检查 |

PostgreSQL Worker 测试在随机 `pr2_test_*` schema 内运行并清理，PR1 数据库测试继续使用随机 `pr1_test_*` schema。重点覆盖同一 owner 的代次隔离、未重新领取前的过期提交拒绝、等待锁与持久化过程中到期回滚、心跳与处理上限、临时/永久错误、取消竞争、优雅退出和真实进程强杀恢复。Starlette/httpx 的既有弃用提示仍存在，不影响断言。

开发演示通过 `python -m app.worker --demo --demo-scenario <success|transient|permanent|timeout>` 启动，按 `.env.example` 配置运行；每次新建独立 `demo:<随机ID>` 队列，演示结果保留，可用已有工单详情 API 查看。正常返回进入 `ESCALATED`，审计标明 `framework_result=completed`、`business_analysis_performed=false`；临时故障自动重试，永久故障及超时耗尽进入 `FAILED`。不存在真实采集、诊断、命令执行或故障已修复的验收结论。启动与超时注入命令见 README。

本地四场景联调使用临时配置：租约 0.5 秒、心跳 0.05 秒、单次上限 0.8 秒、自动重试上限 1 次、退避从 0.05 秒起；正常返回为 `ESCALATED / auto_retry_count=0 / lease_generation=1`，临时错误恢复为 `ESCALATED / 1 / 2`，永久错误为 `FAILED / 0 / 1`，超时耗尽为 `FAILED / 1 / 2`。四个场景的 `attempt_count` 均为 0，证明没有混入人工重试计数。通过 ASGI 调用原详情路由验证结果读取，未为本 PR 启动浏览器或独立 Uvicorn；PostgreSQL 测试 schema 清理后余数为 0。

租约默认 30 秒、心跳 5 秒、单次处理上限 300 秒、自动重试上限 3 次、退避从 1 秒指数增长至最多 60 秒、空闲轮询 1 秒、退出等待 10 秒。处理器必须采用可取消的异步调用；优雅退出等待超时后，在租约仍有效时重新排队，否则由到期回收处理。新增审计类型使用迁移扩展数据库约束，已有 Worker 审计时主动拒绝降级，不能为降级删除审计。

网关目前仅为请求/响应模型、规范化哈希、Protocol 与测试替身：没有真实 HTTP 请求、Session 存储、Outbox 表或 `DIAGNOSING` 状态迁移。PR2 已完成任务框架验收，PR4/PR5 仍需各自真实外部联调。

## 4. PR3：Vue 工单工作台

**目标**：让开发人员可以在页面上完成 PR1 已有的工单操作，并观察 PR2 的任务进度。

工作内容：

1. 在现有 Chat UI 增加工单列表、详情和审计时间线，保留随时聊天入口；预留工单关联 Session 的入口和待创建状态。PR5 才接入真实 Session，不能用普通聊天默认线程冒充工单 Session。
2. 后端补充分页、状态/来源过滤和稳定排序；定义列表响应契约，避免只返回固定条数导致遗漏工单。
3. 页面提供人工触发、取消、重试及操作原因输入；由后端校验状态，前端根据允许的操作展示按钮。
4. 使用可配置 API 地址与明确的开发代理/CORS 配置；首版轮询刷新即可，并处理加载、空状态、404、409 和网络失败。
5. 展示原始根因、目标范围、自动化模式、人工/自动重试计数和脱敏事件；不把未经净化的日志或模型文本直接作为 HTML 注入页面。PR5 补齐采集中、待交接、分析中和草案就绪的状态与 Session 展示。

期望结果与验收：

- 从事件样例创建工单后能在列表找到；详情可见事件与审计。
- 人工触发后显示 `QUEUED`，取消后显示 `CANCELED`；非法重复操作清楚显示冲突。
- 刷新浏览器后仍能读取同一工单，不依赖前端内存保留状态。
- 前端构建通过，完成上述核心操作的浏览器验证。正式部署认证在 PR7 接入。

主要交付位置：`k8sAgentUI/`、工单查询 API 和前后端契约。

### 4.1 PR3 实施与验证记录（2026-10-20）

已交付 Vue 工作台导航、工单列表/详情/审计、分页筛选、人工操作原因窗口、5 秒轮询、加载/空状态/异常反馈、详情地址恢复与窄屏布局。Chat 组件保持挂载，切换保留历史、未发送输入和当前工单；原 `/api/chat` 请求格式保留，地址改为可配置同源代理，Markdown 增加 DOMPurify 净化。工单 Session 显示待创建状态，未接入普通聊天线程。

控制面新增 `GET /api/v1/work-orders/search` 分页响应，保留 PR1 裸数组列表与原操作路径。新增响应字段 `allowed_actions`、`is_demo`，列表补齐事件摘要与目标范围。人工操作请求体可选，提供时校验非空原因并与状态变更同事务写入审计，原无请求体客户端继续可用。无数据库结构变化，迁移版本仍为 `20261020_0002`。完整契约见 [工单工作台 API](work-order-api.md)。

| 检查 | 结果 | 范围 |
| --- | --- | --- |
| 全量测试，指定本地 PostgreSQL 测试连接 | 57 passed | PR1/PR2 回归、分页/筛选/同时间戳稳定排序、多事件不重复计数、空页总数、操作原因/冲突、CORS 配置 |
| 默认测试，未指定测试连接 | 28 passed，29 skipped | PostgreSQL 集成测试按约定跳过，保留既有 Starlette/httpx 弃用提示 |
| 前端生产构建 | 通过 | 常用语法高亮语言按需收窄，JS 约 327 kB，无大分包警告 |
| 依赖检查 | 0 vulnerabilities | 增加 DOMPurify，并更新锁文件内兼容版本的前端依赖 |
| 浏览器核心操作 | 通过 | 事件生成的合成工单可见、填写原因后触发/取消、刷新持久化、人工重试计数与审计、脱敏 JSON |
| 浏览器查询与冲突 | 通过 | 15 条数据翻页、来源空结果、另一客户端先触发后的 409、404、后端中断后保留旧数据并暂停详情操作 |
| Chat 兼容 | HTTP 测试替身通过 | 切换保留输入与工单选择、提交原 thread_id 协议、回复可见、恶意 HTML 事件属性被净化；未调用真实 LLM/MCP |
| 390 × 844 窄屏 | 通过 | 单栏列表/详情切换、返回列表，文档宽度与窗口同为 390，无横向溢出 |
| 编译与差异检查 | 通过 | `compileall`、差异空白检查，无新增数据库迁移 |

浏览器验收使用 `tests/workbench_server.py`，通过 Alembic 建立独立 `pr3_ui_*` schema；合成事件与真实 PR2 DemoHandler 记录仅写入该 schema。验收后停止服务并清理测试 schema，未修改原开发工单；最终预览已切回真实开发 API。桌面与窄屏截图见上述接口文档。浏览器使用应用内浏览器完成，browser-act 因无已配置浏览器未使用。

PR3 不实现真实上下文采集、Outbox、独立 Agent 分析、Session 持久化、审批或集群执行。下一步 PR4/PR5 按原边界推进，需用户另行确认。

### 4.2 Chat 页面优化与本地提交（2026-10-21）

PR3 已于本地 `dev` 提交为 `f5b1328`（`feat: add PR3 work-order console to Chat UI`）；随后按用户要求统一 Chat 与工单工作台视觉，提交为 `0266fce`（`feat: refresh Chat UI to match operations console`）。截至本次同步，这两个提交及 PR2 的 `0ce124e` 均尚未推送；远端关系以后续实际 Git 状态为准。

Chat 改版交付会话列表、新对话提问卡片、设置面板、正文复制、代码高亮、手机入口、Enter/Shift+Enter 与中文 IME 处理；兼容原 `/api/chat` 契约及本地历史/预设/操作人存储键。它仍连接旧 Chat 服务，不提供工单关联 Session。细节、截图和验证记录见 [Chat 页面设计](chat-ui.md)。

2026-10-21 的前端生产构建通过（JS 约 334 kB）；桌面、手机和应用内窗口验证通过，独立本地 HTTP 测试替身覆盖发送、503 提示、消息格式、草稿保留、配置恢复、复制和 Markdown 下载，未调用真实模型/MCP。后端全量 `57 passed` 是第 4.1 节 2026-10-20 的验收记录，Chat 改版未重新运行后端全量测试，不能将其日期混为本次结果。

## 5. PR4：只读上下文预填充、FaultContext 与持久交接意图

**目标**：上下文 Worker 为工单预填充真实、可持久化、有证据引用的上下文，完成后释放租约并留下可恢复的 Agent 分析交接意图。

工作内容：

1. 定义 MCP、Prometheus 适配器接口和连接配置；远程 MCP 经 HTTPS 接入，枚举实际工具并显式登记只读白名单。
2. 将 Kubernetes 访问与本地 RAG 服务分开，避免知识库查询依赖本地 kubeconfig 或集群初始化成功。
3. 增加集群/命名空间接入配置与目标范围校验；准备只读 MCP 的固定版本部署示例、命名空间 RBAC 与连接说明。
4. 定义版本化 `FaultContext` 和证据模型并新增迁移：目标 UID/resourceVersion、采集时间、资源快照、指标时间窗、日志摘要、证据来源及完整性。
5. 实现有超时和输出上限的资源、事件、日志与 Prometheus 采集。日志/Trace 若尚无来源，明确记录缺失，不能把不可用数据源当作健康信号。
6. 接入 Worker：`PROCESSING → CONTEXT_READY`。区分可接受的部分证据与关键证据缺失，后者记录失败或升级原因。使用采集租约代次做条件提交，在同一事务写入不可变上下文版本、状态、审计和 `AgentAnalysisRequest` Outbox，再释放租约。
7. 工单详情展示上下文及采集错误；扩展字段级与文本级脱敏，控制日志和模型输入中的凭据泄漏。
8. Outbox 预先保存稳定 `run_id`、工单、处理轮次、分析代次、上下文版本/哈希与待提交输入。取消须使待交接绑定失效；原始输入快照可审计且不携带凭据。PR4 不调用尚未落地的真实 Agent 服务，不创建虚假的 Session；PR5 开启真实 Dispatcher/Reconciler。

期望结果与验收：

- 测试集群中的工单能展示真实 Deployment/Pod 快照、事件、日志摘要和指标来源。
- 读端不可用时 API 仍可接收事件；工单按配置重试或失败，不能伪造采集成功。
- 对未接入命名空间、Secret、exec 和写工具的请求被拒绝；模拟适配器测试与真实只读联调均有记录。
- 在上下文提交前后注入崩溃，不能出现已标 `CONTEXT_READY` 却缺少上下文或提交意图；重复处理不生成重复有效交接请求。
- 采集成功后无活跃上下文租约，待交接意图可跨重启保留；尚无 Agent 服务时工单明确显示待交接，不伪造诊断完成。

外部准备：只读 MCP 地址与认证材料、测试命名空间、Prometheus 地址；可先用记录样本测试，但只有真实联调通过才算该 PR 验收完成。

### 5.1 PR4 实施与验证记录（2026-10-21）

已交付 `app/context/`（配置、范围准入、MCP 客户端、Prometheus 客户端、采集器、单事务 Outbox 处理器）、迁移 `20261021_0003`、Worker 真实模式、详情 API 与工作台“故障上下文”页签。用户提供并验证了开发接入：MCP `http://192.168.3.221:32337/mcp`（Streamable HTTP，13 个只读工具）、Prometheus `http://192.168.3.221:30090`（2.54.1）；PR4 只做只读采集，不调用 Agent 服务。

| 检查 | 结果 | 范围 |
| --- | --- | --- |
| 迁移与 ORM 一致性 | `20261021_0003 (head)`，空库/PR2 升级、重复升级、`alembic check` 无差异 | `fault_contexts`、`agent_analysis_requests`、`analysis_generation`、`context.collected` |
| 真实只读 MCP | 21 个 namespace 可读；`social-network` 87 Pod；`resources_get`/`pods_log`/`events_list` 实调通过；Secret 被 RBAC 拒绝 | 集群级只读身份，控制面强制 namespace 与工具白名单 |
| 真实 Prometheus | `/-/healthy`、instant、query_range 均可用；30s 采集、1 天保留；6 组指标查询 + 1 小时窗口 | KSM 与 cAdvisor 指标覆盖 social-network |
| 真实端到端 | 事件 → `QUEUED` → Worker → `CONTEXT_READY`；context v1 `complete`，41 Pod、0 事件（`empty`）、2 份日志、6 组指标、121 个窗口点；Outbox `PENDING`、租约已释放 | 与 `python -m app.context.smoke` 同一条采集路径 |
| 真实 PostgreSQL 测试 | 9 项通过：原子提交、重复完成、崩溃回滚、取消失效、人工重试 generation、部分证据、目标缺失、Outbox 唯一性、降级拒绝 | 随机 `pr4_test_*` schema |
| 全量回归 | 89 passed（含真实 PostgreSQL）；3 个配置测试因当前沙箱拒绝 pytest tmp 工厂写盘而 error，非代码失败 | PR1–PR3 回归通过 |
| 前端构建 | 通过，JS 340.61 kB / CSS 49.42 kB | 新增“故障上下文”页签，未做浏览器实机验收 |

边界与限制：

- Outbox 仅落 `PENDING`，没有 Dispatcher/Reconciler、没有 Agent Session 或 `DIAGNOSING`；这些仍属 PR5，UI 明确显示“待 PR5 交接”。
- 集群当前没有可读事件，采集器把“无事件”记为 `empty` 证据，不视为健康信号。
- Prometheus 仅保留 1 天，指标窗口默认 1 小时；更长的验证窗口留给 PR11。
- MCP 为明文 HTTP 且无认证，仅可用于开发环境；生产要求 HTTPS + 认证，代码层白名单不因 MCP 权限更大而放宽。
- `trace` 与集中日志未接入，上下文以 `missing` 显式标注，不伪造来源。

## 6. PR5：独立 KubernetesAgent 服务、工单 Session 与诊断草案

**目标**：保留随时 Chat/分析的独立 Agent 服务，新增按工单 Session 执行的持久后台分析能力，完成“预填充 → 跨服务交接 → 诊断/命令草案 → 结果导入与展示”的首个只读闭环。

工作内容：

1. 提供独立 Agent 服务启动入口，将现有 Chat 的 Agent 能力整理为可复用模块，兼容现有聊天入口，并新增工单后台分析入口。工单 Worker 与 Agent 服务分进程，通过 HTTP 接口交接，不能以本地函数调用替代部署边界。
2. 增加 `AgentSession`、消息、`AnalysisRun`、不可变结果及迁移。每张工单唯一关联一个 Session；新处理轮次/重新分析生成新 Run，传输重试复用 Run。Chat 与工单 Session 显式区分，检查服务端关联权限、输入绑定和同 ID 不同输入冲突。
3. 实现设计第 5.3 节的内部提交/查询/取消 API；Session 与 Run 持久接收后返回 `202`，后台运行器使用独立数据库运行租约与代次执行。限制运行时间、总并发和队列长度，为 Chat 与后台分析分配容量，同 Session 的有效分析串行执行。
4. 在 Agent 服务内建立确定性的诊断/规划图；ReAct 只绑定准入的只读工具，可在预填充上下文上补充证据，但不能扩大目标范围。将 Chroma/RAG 封装为知识服务，保留版本与来源；限定模型时间、工具次数和上下文大小，数据源缺失时明确降级。
5. 持久化结构化诊断与命令草案：根因假设、证据引用、置信度、反证、缺失信息、建议动作及展示命令。记录模型、Prompt 版本与输入绑定；格式错误只做有上限的修复。草案由控制面审查，Agent Run 成功不表示故障修复或可执行计划已通过。
6. 接入 PostgreSQL Checkpointer，按 Session/Run 隔离恢复；迁移当前内存聊天状态的使用方式，新会话采用持久化存储，不声称能找回已丢失的内存记录。Checkpoint 与 Run 结果提交的崩溃窗口通过稳定节点标识和幂等落库处理，工单业务事实仍由控制面持有。
7. 实现控制面 Dispatcher/Reconciler：持久领取 PR4 Outbox、提交及按 Run ID 查询对账；确认丢失时查询/同 ID 重发，临时断连退避并受总期限约束。按绑定幂等导入结果，状态、结果和审计同事务提交，不要求跨服务共享事务。
8. 新增 `DIAGNOSING` 状态及迁移：`CONTEXT_READY → DIAGNOSING → DIAGNOSED`；同步取消和失败路径。确认接收、导入结果都检查当前有效 Run/轮次/分析代次/上下文版本。取消、人工重试、分析期限耗尽后使旧 Run 失效，持久补发取消，拒绝迟到结果覆盖当前状态。
9. 在原 Chat UI 的工单详情关联 Session，显示已净化消息、后台进度、证据、诊断与命令草案；刷新和关闭页面不影响后台运行。支持授权追问说明和显式重新分析；同 Session 有在途分析时等待或取消。`DIAGNOSED` 可经人工重新分析进入 `CONTEXT_READY`，绑定选定的不可变上下文、补充输入快照并创建新 Run/Outbox，接收确认后进入 `DIAGNOSING`；旧草案保留为历史并失去当前候选资格。其他阶段首期仅查看/追问说明；重新采集只通过 `FAILED / ESCALATED` 人工重试进行，不能放宽状态转换或覆盖已审批计划。
10. `manual_only` 与 `auto_triage` 在得到草案后停止，不执行写动作。结果落库时已无上下文 Worker 租约，审批与后续执行也不依赖 Agent Session 保持运行。

期望结果与验收：

- 同一故障能在工单详情看到“事件 → 上下文 → 诊断 → 建议草案”及引用证据。
- 中断诊断后可以恢复，不重复生成业务记录；不要求多次 LLM 输出逐字相同。
- 模型输出中的指令或日志中的提示注入不能注册新工具、扩大范围或触发写入。
- 用固定证据样本验证结构与引用，再用真实只读 MCP 和已配置模型完成一次端到端演示。
- 实际分别启动上下文 Worker/控制面交接进程与 Agent 服务，通过 HTTP 完成一次工单分析；浏览器离线时继续执行，返回页面可查看同一 Session 结果。
- 普通 Chat 与至少两张工单 Session 并行使用且上下文不串；同 Session 并发提交按约定串行处理，批量工单不会耗尽全部交互容量。
- 在提交前后、Agent 接收确认前后、结果导入前后分别注入崩溃；同一有效 Run/结果不重复创建，服务端重启可恢复，旧运行器写入被拒绝。
- 分别停止 Agent 服务和上下文 Worker：事件仍可接收、待交接输入保留，独立 Chat 不依赖 Worker；Agent 不可用时 UI 显示明确状态。取消/人工重试与迟到确认、结果竞争时，旧结果不生效。

完成后达到里程碑 A。现有聊天入口兼容、独立服务部署、Session 持久化和工单交接均属于本 PR 的交付内容，不能沿用“聊天整合以后再做”的拆分；可在 PR5 内按服务基础、分析运行、交接/UI 分提交实施。

### 6.1 PR5 增量记录（2026-10-21，进行中）

已交付独立 Agent 服务与控制面交接：

- `app/agent_service/`：配置、内部协议 API、Session/Run 仓储、运行租约与 Runner、确定性 mock 引擎；迁移 `20261021_0004`。
- `app/agent_gateway/`：HTTP 网关客户端、Outbox Dispatcher 与 Reconciler；迁移 `20261021_0005` 新增 `DIAGNOSING`、分析审计与结果列。
- 工作台新增“分析结果”页签，展示 Session/Run 绑定、诊断摘要、证据引用、命令草案与原始 JSON。

```powershell
python -m app.agent_service          # 内部 API，默认 127.0.0.1:38900
python -m app.agent_service.runner   # 后台分析 Runner
python -m app.agent_gateway.dispatch # Outbox Dispatcher + Reconciler
```

| 检查 | 结果 | 范围 |
| --- | --- | --- |
| 内部协议 | `POST /internal/v1/analysis-runs` 持久化 Session+Run 后返回 202；相同 Run/输入幂等复用，相同 Run/不同输入 409；GET/Cancel 幂等，未知 Run 404 | 复用 `app/agent_gateway/contracts.py` 模型与哈希 |
| 数据绑定 | 每张工单唯一 Session；Run 绑定 `run_id + analysis_generation + attempt_count + context_version/hash + input_hash`；`analysis_generation >= 1` | 迁移把 PR4 首轮 generation 从 0 修正为 1 |
| 会话串行 | 部分唯一索引保证每 Session 同时只有一个 `RUNNING`；不同 Session 可并行，跨 Session 竞争由 SKIP LOCKED 处理 | 真实 PostgreSQL 8 项测试 |
| 提交交接 | Dispatcher 短租约领取 Outbox → HTTP 202 → Outbox `SUBMITTED`、工单 `CONTEXT_READY → DIAGNOSING`、记录 Session 绑定；可重试错误按指数退避，永久错误双写 `FAILED` | 真实 PostgreSQL 10 项测试 |
| 结果导入 | Reconciler 轮询并按 `run_id/input_hash/context_hash/analysis_generation/context_version` 校验绑定，校验通过才 `DIAGNOSING → DIAGNOSED` 并保存不可变结果 | 陈旧/外来结果只标记 Outbox，不改业务状态 |
| 取消 | 业务取消把 `PENDING/SUBMITTED` 行置 `CANCELED`；Dispatcher 补发 Agent 取消并记录 `cancel_sent_at`；迟到结果被忽略 | 真实 PostgreSQL |
| 跨进程联调 | Outbox → Dispatcher → 38900 → Runner → Reconciler：工单 `DIAGNOSED`、Outbox `CONFIRMED`、Session 绑定、13 项证据引用、`simulated=true` | 真实上下文（41 Pod）+ mock 引擎，未调用模型 |
| 重新分析 | `DIAGNOSED → CONTEXT_READY`：`analysis_generation+1`、新 Outbox 绑定所选不可变上下文、旧结果保留为历史；仅 `DIAGNOSED` 可调用 | 真实 PostgreSQL 6 项测试 |
| 崩溃窗口 | Agent 已接收但未落地 → 重试沿用同一 `run_id`；结果已取回但未导入 → 恰好导入一次 | 真实 PostgreSQL 2 项测试 |
| 容量限制 | 全局 `max_concurrent_runs` 限制同时运行的 Run；`max_queued_runs` 超限返回 429 + `Retry-After`，幂等重放不受限 | API 与真实 PostgreSQL 测试 |
| 运行超时 | 引擎超过 `max_run_seconds` 以 `run_timeout` 失败，不落结果 | 慢引擎测试 |
| Session 读取 | `GET /internal/v1/sessions/{id}` 返回有界消息与 Run 列表，供后续 UI 展示，不跨服务读表 | 协议与真实 PostgreSQL 测试 |
| Session 展示 | 控制面 `GET /api/v1/work-orders/{id}/session` 代理 Agent 服务的 Session 视图；缺失绑定 404、服务不可用 502；工作台分析页展示消息与 Run 历史 | 网关、代理与真实 PostgreSQL 测试 |
| 浏览器验收 | 真实 API + Agent 服务 + Vite 下用 headless Chrome 打开 `?tab=analysis` / `?tab=context`：诊断、证据表、Session 两条 Run 与消息均来自真实数据；修复了页头“采集/诊断待接入”的过期标识 | 1440px 截图见 `docs/images/pr5-analysis.png`、`pr5-context.png` |
| 并发交接 | 双 Dispatcher 同时领取同一 Outbox 行只提交一次；双 Reconciler 同时导入只落一次结果与一条完成审计 | 真实 PostgreSQL 竞争测试 |
| 真实取消 | 真实 Agent 服务：`DIAGNOSING` → 业务取消 → Outbox `CANCELED` → 补发取消 → Agent Run `CANCELED`（`canceled_before_start`） | 端到端演练 |
| LangGraph 图 | `diagnose → plan → finalize`，模型只填严格 schema；非只读 kubectl 草案在落库前被拒绝 | 图与草案校验测试 |
| Checkpointer | `AsyncPostgresSaver` 以 `session_id:run_id` 为线程持久化，测试使用独立 schema；Runner 重启可恢复同一线程 | 真实 PostgreSQL 测试 |
| 图端到端 | 真实 MCP/Prometheus 上下文 → Dispatcher → LangGraph（recorded 模型）→ Reconciler：`DIAGNOSED`、`engine=langgraph`、13 项证据、0 草案 | 真实服务演练 |
| 模型输出约束 | 结构化输出失败只修复一次，随后 `model_output_invalid`；超时记 `model_timeout`；诊断/草案引用不存在证据记 `invalid_evidence`；非只读草案记 `invalid_draft` | 图与 Runner 测试 |
| Checkpoint 恢复 | 中断后 `ainvoke(None)` 从检查点继续，不重复执行诊断节点 | 图测试 |
| 版本记录 | 结果写入 `model` 与 `prompt_version=pr5-1`，与输入绑定一起持久化 | 图测试 |
| Chat 兼容层 | `POST /api/chat` 保持 `{message, thread_id} → {reply}`；chat Session 按 `thread_id` 唯一、消息按序持久化、历史有界；同 thread 并发轮次行锁串行；未配置模型返回 503，不伪造回复 | SQLite/ASGI 与真实 PostgreSQL 测试 |
| 真实模型诊断 | DeepSeek `deepseek-flash`（JSON 模式，DeepSeek 不支持 `json_schema`）：单次 11.4s、3 条假设、引用真实证据并列出缺失信息 | 真实 API 调用 |
| 真实模型草案 | 同一快照生成 5 条只读 kubectl 草案（rollout status/describe/get/logs/endpoints），均通过只读白名单 | 真实 API 调用 |
| 真实 Chat | `openai:deepseek-flash` 正常回答，`/api/chat` 协议与旧入口一致 | 真实 API 调用 |
| 真实端到端 | generation 3：Dispatcher → LangGraph(openai:deepseek-flash) → Reconciler，`DIAGNOSED`、`CONFIRMED`、20.6s、4 条假设、5 条草案、13 项证据、`simulated=false` | 真实服务 + 真实模型 |
| Chat 工具对齐 | 新 Chat 接入远程 MCP（7 个只读工具）与 Prometheus 固定指标；namespace 白名单与 PR4 一致，Secret 拒绝；真实集群验证：Deployment 表 4.2s、`kube-system` 被 `namespace_not_allowed` 拒绝 | 真实模型 + 真实 MCP |
| 全量回归 | 180 passed（含真实 PostgreSQL），无跳过/失败 | PR1–PR4 回归通过 |

尚未完成（PR5 剩余）：

- 旧 Chat 的 RAG/知识库能力接入新 Chat（远程 MCP 已对齐；旧 `k8sAgent.py` 仅保留参考）。
- 更多并发组合（取消与导入同时发生）与真实模型输出的持续质量观察。

### 6.2 PR5 验收缺陷修复（2026-10-23）

按本轮用户要求，修复范围到 PR5 为止，**不迁移 RAG，不修改已有的 PR6 策略工作**。第 6.1 节保留为历史记录；本轮状态与验证以 [PR5 修复及验收记录](pr5-fixes-acceptance.md) 为准。

- Runner 增加租约续期、租约失效时取消本地模型任务，以及 owner/attempts/有效期三重提交校验；截止时间与回收统一使用数据库时钟。
- LangGraph 引擎实际入口区分首次运行、断点恢复和 END 后结果重放，检查 checkpoint 的输入绑定；已完成 checkpoint 也重新通过当前草案校验。
- Prompt `pr5-2` 保留根因事件、脱敏限长日志、采样趋势与补充输入，并优先保留目标 Pod/指标；模型输入具有共享文本预算。
- PR5 展示草案采用有限只读语法，rollout 仅允许 status/history，核对 namespace、资源和选项的一致性；不引入 PR6 执行策略或执行入口。
- Pod 归属按 selector/labels 判断，不按名称前缀推断；缺少归属信息时明确降级并跳过非 Pod 目标的日志猜测。
- 全量 PR1–PR5 回归连续两次 **212 passed**（含真实 PostgreSQL）；新增真实五进程 HTTP smoke 通过，工单到达 DIAGNOSED，同 Run 只领取一次、Session 可经控制面 HTTP 读取。隔离测试 schema 已清理。

## 7. PR6：结构化 CommandPlan 与本地策略控制

**目标**：将诊断草案转成严格、版本化、经过策略审查的计划。

工作内容：

1. 定义 `CommandPlan`、`CommandSpec`、前置条件、预期差异、风险、回滚/补偿和验证条件，持久化不可变计划版本与规范化哈希。
2. 独立 Agent 服务中的规划 Agent 使用严格结构化输出，不绑定执行工具；控制面按版本化结果协议接收候选参数并独立校验，展示命令必须能够与规范化参数互相核对。计划绑定 Session/Run、输入上下文和处理轮次。
3. 通过命令解析与 kubectl 语义规则拒绝 Shell 控制符、管道、重定向、变量/命令替换及未列入白名单的动作；不能只靠字符串前缀或正则判断安全。
4. 查询也受资源种类和范围约束，禁止借 `get` 读取 Secret；首期变更候选仅 Deployment 受限扩容和滚动重启。
5. 检查目标存在、UID、参数边界、接入标记、HPA/PDB、影响范围、快照与补偿完整性；HPA 管理对象默认拒绝自动扩容。
6. 建立确定性执行目标能力注册表。模型不能选择任意主机、可执行程序或执行通道；能力不足时计划不可执行。
7. 控制面补充计划校验结果而非接受 Agent 自报成功：静态通过后才进入 `PLAN_READY`，拒绝原因可在工作台与关联 Session 查看。查询类计划按只读流程处理，不套用变更审批执行链；Session 中的追问或新草案不能替换已审批版本。

期望结果与验收：

- 合法候选得到稳定的规范化 CommandSpec 与哈希，相同规范数据不因字段顺序变化产生新哈希。
- 注入、越界副本数、跨命名空间、缺失快照/补偿或证据不足的计划被本地拒绝。
- 修改计划生成新版本，不覆盖原计划和审计；工作台明确展示风险和前置条件。
- 覆盖恶意参数、非法 Shell 和资源范围的策略测试通过；此阶段不连接写执行端点。

### 7.1 PR6 交付记录（2026-10-23）

- 版本化 `AnalysisResult` v2 新增 `plan_candidates`，保留 v1/PR5 只读草案兼容。规划模型使用 `pr6-1` Prompt 和严格 schema，不绑定写工具。
- `app/policy/` 以有限 kubectl 语法生成规范参数，独立校验目标绑定、证据、接入标记、快照时效、HPA/PDB、扩容边界、补偿和可用副本验证；模型不能指定执行目标或通道。
- 首期只允许 Deployment 扩容（原副本至少 1、单次增加 1–5、总数不超过 50）和多副本 Deployment 滚动重启。变更风险至少 medium；重启不可逆，失败转人工。写执行通道仍为 UNAVAILABLE。
- 上下文新增只读 namespace 接入标记、HPA 与 PDB 事实。适配真实 MCP 的空结果/表格列表并逐对象读取详情；错误、截断、分页未完成、未知 selector 或过期 PDB 状态不能视为通过。
- 新增 `command_plans` 和迁移 `20261023_0008`，计划逐工单分配版本，绑定 Session/Run、上下文和输入哈希；数据库拒绝 UPDATE/DELETE。结果、计划、审计及状态在同一事务导入，重复/迟到/取消结果不能覆盖当前计划。
- 全部候选静态通过且至少一个变更候选时进入 PLAN_READY；纯查询或存在拒绝仍停 DIAGNOSED。候选是独立备选方案，不表示自动顺序执行。PLAN_READY 可重新分析并保留历史；后续审批状态不开放此入口。
- 工单详情与 Session 代理提供计划决策投影；工作台展示当前/历史版本、风险、规范命令、差异、前置条件、验证与失败处置。
- 详细验收、运行命令、当前真实集群接入限制及截图见 [PR6 交付与验收](pr6-acceptance.md)。PR6 不连接写执行端点，RAG、PR7 认证、PR8 沙箱/dry-run、PR9 审批均未混入本轮。

### 7.2 PR6A：工单阶段控制与可交互 Session（已实现并验收）

设计确认与实施日期：2026-10-24。已通过 292 项回归及真实三轮会话验收，实际边界见 [PR6A 交付记录](pr6a-acceptance.md)。以下保留实施拆分；详细规范见 [工单交互设计](work-order-interaction-design.md)。本节修订旧目标中“人工只控制首次启动”及工单会话仅展示摘要的边界，不改写历史验收结论，不提前实现 PR8 校验。

实施顺序：

1. 增加自动化上限／当前控制权／控制版本与配置来源；定义默认、来源、事件请求和人工修改的优先级。旧数据不自动提升权限。配置及接管 UI 明确显示自动停止点，可信身份集成仍依赖 PR7。
2. 将采集结果提交与是否调度分析分开：人工采集完成后等待开始分析，自动路径持久交接；Session 建立使用幂等 ensure 协议。接管、恢复、取消与任务领取在工单版本下对账。
3. 扩展工单会话轮次协议：首次分析并生成首版草案、继续讨论、明确请求生成新版；固定消息与上下文输入，同 Session 串行，用户重发幂等。保留现有候选 schema、静态策略和不可变版本，不把普通聊天答复当正式候选。
4. 持久化完整可公开消息、上下文／工具摘要与草案关联，增加服务端分页目录和消息接口。旧摘要原样保留，不补造历史，标注真实模型／录制／mock。
5. Chat 增加工单会话分类与稳定直达链接；工单详情增加会话入口和阶段操作。显示当前运行、候选版本及禁止操作的原因，后端复核 allowed_actions。
6. 定义候选选择与后续阶段提交绑定；自动多备选不默认顺序执行，人工模式不自动提交校验。PR6A 仅交付边界和能力状态，PR8 实现持久校验任务与沙箱／dry-run 动作，PR9 对接人工审批。
7. 增加上下文刷新独立动作，保留 Session 与旧版本；校验／审批期间的方案修改须撤回并使旧报告失效，执行中禁止替换。逐阶段人工门控也必须延续至 PR8–PR11。

验收要求：交互设计第 7 节的自动／人工路径、真实模型可见历史、多轮新版、接管竞争、断线幂等、版本隔离和手机 UI 均需覆盖。PR6A 验收不能把未实现的 PR8 校验标成已完成；自动路径完成后续校验的真实验收在 PR8 补齐。RAG 继续延期。

## 8. PR7：可信身份、权限和审计约束

**目标**：让人工触发、取消、重试及后续审批绑定真实身份，并建立部署权限边界。

工作内容：

1. 按已确认的单人局域网部署实现本地密码登录、可撤销服务端会话、CSRF、限速与会话配置失效，不接 OIDC；开发身份仅显式 development 回环模式启用。
2. 定义 viewer、operator、approver、admin 权限与集群/命名空间授权；本轮无多租户，approver 只提供 PR9 角色基础。
3. 后端从可信认证上下文生成审计 actor，停止把 `X-Actor-Id` 视为身份依据；前端同步登录与无权限提示。
4. DAGGER 来源与凭据绑定，补充验签成功、缺失签名、篡改、来源不匹配测试；在现有幂等基础上定义请求防重放时间窗和密钥轮换。
5. 分离迁移账号与运行账号，通过数据库权限限制审计表 UPDATE/DELETE；应用追加审计，运维保留的数据库管理权限单独记录。
6. 为共享环境补齐显式 CORS、配置校验、请求体大小限制、结构化日志和敏感信息处理。
7. 为控制面到 Agent 的内部分析接口增加可信服务身份及授权范围；Chat/Session API 校验用户身份、Session 归属和工单范围，禁止通过猜测 Session/Run ID 跨工单访问。服务身份不能替代人的审批身份，客户端不能通过自报 Session ID 或目标范围提权。

期望结果与验收：

- 无身份为 401、无权限为 403；知道工单 ID 也不能越范围读取或修改。
- 伪造操作者请求头不能冒充其他用户；操作记录可关联可信用户与请求。
- 普通运行账号不能改删审计；迁移仍可用专用账号执行。
- 认证 API 测试和前端登录联调通过。完成前只允许本地开发使用人工操作接口。
- 内部分析接口拒绝未授权提交/查询/取消；工单 Session 和普通 Chat 历史均按用户权限隔离。PR5 本地联调使用明确的开发服务身份配置，PR7 完成前不部署共享环境。

### 8.1 实际交付

上述身份和权限边界已实现。新增迁移 `20261024_0010`、运行角色授权 SQL、密码初始化和测试发送器；旧个人 Chat 不自动认领。真实 PostgreSQL、受限 LOGIN 角色、四进程 HTTP 和浏览器认证链路的结果及启用步骤见 [PR7 交付与验收](pr7-acceptance.md)。真实 DAGGER 发送联调待发送端建设；现有业务服务没有自动切换账号或密码。

## 9. PR8：无凭据沙箱与 server-side dry-run

**目标**：让候选计划经历本地隔离校验和真实目标 API 验证，再进入审批。

工作内容：

1. 实现无生产凭据的容器沙箱，设置资源、超时和网络边界，使用固定版本工具与模拟输入；静态解析错误不进入沙箱。
2. 枚举远端 MCP 的 dry-run 能力；不支持时实现最小 Host Executor 校验通道，只接受规范化请求，使用参数数组且 `shell=False`。
3. 为每个变更动作明确等价的 API dry-run 请求。特别是滚动重启，需要验证对应注解变更，不能假设展示命令具有可用的 dry-run 参数。
4. 保留 RBAC、Admission、对象合法性、资源差异与 Quota/HPA/PDB 检查结果；dry-run 不代表实际滚动一定成功，也不预留资源容量。
5. validator 身份只能发出受控 dry-run 请求；集群准入规则检查 `dryRun` 条件，测试验证身份的实际写入被拒绝。单独 ServiceAccount 名称本身不构成权限隔离。
6. 记录快照、校验报告、目标 UID/resourceVersion、能力版本和报告时效；失败时禁止继续审批。通过后 `PLAN_READY → SANDBOX_PASSED → DRY_RUN_PASSED`。
7. 对接 PR6A 的候选选择、控制版本和阶段动作，持久创建校验请求并绑定计划 ID／版本／哈希。`auto_validate` 自动到验证完成；人工接管或 `manual_only` 在沙箱、dry-run 等业务阶段边界等待显式启动。静态接收检查不算提交后续校验，拒绝用新版本套用旧报告。

期望结果与验收：

- 沙箱无法取得生产凭据或访问生产资源；超时和异常可被终止并记录。
- 测试集群拒绝的 RBAC/Admission 请求，在报告中保留可审查错误，不能标成通过。
- dry-run 前后目标资源没有实际变更；缺少等价校验能力的动作不可执行。
- 集群侧部署清单、受限 validator 及 Host Executor（如需要）均完成真实联调。

## 10. PR9：审批、过期与工作流暂停恢复

2026-10-30 实施细化见 [PR9 精确审批设计](pr9-approval-design.md)：已完成设计，尚未实现。明确采用允许 approver 自审批的单账户模式；PR8 衔接改动随 PR9 一并交付，审批通过仍停留审批阶段，PR10 才接入执行。

**目标**：有效审批只授权一个明确版本的计划，等待审批不占 Worker。

工作内容：

1. 增加 `ApprovalRecord` 模型、迁移和 API，支持同意、拒绝、撤销、过期与操作原因；风险要求双人复核时执行不同身份约束。
2. 审批绑定计划版本/哈希、规范命令、目标 UID 与版本、快照、补偿方案、验证规则及有效期；不能只绑定展示命令。
3. 将 `approval_required` 接入控制面业务流程：验证通过后进入 `PENDING_APPROVAL` 并释放该阶段任务租约，审批事件只重新排队后续业务节点；不重新领取上下文任务，也不要求 Agent Session 或分析 Run 常驻等待审批。
4. 明确 `manual_only`、`auto_triage`、`auto_validate` 的停止点与人工继续方式；自动化模式不能由模型或未授权事件来源提升。
5. 实现 Vue 审批页，展示预期差异、风险、验证与补偿；审批请求携带审阅时的计划版本，处理并发更新冲突。
6. 在审批服务和执行入口共同检查权限、时效与绑定条件；目标版本漂移必须使旧审批不可执行，并要求重新校验/审批。

期望结果与验收：

- 未验证、未审批、已过期/撤销、身份不足或计划已变化时不能进入执行。
- 两名审批人同时操作、审批与取消同时发生，最终结果一致且有审计。
- 重启工单 API/控制面后台进程或 Agent 服务后审批状态不丢失；重复审批消息不产生重复执行任务。Session 后续追问不会授权执行或改变审批绑定。
- 审批期间没有长期数据库锁或常驻 Worker 占用。此时达到里程碑 B。

## 11. PR10：受控执行器与 ExecutionRun

**目标**：在隔离测试集群，将有效审批转为受限、可追踪的实际操作。

工作内容：

1. 增加 `ExecutionRun`、动作执行记录、执行幂等键、请求/响应摘要和目标快照；执行器仅接受通过策略校验的 CommandSpec。
2. 接入受限 `k8s-mcp-execute` 或 Host Executor；诊断 Agent 无写端点、写凭据和路由权限。
3. 提供命名空间 RBAC、准入与网络边界清单，并以真实请求验证。`plan-id`、`approval-id`、`audit-id` 注解用于关联审计，不能单凭可伪造的注解证明审批有效。
4. 执行前再次检查审批、执行阶段的租约令牌、目标 UID/resourceVersion、HPA/PDB 和计划前置条件；实际变更使用可用的原子前置条件，缩小检查与执行之间的竞争窗口。执行阶段令牌不复用上下文租约或 Agent 分析运行代次。
5. 为 scale/restart 分别设计幂等语义；restart 重试不能每次生成新时间戳而触发新一轮滚动。
6. 对远端超时等“效果未知”场景先读取实际状态并对账；不得当作未执行自动重发。只读任务的租约回收规则不能直接应用到写操作。
7. 处理 `EXECUTING` 时的 `CANCEL_REQUESTED`：写入前中止可标 `CANCELED`，已产生变更或效果未知则升级人工并保留事实记录。

期望结果与验收：

- 同一执行任务重复投递不会重复产生副作用；跨 Worker 接管时保留一致执行记录。
- 越权 namespace、Secret、exec、非允许字段修改均由集群边界拒绝。
- 可在隔离测试 Deployment 上审批并执行扩容/重启；执行成功只进入 `VERIFYING`，不能直接标 `RESOLVED`。
- 未完成 PR11 前保留生产写入关闭开关；本 PR 的执行验收仅在隔离测试范围进行。

### 11.1 PR10 交付记录（2026-10-31）

代码与隔离集群验收完成，随本轮 PR10 本地提交归档。实现入口、部署清单及完整证据见 [PR10 实现与启用](pr10-execution.md)。

- 迁移 head：`20261031_0013`；持久执行队列、不可变授权与事件、目标互斥、独立最小权限 mTLS executor、执行 API/UI 已落地。
- 默认回归 463 passed、178 skipped；最终执行专项 19 passed、1 skipped；真实 PostgreSQL、CEL、前端构建及浏览器验证按验收记录分批列示。
- 真实 Kubernetes v1.30.14：独立测试对象扩容、固定时间戳重启、提交前后取消及成功 PATCH 后丢失响应恢复共四个场景通过；未知结果只读对账并升级人工，无重复 PATCH。
- 结束状态：写入启动锁恢复且确认拒绝，executor 为 0 副本，测试对象保留 4 副本，账本保留；业务库未迁移，业务执行保持关闭。
- 后续：PR11 健康验证、有限补偿及人工恢复流程；正式业务迁移/授权、证书运维及启用另行实施。当前 APPLIED 仅到 VERIFYING，不代表修复完成。

## 12. PR11：效果验证、补偿回滚与试点上线

**目标**：依据实际健康信号决定修复是否有效，并对失败或效果未知给出可靠处置。

工作内容：

1. 实现验证窗口、执行前基线、Pod Ready、告警状态、错误率和延迟等条件；阈值与指标选择绑定被审批计划及服务配置。
2. 处理指标缺失、过期、无流量、反复波动和验证超时；没有数据不能视为成功。长时间窗口使用可恢复调度，不长期占用租约。
3. 对扩容实现恢复旧副本数的补偿，执行前再次检查对象与外部变更；补偿同样经过范围、审批授权、前置条件与审计检查。
4. 明确滚动重启不是严格可逆动作：没有已验证的补偿能力时升级人工，不能将“尝试停止滚动”标成 `ROLLED_BACK`。
5. 完成 `VERIFYING → RESOLVED | ROLLED_BACK | ESCALATED | FAILED` 判定，补偿失败或变更来源冲突时升级人工，不覆盖他人的新变更。
6. 工作台展示执行前后证据、执行记录、验证曲线/摘要和补偿结果，关联工单 Session/Run；加入采集积压、Outbox 积压、分析排队/超时、结果导入延迟、租约超时、审批积压、执行失败等运行指标，分别说明控制面与 Agent 存储/Checkpoint 的备份恢复。
7. 完成 CI：默认测试、真实 PostgreSQL、前端构建、隔离 Kubernetes 故障注入；从单个非生产命名空间开始试点，再评估生产人工审批模式。

期望结果与验收：

- 注入可修复故障后可完整演示“事件 → 诊断 → 计划 → 验证 → 审批 → 执行 → 健康确认”。
- 注入恶化和超时场景，分别演示安全补偿、补偿失败升级、数据不足升级。
- 在验证/补偿阶段重启服务后能恢复，不重复执行已有变更。
- 日志、工单审计和 Kubernetes API 审计可按执行标识关联；数据库恢复演练通过。
- 达到里程碑 C；生产默认强制审批。有限自动执行仅在明确非生产接入范围与动作级验收完成后单独启用。

## 13. PR12：灰度与新增动作（按实际需要继续拆分）

**目标**：在已稳定的闭环上逐个扩大动作覆盖，而不是一次开放任意资源修改。

工作内容：

1. 基于 HPA/PDB 和多副本约束实现分批/灰度策略，评估并发故障与跨工单资源冲突。
2. 先增加 requests/limits 建议，再增加基于快照的字段级受控变更和补偿。
3. 增加只允许已验证 Revision 的镜像回退，强制审批并验证回滚后的实际健康状态。
4. 根据真实积压和吞吐量评估 RabbitMQ 作为唤醒辅助；PostgreSQL 仍保留工单和执行事实源，重复消息必须安全。
5. 如需事件关联，使用显式 correlation_key 和确定性规则，补充关联/拆分审计，不能由 LLM 文本相似度直接合并事故。

期望结果与验收：

- 每种新动作单独交付策略、dry-run、权限、审批、执行、补偿和验证测试。
- 原有动作保持回归通过；新增动作不顺带扩大所有服务的权限。
- 达不到明确影响范围或补偿要求的动作只提供建议，不能进入自动执行白名单。

本阶段建议按动作拆成 PR12a、PR12b 等，具体需求明确后再排期。

## 14. 所有后续 PR 的共同交付要求

- PR 描述包含问题、最终行为、依赖、验证方式与运行配置；新增表或字段必须带 Alembic 迁移，不能以 `metadata.create_all()` 代替部署迁移。
- 数据库结构调整后对空库和上一版本数据库验证升级；降级如会丢数据需明示，不对开发或生产数据自动执行破坏性回退。
- 状态机新增恢复边、暂停点或终态时，同步修改设计、服务约束与前端说明。不可为方便调度任意放开状态转换。
- 每个状态迁移和人工决策在同一业务事务内写审计；长流程只能保证可恢复与副作用幂等，不能宣称跨数据库和远端 API 的天然 exactly-once。
- 业务状态、采集租约、分析运行状态分别管理。跨服务交接使用持久 Outbox、稳定 Run ID、输入绑定与结果幂等导入，不允许以 Worker 本地调用诊断/规划图代替独立 Agent 服务；相关 PR 均须验证确认丢失、取消与迟到结果。
- Chat 与工单共享 Agent 能力但隔离 Session、历史输入与并发容量。Session/Run 可追溯到工单、处理轮次和上下文版本，Agent 返回的命令草案必须经控制面策略校验，不能凭消息或 Run 成功状态触发执行。
- 模型、外部日志、MCP 返回均视为不可信输入；授权、策略、路由、执行与成功判定由确定性代码控制。
- 真实 PostgreSQL 锁竞争与迁移测试、隔离集群 dry-run/写入测试按所改能力运行；模拟测试不替代外部适配器的真实验收。
- 每个 PR 更新本文状态与验证证据。若外部依赖未到位，记录“实现完成、真实联调待验收”，不写成端到端已完成。

## 15. PR2 执行顺序（已完成）与后续交接

1. 按独立服务边界固化上下文处理器及 Agent 网关契约，明确 Session/Run、上下文版本、分析代次、幂等提交/查询/取消协议，以及 PR4/PR5 的 Outbox 与结果导入职责；PR2 只提供契约与测试替身。
2. 明确采集领取/重试/取消协议、独立计数字段和租约令牌，更新受控状态恢复规则及所需迁移。分析阶段的 `DIAGNOSING` 与持久 Session 留在 PR5。
3. 实现短事务领取、续租、条件提交和到期回收，再实现独立上下文 Worker 生命周期；不加载 Agent 图。
4. 使用隔离的可控处理器验证正常返回、异常、超时、取消与进程中断，并验证网关契约；默认不消费现有业务工单，不伪造真实上下文或业务成功。
5. 跑真实 PostgreSQL 的双 Worker、租约回收与迟到结果测试，并回归 PR1 的事件、人工操作与幂等测试。
6. 补充启动说明和故障恢复演示；PR4 接真实采集与持久交接意图，PR5 完成独立 Agent 服务、Chat/工单 Session 及跨服务联调。PR3 工作台可在 API 契约稳定后单独推进。

上述 PR2 工作已按第 3.1 节完成，PR3 工作台已按第 4.1 节交付。后续可在具备只读 MCP/Prometheus 条件后进入 PR4，PR5 完成独立 Agent 服务及工单 Session；是否启动由用户另行确认。
