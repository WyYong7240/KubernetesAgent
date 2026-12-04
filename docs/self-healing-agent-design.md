# Kubernetes 自检自愈运维助手：详细设计与实施计划

2026-10-28 流程细化：用户已确认“真实上下文—候选选择—固定动作/策略—沙箱—dry-run—精确审批—执行前复核—受限执行/对账—健康观察—有限补偿或人工升级”的流程。组件契约、版本绑定、异常路径和 PR8–PR11 拆分见 [自愈工作流具体实现方案](self-healing-workflow-implementation-design.md)。该文细化本设计，新增内容属于后续实现计划，不表示已交付或已开启写入。

2026-10-24 PR7 更新：已实现本地单账号登录、角色及 cluster/namespace 范围授权、DAGGER 防重放、个人会话归属和审计保护。当前迁移 head 为 `20261024_0010`；部署步骤、验证及尚待启用事项见 [PR7 交付记录](pr7-acceptance.md)。PR8–PR12 待实施，RAG 继续延期。下文早期交付记录保留为历史事实。

2026-10-24 实现更新：PR6A 已新增阶段门控、模式配置、工单 Chat 会话与多轮草案交互；实际交付范围和验收状态见 [PR6A 交付记录](pr6a-acceptance.md)。后续章节包含历史交付记录和目标设计，当前实现以交付记录为准；沙箱／dry-run、审批和执行仍未开放。

> 状态：已确认的设计基线；2026-10-24 修订自动／人工阶段控制与可交互工单 Session。PR1–PR6 当前交付范围见实现计划；PR6A 基础交互已实现并验收，本文后续验证／执行目标不等同于已实现功能。
>
> 范围：在当前 KubernetesAgent 项目中迭代实现；不包含 DSH 插件
>
> 核心原则：LLM 可以诊断和提出命令计划，但不能绕过策略、审批、权限与审计直接修改集群。

逐 PR 的工作范围、依赖与验收结果见 [PR 实现计划](self-healing-agent-implementation-plan.md)。本文保留架构与能力阶段定义，实现计划记录实际交付拆分和验证状态。

接手项目先读 [Agent 交接说明](agent-handoff.md)。PR5 已交付独立 Agent 服务与 HTTP 交接，PR6 已交付受限写候选和静态策略；沙箱、真实 dry-run、审批与执行尚未交付。2026-10-24 确认的模式配置、阶段门控、Chat 工单会话入口与多轮草案协议见 [工单交互设计](work-order-interaction-design.md)，基础交互已在 PR6A 实现。历史摘要与浏览器本地列表不等同于完整可交互工单会话。

## 1. 目标与边界

系统接收 DAGGER 输出的根因定位事件、外部告警或人工创建的故障事件，形成可见工单。系统自动或人工触发后，由上下文 Worker 预填充 Kubernetes、指标、日志和调用链上下文，再通过服务接口提交给独立部署的 KubernetesAgent 服务。Agent 服务为每张工单维护独立 Session，异步完成诊断与修复命令草案生成；工单控制面接收结果，在本地完成命令策略校验与审批，再通过远程 Kubernetes MCP Server 或受控主机执行器完成验证、执行、回滚和效果确认。

KubernetesAgent 服务同时提供随时可访问的 Chat 入口和后台工单入口，共用诊断、规划与知识检索能力。Worker 不在进程内运行诊断或规划 Agent，也不在模型分析期间持有上下文租约。独立部署指服务进程与生命周期独立，不要求每张工单部署一个 Agent 实例。

### 1.1 本地控制面与远程能力的边界

以下能力必须部署在运行 KubernetesAgent 的本地环境中：

- RootCauseEvent 工单队列、自动化等级与重试机制。
- DAGGER 事件接收、上下文 Worker、工单业务编排与 Agent 服务适配器。
- 独立运行的 KubernetesAgent 服务：Chat、工单 Session、后台分析运行器、LangGraph 与诊断/规划 Agent。
- LLM 提示词、命令解析、策略校验、人工审批、审计和验证判定。
- PostgreSQL 数据库、Vue Chat/工单工作台和各自的 FastAPI 服务入口。
- 对远程 MCP、Prometheus、日志/Trace、Host Executor 的适配器。

集群或受管服务器仅提供以下受控基础设施：

- 远程 Kubernetes MCP Server（只读和受限写入端点）。
- Prometheus 及可选日志/Trace API。
- Kubernetes ServiceAccount、RBAC、准入策略、NetworkPolicy 与 API 审计。
- 仅在必须时部署的无生产凭据沙箱 Runner。
- MCP 不能覆盖的服务器本地命令所需的低权限 Host Executor 或 SSH 白名单入口。

> 远程主机本地命令不可能在没有远程执行通道的情况下执行。Host Executor/SSH 包装器是最小化的远端执行设施，不承载工单、LLM、审批或策略逻辑。

## 2. 总体架构

```text
Vue UI：Chat 页面 + 工单列表/详情/关联 Session
   │ Chat/Session API                 │ 工单 API
   ▼                                  ▼
┌─ 独立 KubernetesAgent 服务 ─┐  ┌─ 工单控制面 ────────────────────────┐
│ Chat Session / 工单 Session │  │ FastAPI / DAGGER 事件入口           │
│ 持久化分析任务与后台运行器  │◄─│ 上下文 Worker → FaultContext        │
│ LangGraph / Checkpointer    │  │ 持久化提交意图 → Dispatcher          │
│ 诊断 Agent / 规划 Agent     │──►│ Reconciler 查询结果 → 业务状态/审计  │
│ 只读工具 / RAG / 远程 LLM   │  │ 策略 / 沙箱 / 审批 / 执行 / 验证     │
└────────────────────────────┘  └─────────────────────────────────────┘
   │ Agent 数据/Checkpoint          │ 工单/上下文/计划/审计/Outbox
   └──────────── PostgreSQL（可同实例，数据写入职责隔离）───────────────┘
   │ 只读 MCP/指标/知识查询          │ 观测读取、受控校验与执行
   ▼                                ▼
集群/服务器：k8s-mcp-read / k8s-mcp-execute / Prometheus / Host Executor
             RBAC / Admission / NetworkPolicy / API Audit
```

远程 MCP 是 Kubernetes 资源访问网关，而不是工作流控制面。诊断 Agent 只连接只读 MCP；写入 MCP 不向 ReAct Agent 注册，只有审批后的本地执行路由器可调用。

### 2.1 部署与数据职责

| 运行单元 | 职责 | 持久化职责 |
| --- | --- | --- |
| 工单 API / 业务服务 | 事件入口、人工操作、状态机、策略与后续审批执行 | 工单、上下文、计划、审计与提交意图的唯一业务写入口 |
| 上下文 Worker | 领取到期工单、预填充只读证据、提交上下文与交接意图 | 经工单业务服务写入，不运行诊断/规划 Agent |
| Dispatcher / Reconciler | 提交分析请求、查询运行状态、校验并导入结果、补发取消 | 短期领取交接/对账任务；不等待一次模型推理完成 |
| KubernetesAgent 服务 | 常驻 Chat API、Session 管理、持久化分析队列及后台诊断/规划 | Agent Session、消息、AnalysisRun、输出与 Checkpoint |

Dispatcher 和 Reconciler 首期可作为控制面后台进程中的两个职责实现，不强制各自单独部署；它们通过 HTTP 调用独立 Agent 服务。Agent 服务内部可有后台运行器，但其租约与上下文 Worker 租约分别管理。初期可只启动一个上下文 Worker 和一个 Agent 服务实例；多实例能力用于并发处理不同工单和故障接管。

各单元可部署于同一控制面主机，也可部署于不同的可信控制面主机并经 HTTPS 连接；Agent 须能独立启动、重启和提供 Chat。工单 API 不依赖模型或 MCP 初始化成功；Agent 服务不可用时，事件仍可入库，上下文与待提交请求保留。Chat 不依赖工单 Worker 存活；只读工具不可用时返回明确的能力降级。共享 PostgreSQL 实例不代表可跨模块任意写表，Agent 不直接更新工单状态或审批/执行记录。

## 3. 统一 RootCauseEvent Work Queue

首期使用 PostgreSQL 实现唯一的持久化工单队列，不要求 RabbitMQ。DAGGER、告警平台和人工创建的事件均进入：

```text
POST /api/v1/root-cause-events
```

接收端在单一数据库事务内执行：

```text
校验来源与签名 → 幂等/去重 → 创建或关联工单 → 写入审计事件 → 排队或等待人工
```

首期的幂等键为 `(source, external_event_id)`：完全重复的投递返回既有事件和工单，不再新增审计事件。跨事件的关联（同一故障的后续告警）必须使用显式的 `correlation_key` 或人工操作；首期不根据 LLM 或文本相似度自动合并，避免错误合并事故。

上下文 Worker 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 和租约字段领取到期 `QUEUED` 工单。采集完成后，在同一事务中保存不可变上下文版本、转为 `CONTEXT_READY`、追加审计并释放上下文租约。目标设计中，自动模式同时保存可调度的分析提交意图；人工模式等待显式开始分析时才创建该意图。Dispatcher 提交获准任务给独立 Agent 服务，Reconciler 定期查询并导入结果。分析、Chat 和等待审批均不占用上下文 Worker；后续审批、执行与验证由控制面对应阶段的任务驱动，不重新运行上下文采集。

### 3.1 自动化等级

| 模式 | 行为 |
| --- | --- |
| `manual_only` | 每个业务阶段人工启动；开始分析后自动注入上下文并生成首版草案，后续讨论／新版生成留在同一 Session，人工选择版本提交校验。 |
| `auto_triage` | 自动采集上下文、诊断并生成候选计划。 |
| `auto_validate` | 自动完成本地校验、沙箱和 server-side dry-run。 |
| `approval_required` | 验证通过后等待人工审批；生产默认。 |
| `auto_execute_limited` | 仅非生产、已接入服务、低风险且明确允许的动作可执行。 |

自动化等级是自动推进上限，当前控制权另用拟议 `control_mode` 表达；人工接管可暂停自动推进，不修改原上限。`auto_triage` 保持到草案停止；自动推进到校验的目标流程需 `auto_validate` 或 `approval_required`。模式由授权配置指定，不由模型判断；默认／来源配置、UI 入口、切换竞争和兼容规则见 [交互设计第 3 节](work-order-interaction-design.md#3-模式配置与人工接管)。当前仅接受前两种枚举，后续等级不会因文档修订自动开放。

### 3.2 状态机

```text
RECEIVED
→ WAITING_MANUAL | QUEUED
WAITING_MANUAL --人工触发--> QUEUED
→ PROCESSING
→ CONTEXT_READY
→ DIAGNOSING
→ DIAGNOSED
→ PLAN_READY
→ SANDBOX_PASSED
→ DRY_RUN_PASSED
→ PENDING_APPROVAL
→ EXECUTING
→ VERIFYING
→ RESOLVED | ROLLED_BACK | ESCALATED | FAILED
```

任一尚未执行的非终态工单可以取消：

```text
RECEIVED | WAITING_MANUAL | QUEUED | PROCESSING | CONTEXT_READY | DIAGNOSING |
DIAGNOSED | PLAN_READY | SANDBOX_PASSED | DRY_RUN_PASSED |
PENDING_APPROVAL --取消--> CANCELED
```

`EXECUTING` 或 `VERIFYING` 收到取消请求时先进入 `CANCEL_REQUESTED`。执行器确认尚未产生写入时才转为 `CANCELED`；若已经产生变更，则进入 `ESCALATED` 并由人工决定验证或回滚，不能把已变更的集群误标为“已取消”。`RESOLVED`、`ROLLED_BACK`、`ESCALATED`、`FAILED` 与 `CANCELED` 是终态；仅人工重试可以将 `FAILED` 或 `ESCALATED` 创建为新的处理尝试并重新入队。
每次状态迁移均产生不可变的 `audit_events` 记录。当前状态保留在 `work_orders`，完整历史从审计事件重建。

`PROCESSING` 表示上下文采集中；`CONTEXT_READY` 表示上下文已落库且待交接；`DIAGNOSING` 表示 Agent 服务已持久接收分析任务，包含服务端排队与运行；`DIAGNOSED` 表示控制面已校验并落库诊断和命令草案。`DIAGNOSING` 已在 PR5 的迁移中新增，`CONTEXT_READY → DIAGNOSING → DIAGNOSED` 已由 Dispatcher/Reconciler 驱动。

仅只读、可重入的上下文任务允许经受控恢复路径 `PROCESSING → QUEUED` 自动重试或租约回收。`attempt_count` 保持 PR1 语义：初始为 0，仅人工重试递增；自动恢复单独计数且有上限，人工重试开启新一轮预算。上下文租约代次单调递增且不随人工重试归零。分析提交重试沿用同一 `run_id`，不因网络重试创建新的处理尝试；分析运行恢复由 Agent 服务自己的运行租约和 Checkpoint 管理。

PR2 已落地 `auto_retry_count`、`lease_generation`、`lease_handler`、`lease_started_at`、`processing_deadline_at`、`last_error_code` 与 `queue_name`。默认业务队列为 `context`，开发处理器只允许在 `demo:<随机ID>` 队列启动，事件 API 不接受指定队列的外部字段。Worker 只回收当前队列且处理器版本匹配的采集租约，不能回收不明处理阶段。处理截止时间按单次领取固定，续租不能延长；自动失败、租约回收和优雅退出超时的重新排队均消耗有限预算。

默认启动 `python -m app.worker` 会明确报告未配置业务处理器并退出，不领取或回收真实工单。隔离演示通过 `--demo` 启动，正常返回仅记录 `worker.demo_completed` 并以 `ESCALATED` 明示仍需人工处理，不创建上下文、计划或 Outbox。采集结果接口预留 DB-only 持久化钩子，PR4 用它在同一受租约保护的短事务内提交真实上下文和交接意图。现有 API 路径、请求及核心字段保持，查询响应增量提供自动计数、租约代次、截止时间与错误码。

## 4. 本地模块设计

| 模块 | 职责 | 首期实现 |
| --- | --- | --- |
| `event_ingress` | 接收 DAGGER/告警/人工事件；鉴权、校验、幂等 | FastAPI + Pydantic |
| `work_orders` | 工单状态、上下文任务租约、重试、取消、Outbox 与自动化路由 | PostgreSQL + SQLAlchemy Async |
| `agent_gateway` | 分析任务提交、状态查询、取消和结果导入 | HTTP 适配器 + Dispatcher / Reconciler |
| `agent_service` | 独立 Chat/工单 API、Session 隔离、分析队列与运行租约 | 独立 FastAPI 入口 + PostgreSQL |
| `orchestration` | Agent 服务内部诊断/规划状态图及节点恢复；不管理业务审批执行 | LangGraph + PostgreSQL Checkpointer |
| `context_builder` | Worker 预填充根因、K8s 快照、指标、日志、Trace | 异步适配器 + `FaultContext` |
| `diagnosis_agent` | 在 Agent 服务内基于证据补充诊断和排查结论 | ReAct，只绑定只读工具 |
| `knowledge_service` | 查询内部 SOP 和 K8s 文档 | 现有 Chroma/RAG 重构为服务 |
| `planner_agent` | 在 Agent 服务内生成候选命令、前置条件、回滚和验证要求 | LLM 严格 Pydantic 结构化输出 |
| `command_guard` | 解析命令、白名单、风险和回滚规则 | AST + kubectl 语义校验 |
| `sandbox_runner` | 不带生产凭据的预执行校验 | 本地受限容器 |
| `cluster_validator` | 真实 API server dry-run 和影响分析 | MCP/Host Executor 适配器 |
| `approval_service` | 审批、超时、撤销、双人复核 | API + Vue 工作台 |
| `execution_router` | 为已审批命令选择执行目标 | 确定性规则代码 |
| `verification_service` | 对比修复前后 SLO、告警与资源健康度 | Prometheus + MCP 读取 |
| `rollback_service` | 选择和执行预校验补偿操作 | 基于执行前快照 |
| `audit_service` | 记录完整链路，脱敏敏感数据 | 追加式 PostgreSQL 表 |

建议目录：

```text
app/
  api/                 # 工单 FastAPI 路由与鉴权
  db/                  # 会话、迁移、仓储
  models/              # Pydantic/SQLAlchemy 数据模型
  work_orders/         # 业务队列、上下文租约、状态机与提交意图
  agent_gateway/       # Agent HTTP 客户端、提交与结果对账
  agent_service/       # 独立服务入口、Session、分析队列与运行器
  orchestration/       # Agent 服务内 LangGraph 图与恢复逻辑
  context/             # Worker 的证据归一化与采集适配器
  agents/              # Agent 服务调用的 diagnosis_agent、planner_agent
  policy/              # command_guard、allowlist、risk、rollback
  adapters/            # MCP、Prometheus、Host Executor
  validation/          # sandbox、cluster_dry_run
  execution/           # router 与执行记录
  verification/        # 指标、资源、告警判定
  audit/               # 审计事件
```

## 5. Agent 与流程编排

保留现有项目随时访问 Chat 与分析的服务形态，将诊断和规划能力收敛到独立 KubernetesAgent 服务。Chat 与工单使用同一套 Agent 能力及 Session 基础设施，但使用不同入口和明确的任务类型。工单分析采用确定性的诊断/规划状态图，现有 `Supervisor → OPS / RESEARCH / CHAT` 的任意路由不能作为工单业务状态迁移或集群写入的授权依据。

| 角色 | 范式 | 权限 |
| --- | --- | --- |
| 控制面工单编排器 | 确定性业务状态机 | 通过受控模块管理交接、审批与执行 |
| 上下文 Worker | 确定性只读采集 | 只读观测接口，不加载诊断/规划图 |
| Agent 服务内诊断 Agent | ReAct | 只读 MCP、指标、日志、RAG |
| Agent 服务内规划 Agent | 结构化输出 | 不绑定执行工具 |
| 控制面策略/执行/回滚/验证 | 普通代码 | 通过受控适配器调用远端 |

普通聊天可继续保留 `CHAT` 节点，支持人工发起分析；工单后台运行无需浏览器在线或用户先发送聊天消息。两种入口均不能通过聊天文本绕过策略、审批或直接调用集群写端点。

### 5.1 故障上下文

`FaultContext` 使用摘要与证据引用，避免向模型输入未经压缩的全量日志和指标：

```json
{
  "incident_id": "inc-20261018-001",
  "scope": {
    "cluster": "prod-cn-01",
    "namespace": "payments",
    "workload": {
      "kind": "Deployment",
      "name": "checkout-api",
      "uid": "...",
      "resource_version": "..."
    }
  },
  "root_cause": {
    "source": "dagger",
    "confidence": 0.87,
    "summary": "数据库连接池耗尽导致请求超时",
    "evidence_refs": ["metric:db_pool", "log:timeout", "trace:abc"]
  },
  "risk": {
    "environment": "production",
    "level": "high",
    "blast_radius": "single-workload"
  }
}
```

### 5.2 工单 Session 与分析运行

- `AgentSession` 分为 `chat` 和 `work_order` 两类。普通 Chat 由用户创建 Session；工单 Session 由控制面按稳定的 `work_order_id` 关联键创建，一张工单固定关联一个 Session，二者由服务端唯一约束保证绑定，不能复用默认 `thread_id`。PR5 已实现 chat Session 按客户端 `thread_id` 唯一持久化、消息按序保存与有界历史；`POST /api/chat` 与旧入口同形，未配置模型时返回 503。
- Session 是对话与分析历史容器；`AnalysisRun` 是一次明确输入下的后台诊断/规划运行。人工重试仍使用原工单 Session，但创建新的 `run_id`，绑定当次 `attempt_count`、上下文版本/哈希与控制面分析代次。自动传输重试不创建新 Run。
- 每个 Run 使用独立 Checkpoint 标识，例如 `session_id + run_id`，恢复同一 Run 复用该标识。旧轮次的消息和结果保留为历史，本轮模型输入只包含显式选择并标明来源的历史，不能自动把旧结论当作本轮证据。
- 首期同一工单 Session 的有效分析 Run 串行执行；数据库运行租约、代次与条件提交约束跨进程竞争，不能只依赖进程内锁。不同 Session 可并发；服务已实现总并发（`max_concurrent_runs`）、排队长度（`max_queued_runs`）和单次时长（`max_run_seconds`）上限，工具调用次数上限随真实模型接入补齐，交互 Chat 与后台工单的独立容量分配留待 Chat 迁移。
- `GET /internal/v1/sessions/{id}` 提供有界消息与 Run 历史，控制面以 `/api/v1/work-orders/{id}/session` 代理，避免跨服务读表；UI 可从工单进入关联 Session，查看上下文摘要、消息、运行状态、诊断和命令草案，不展示模型内部思维链。Chat 已改为独立服务内的有界工具循环，使用与 PR4 相同的远程 MCP/Prometheus 准入规则（Secret 与越权 namespace 拒绝）；RAG 知识库接入仍待后续。经权限校验后可补充信息并显式发起新一轮分析；有后台 Run 时先等待或取消，不并发修改同一 Session。
- 追问与重新分析不直接推进工单执行。新上下文或计划生成新版本；已审批计划保持不可变，发生变更时按审批规则重新校验。`DIAGNOSED` 工单已可通过显式重新分析操作进入 `CONTEXT_READY`：绑定选定或最新的不可变上下文，`analysis_generation` 加一并创建新 Run/Outbox，接收确认后进入 `DIAGNOSING`；旧结果保留为历史。其他业务阶段首期仅允许查看、追问说明。新一轮启动时原草案保留为历史并失去当前候选资格。首期重新采集只通过 `FAILED / ESCALATED` 的人工重试入口进行，其他阶段不提供隐式重新采集，不能由聊天消息放宽状态转换。

### 5.2.1 自动／人工会话交互补充（2026-10-24，PR6A）

Chat 页面必须从服务端列出工单 Session，工单详情可直达同一聊天窗口。自动分析无需用户先发消息，人工启动分析也自动生成首版草案；后续多轮讨论与明确要求生成新版分开处理。完整公开答复、上下文摘要／版本、工具摘要及候选卡片持久保存，终态只读，旧摘要不补造完整对话。

人工模式采集后停在 `CONTEXT_READY`，点击开始分析才持久创建可调度 Outbox；自动模式仍在采集事务中保存交接意图。建立空 Session 与启动 Run 分离，通过内部幂等接口关联，不在 Worker 中运行模型。上述规则修订本文原先无条件“采集后立即交接”的目标描述，具体控制版本与事务边界见 [交互设计](work-order-interaction-design.md)。

候选接收时的静态策略检查始终执行；后续沙箱／dry-run 是独立阶段。人工选择候选版本提交，自动路径在策略上限允许且候选选择唯一时提交，多项备选转人工选择。Session 消息或新草案不能改写已提交计划与审批绑定。

### 5.3 异步服务协议与结果交接

以下是 PR2 固化、PR4/PR5 分阶段实现的版本化内部契约；PR5 已实现独立服务 Session/Run 持久化、Dispatcher/Reconciler 与结果导入。UI 通过公开 Chat/Session 接口访问，后台工单接口仅允许控制面服务身份调用。

PR2 提供了 `app/agent_gateway/contracts.py` 的版本化请求/响应模型、规范化哈希和网关 Protocol。PR4 的 Outbox 直接保存该 `AnalysisRequest` 信封；PR5 的 Agent 服务持久接收后返回 `202`，使用独立的运行租约执行。控制面 `app/agent_gateway/dispatch.py` 的 Dispatcher 提交并驱动 `CONTEXT_READY → DIAGNOSING`，Reconciler 校验绑定后导入结果并驱动 `DIAGNOSING → DIAGNOSED`；当前引擎为 LangGraph 图；未配置凭据时使用 `recorded` 确定性模型（结果标记 `simulated`），配置后可切换到 OpenAI 兼容 provider。DeepSeek 不支持 `json_schema` 响应格式，因此 provider 使用 JSON 模式并在提示词中注入 schema，仍由严格 Pydantic 校验兜底。

| 接口 | 语义 |
| --- | --- |
| `POST /internal/v1/analysis-runs` | 幂等创建或关联工单 Session，并持久接收 Run；持久化后返回 `202` 与 `session_id`、`run_id`、当前运行状态，不等待模型完成 |
| `GET /internal/v1/analysis-runs/{run_id}` | 查询绑定信息、运行状态及完成后的不可变结果；用于重启后的对账 |
| `POST /internal/v1/analysis-runs/{run_id}/cancel` | 幂等请求取消运行；已经完成则返回实际状态，业务端仍决定结果是否有效 |

提交至少包含 `schema_version`、`work_order_id`、`run_id`、`attempt_count`、`analysis_generation`、`context_version`、`context_hash`、脱敏的不可变 `FaultContext` 快照、授权目标范围与任务类型。若使用补充消息或历史，必须固定其版本/内容快照；整个规范化输入另计算 `input_hash`，不能只比较上下文哈希而漏掉补充消息变化。关联 Session 由服务端创建/查找，不能靠客户端任意指定别的 Session。输入不包含集群写凭据或审批授权；工具权限由可信服务策略限定，不能由事件文本或模型输出提升。

`run_id` 是幂等键，相同 ID 与相同规范化输入返回既有运行；相同 ID 但输入哈希不同返回冲突。服务端运行状态为 `QUEUED / RUNNING / SUCCEEDED / FAILED / CANCELED`，与工单业务状态分别保存。`SUCCEEDED` 仅表示诊断及草案已产出，不能表示故障已修复或授权执行。

1. 上下文 Worker 在业务事务内保存 `FaultContext`、工单状态和审计，再释放租约；自动模式同时保存待提交的 `AgentAnalysisRequest`（Outbox），人工模式在后续开始分析动作的事务内创建 Outbox。创建与领取都核对控制版本；不在事务中发 HTTP，也不在本地调用 Agent 图。
2. Dispatcher 短期领取 Outbox，用预先持久化的 `run_id` 提交。HTTP 超时或确认丢失时先按 ID 查询，必要时以同一 ID、同一输入重发。Agent 仅在 Session 与任务都持久化后确认接收，不能使用无法恢复的内存后台任务冒充持久接收。
3. 控制面确认已接收后将当前有效工单转为 `DIAGNOSING` 并保存 Session 绑定。若确认前崩溃，接管者通过同一 ID 对账，不重复创建 Session 或 Run；若已完成，可在同一事务补记接收并导入结果。
4. Reconciler 通过定期查询获取状态与结果，每次查询使用短任务租约，查询间隔不持有上下文租约或长事务。首期以轮询为准，不依赖回调送达或浏览器 SSE 连接；未来回调仅作唤醒提示，仍按 ID 查询确认。
5. 结果包含 Session/Run 标识、输入绑定、输出版本、诊断、证据引用、命令草案和错误摘要。控制面校验结构、目标范围和当前有效绑定，在同一事务中幂等保存结果、更新工单与审计。重复查询不重复落库；未通过校验的结果不能进入 `DIAGNOSED`。当前有效 Run 的永久失败，或无业务取消却在服务端终止取消，须导入错误并按失败规则结束，不能让工单永久停在分析中；已有业务取消时保持 `CANCELED`。

### 5.4 两侧故障恢复与取消

上下文租约令牌仅保护采集阶段，不能作为已经交接给 Agent 的长期结果令牌。分析阶段使用持久的 `run_id + analysis_generation + attempt_count + context_version/hash` 绑定；控制面重新分析、人工重试或取消时，在事务内使旧绑定失效。取消同时写入待投递取消请求，若提交尚在途则用同一 Run 对账并补发取消。

已提交的业务取消状态不能被迟到的接收确认、分析结果或错误覆盖。PR5 已实现取消标记与补发：业务取消把 `PENDING/SUBMITTED` Outbox 行置为取消，Dispatcher 对已接收的 Run 调用服务取消接口并记录 `cancel_sent_at`，迟到结果只标记 Outbox、不改业务状态。Agent 侧取消是尽力中止模型/工具请求，不能保证外部请求立即停止；控制面仍通过绑定检查阻止旧结果生效。过时结果可保留在原 Session 历史中并标记不再适用于当前工单，不能修改当前计划。

Agent 服务的后台运行器使用独立运行租约、数据库时间、运行代次与持久化截止时间管理只读任务，服务重启后从队列/Checkpoint 恢复；旧运行器不能提交新代次的结果。Checkpoint 负责节点恢复，持久化 Run/结果负责服务协议事实，工单表负责业务状态，三者不能互相替代。模型调用重放可能有额外费用和不同输出，不宣称跨服务 exactly-once；用稳定运行 ID 和幂等落库保证结果一致。

控制面与 Agent 服务之间的暂时断连采用有上限的退避与总等待期限，保留输入快照和交接状态。确认失败、永久错误或期限耗尽时由控制面记录 `FAILED` 及原因，并使旧 Run 失效；不能因单次网络超时立即判定分析失败，也不能重新采集后盲目新建 Session。审批与执行继续由工单控制面调度，不要求 Agent Session 常驻运行。

## 6. Command Plan、校验与执行

独立 Agent 服务可生成 Shell/kubectl 风格的展示命令及候选结构化参数，但返回结果仍是待审查草案。工单控制面的策略模块必须独立校验并生成规范化 `CommandSpec`，实际执行只接受规范化参数数组。Agent 服务不能凭 Session 消息、Run 成功状态或自报的校验结论触发写操作。

```text
LLM 命令文本
→ Shell AST / kubectl 解析
→ 白名单与语义规则
→ CommandSpec
→ 沙箱与 dry-run
→ 审批
→ 远程执行
```

示例：

```text
展示命令：kubectl -n payments scale deployment/checkout-api --replicas=6

CommandSpec：
tool=kubectl
subcommand=scale
namespace=payments
resource.kind=deployment
resource.name=checkout-api
arguments.replicas=6
```

执行必须使用等价的 `argv` 且 `shell=False`，不得使用 `bash -c`。首期禁止 Shell 控制操作符、管道、重定向、变量展开、命令替换、`exec`、`apply`、`create` 和 `delete`。

### 6.1 首期命令白名单

```text
kubectl get
kubectl describe
kubectl logs
kubectl top
kubectl rollout status
kubectl rollout restart deployment
kubectl scale deployment
```

### 6.2 验证层次

| 层次 | 位置 | 目的 |
| --- | --- | --- |
| 静态验证 | 本地 | 解析语法、工具/参数/资源白名单、风险、回滚完整性 |
| 本地沙箱 | 本地 | 验证 AST、超时、命令版本、模拟输入输出；无生产凭据 |
| server-side dry-run | 目标集群 | 验证 RBAC、准入、配额、真实对象和字段合法性 |
| 执行前重检 | 本地调用远端 | 校验 UID、resourceVersion、前置条件未变化 |

审批应发生在 dry-run 成功之后。审批记录必须绑定计划哈希、目标 UID、规范命令、回滚方案与有效期；任一项变化都会使审批失效。

### 6.3 执行目标路由

| 目标 | 适用场景 | 调用者 |
| --- | --- | --- |
| `MCP_READ` | K8s 资源、事件、日志等读取 | 上下文/诊断模块 |
| `MCP_EXECUTE` | 被远程 MCP 明确支持的受限集群写操作 | 审批后的执行路由器 |
| `HOST_EXECUTOR` | MCP 不支持的 kubectl dry-run、特殊集群命令、服务器本地命令 | 审批后的执行路由器 |

LLM 无权决定路由；`execution_router` 依据 `CommandSpec` 和能力注册表选择目标。

## 7. 效果验证与回滚

每份 Command Plan 必须在审批前包含：

- 执行前快照和显式前置条件。
- 预期资源差异。
- 可验证的回滚方案。
- 验证时间窗口、成功条件和中止条件。

示例：

```text
验证窗口：10 分钟
成功：错误率 < 2%，P95 < 500ms，目标副本均 Ready，原告警恢复
中止：错误率相较基线增加 20%，可用副本下降，出现 CrashLoopBackOff
```

首期回滚支持范围：

| 操作 | 回滚策略 |
| --- | --- |
| Deployment 扩容 | 恢复执行前副本数；存在 HPA 时默认拒绝自动扩容 |
| Deployment 滚动重启 | 停止后续滚动，必要时回退到已知 Revision；需提示并非严格状态回滚 |
| requests/limits 变更 | 后续阶段通过执行前快照生成反向 Patch |
| 镜像回退 | 后续阶段仅允许回退到已验证 Revision，强制审批 |
| 删除资源 | 首期禁止自动执行 |

## 8. Kubernetes/服务器侧预先准备

以下事项需要在集群或受管服务器准备；工单、审批、数据库和 Agent 不部署于集群。

### 8.1 命名空间与接入标记

创建：

```text
kubernetes-mcp-read
kubernetes-mcp-execute
ops-agent-sandbox          # 仅需远程沙箱时
```

为每个被接管的业务命名空间添加：

```yaml
metadata:
  labels:
    ops-agent.io/enrolled: "true"
    ops-agent.io/environment: "production"
    ops-agent.io/automation-mode: "approval_required"
```

### 8.2 ServiceAccount 与 RBAC

创建四类身份：

| ServiceAccount | 位置 | 职责 |
| --- | --- | --- |
| `ops-agent-mcp-observer` | `kubernetes-mcp-read` | 只读 Kubernetes MCP |
| `ops-agent-mcp-executor` | `kubernetes-mcp-execute` | 受限写入 Kubernetes MCP |
| `ops-agent-validator` | `kubernetes-mcp-execute` 或独立命名空间 | server-side dry-run |
| `ops-agent-sandbox` | `ops-agent-sandbox` | 可选远程沙箱，不挂载生产凭据 |

只读身份在已接入业务命名空间中允许：

```text
get/list/watch:
pods, events, deployments, statefulsets, daemonsets, replicasets,
services, endpointslices, horizontalpodautoscalers, poddisruptionbudgets,
resourcequotas, limitranges

get:
pods/log
```

写入身份首期仅允许：

```text
get/patch:
deployments
deployments/scale
```

通过每个业务命名空间的 `RoleBinding` 授权，不使用宽泛的全局 `ClusterRoleBinding`。

严禁授予：

```text
cluster-admin、通配符 *、Secret get/list/watch、pods/exec、nodes/proxy、
Role/RoleBinding、ServiceAccount、Namespace、CRD、Webhook、PersistentVolume
```

### 8.3 远程 Kubernetes MCP Server

- 使用固定版本/digest 的镜像，禁止 `latest`。
- 部署两个独立实例：`k8s-mcp-read` 与 `k8s-mcp-execute`。
- Helm Chart 使用自建 ServiceAccount 和自管 RBAC；禁用宽泛的默认 RBAC。
- `k8s-mcp-read` 对外提供本地 Agent 所需的只读 Toolset。
- `k8s-mcp-execute` 不向诊断 Agent 暴露，仅允许本地执行路由器访问。
- 远程访问使用 HTTPS；跨网络场景增加 mTLS 或 OIDC。
- 先枚举实际 MCP 工具能力；未支持的 dry-run 或命令不得假定可用，应走 Host Executor。

参考：Kubernetes MCP Server 提供 Helm、ServiceAccount、Ingress/Gateway API、TLS 和可配置 RBAC。[项目主页](https://github.com/containers/kubernetes-mcp-server) [Chart 文档](https://github.com/containers/kubernetes-mcp-server/blob/main/charts/kubernetes-mcp-server/README.md)

### 8.4 server-side dry-run 适配

- 校验 MCP 是否有等价 dry-run 工具；没有时，由 Host Executor 执行受控 `kubectl --dry-run=server`。
- `ops-agent-validator` 必须拥有与目标操作一致的 RBAC，否则 dry-run 无法验证真实权限。
- 检查现有 Admission Webhook 是否声明支持 dry-run；不支持会导致 API Server 拒绝 dry-run 请求。
- 返回并保存 Admission 响应、资源差异、Quota/HPA/PDB 风险与 API 错误。

### 8.5 准入、网络与审计

- 用 `ValidatingAdmissionPolicy`、Kyverno 或 OPA Gatekeeper 限制执行身份。
- 仅允许修改带 `plan-id`、`approval-id`、`audit-id` 注解的已接入资源。
- 首期只允许变更 `spec.replicas` 或滚动重启注解；拒绝 image、env、volume、securityContext、serviceAccountName 变更。
- 远程沙箱不得访问生产 API Server、数据库或生产工作负载。
- MCP 执行端点仅允许本地 Agent 固定网络身份访问。
- 为 validator/executor 身份开启 Kubernetes API Audit Log。

Kubernetes 权限遵循最小权限、命名空间边界和无通配符原则；Secret 读取与工作负载创建会显著扩大权限边界。[Kubernetes RBAC 最佳实践](https://kubernetes.io/docs/concepts/security/rbac-good-practices/)

## 9. 数据模型（首期）

```text
RootCauseEvent n ── 1    WorkOrder
WorkOrder      1 ── n    FaultContext
WorkOrder      1 ── 0..1 AgentSession（类型为 work_order，跨服务关联）
WorkOrder      1 ── n    AgentAnalysisRequest（控制面 Outbox/结果导入状态）
AgentSession   1 ── n    AgentMessage
AgentSession   1 ── n    AnalysisRun（绑定某个上下文版本及处理轮次）
WorkOrder      1 ── n    RemediationPlan
RemediationPlan 1 ── n   ApprovalRecord
RemediationPlan 1 ── n   ExecutionRun
WorkOrder      1 ── n    AuditEvent
```

首期每个新事件创建一张工单；同一 `(source, external_event_id)` 的重复投递只返回既有记录。后续版本可将带有相同显式 `correlation_key` 的多个 `RootCauseEvent` 关联到同一 `WorkOrder`，但不得以模型推断自动合并。

`AgentAnalysisRequest` 由控制面持有，保存稳定 Run ID、输入绑定、提交/查询/取消调度状态和结果导入幂等标识；Agent 服务持有 `AgentSession`、`AgentMessage`、`AnalysisRun`、不可变输出与 Checkpoint。Session 关联使用服务标识，不依赖跨服务外键或共享数据库事务。当前实现的 Session 在首次分析接收时建立；PR6A 目标改为采集完成后通过独立幂等请求建立会话入口，分析 Run 的启动仍受阶段门控，详见第 5.2.1 节。以上模型在 PR4/PR5 增量落地，不能视为 PR1 已实现。

`RemediationPlan` 至少包括：

```text
plan_hash
risk_level
display_command
command_spec
execution_target
preconditions
expected_change
rollback_plan
verification_conditions
evidence_refs
```

审计中记录原始模型输出和命令结果时，必须脱敏 API Key、Token、Secret 内容和高敏日志字段。

## 10. 分阶段实施计划

### Phase 0：工程基线与设计固化

- 新增本设计文档、依赖清单和环境变量模板。
- 增加 `app/` 工单控制面包，保留现有 Chat 服务；独立 Agent 服务的整理与迁移安排在 PR5。
- 选择 PostgreSQL，接入 SQLAlchemy Async、Alembic 和持久化配置。
- 明确工单状态与聊天记忆分离；`MemorySaver` 到持久化 Session/Checkpoint 的迁移属于 PR5，不作为 PR1 已交付能力。

验收：现有聊天 API 保持可用，数据库迁移可重复执行。

### Phase 1：工单队列与人工工作台

- 实现 `root_cause_events`、`work_orders`、`audit_events`。
- 实现 DAGGER 回调 API、幂等去重和 PostgreSQL Worker 租约。
- Worker 处理器限定为上下文准备与持久交接接口，不内嵌诊断/规划 Agent；固化未来 Agent 服务的异步协议与 Session 绑定。
- 前端新增工单列表、详情、人工触发、取消和重试；取消在执行开始后使用 `CANCEL_REQUESTED` 语义。
- 仅实现 `manual_only` 与 `auto_triage`。

验收：同一 DAGGER 事件不会重复创建工单；服务重启后待处理工单可继续处理。

### Phase 2：远程只读观测与上下文

- 将当前 stdio Kubernetes MCP 客户端替换为远程 HTTPS MCP 适配器。
- 集成 Prometheus HTTP 查询、MCP 资源快照与现有 RAG。
- 定义并落库 `FaultContext` 与证据引用。
- Worker 完成采集后保存上下文、工单状态与 Outbox 并释放租约，准备交给独立 Agent 服务；未接入服务时提交意图可持久等待。
- Agent 服务内 ReAct 诊断与只读工具接入在 PR5 实现。

验收：一张工单可展示根因、目标资源快照、关键指标、日志摘要和证据来源。

### Phase 3：结构化计划与本地策略控制

- 形成独立 Agent 服务的 Chat/工单双入口、Session/Run 持久化、后台分析与 HTTP 交接闭环；工单业务编排不进入 Agent 进程。
- 定义 `CommandPlan`、`CommandSpec`、风险级别与回滚模型。
- 实现规划 Agent 的结构化输出和 Prompt 版本记录。
- 实现 Shell AST/kubectl 参数白名单、目标资源校验和执行目标路由。
- 初期仅支持查询、Deployment 滚动重启和受限扩容。

验收：不符合白名单、资源不存在、参数越界或缺少回滚方案的计划被本地拒绝。

Phase 2/3 的 PR5 首先验收“独立服务 + Session 诊断/命令草案”，PR6 再验收可执行结构与策略；服务可独立重启，Chat 和工单 Session 不串上下文，重复交接不会产生重复有效 Run 或业务结果。

### Phase 4：沙箱、dry-run 与审批

- 实现本地无凭据沙箱。
- 实现 `cluster_validator`，支持 MCP 或 Host Executor 的 server-side dry-run。
- 实现审批 API、审批过期、审批绑定计划哈希与 Vue 审批页。
- 加入 `auto_validate` 与 `approval_required`。

验收：未审批、审批过期或目标对象变更的计划均不可执行。

### Phase 5：受控执行、验证与回滚

- 接入 `k8s-mcp-execute` 和/或 Host Executor。
- 对接集群 RBAC、准入策略和 API Audit Log。
- 执行前二次状态检查；执行后验证 SLO、告警、Pod Ready 和错误率。
- 对支持的扩容操作实现快照回滚；失败时升级人工。

验收：从批准到执行、验证和回滚可完整审计；执行身份无越权能力。

### Phase 6：灰度与扩展动作

- 为多副本工作负载引入受 PDB/HPA 约束的灰度策略。
- 增加资源 requests/limits 建议及受控变更。
- 增加已验证 Revision 的版本回退，默认强制人工审批。
- 根据实际吞吐量决定是否由 RabbitMQ 辅助通知 Worker。

验收：所有新增写操作均具有明确影响范围、回滚策略和验证规则。

## 11. 首个实现切片

第一个可交付切片应只实现：

```text
DAGGER 事件接收
→ PostgreSQL 工单
→ 人工/自动触发
→ 上下文 Worker 通过远程只读 MCP 预填充 FaultContext
→ 上下文与交接意图持久化，释放采集租约
→ HTTP 提交给独立 KubernetesAgent 服务
→ 工单独立 Session 后台诊断/命令草案
→ 控制面对账导入结果
→ 原 Chat UI 中的工单工作台与关联 Session 展示
```

普通 Chat 同时由独立 Agent 服务提供，不以工单 Worker 存活或页面在线作为分析前提。此切片不具备集群写入能力，不需要先创建执行 RBAC，能先验证 DAGGER 事件格式、工单体验、MCP 连通性、上下文质量与跨服务 Session 恢复。其稳定后再进入命令校验、dry-run、审批和执行阶段。

## 12. PR 1：工单基础与安全事件入口

PR 1 的目标是将项目从聊天原型推进为可持久化的本地控制面基础，但不连接任何集群写入端点，也不启动诊断 Agent。范围如下：

```text
工程包结构与配置
→ PostgreSQL / Alembic 基线
→ RootCauseEvent 幂等接收
→ WorkOrder 状态机与追加式审计
→ 人工触发、取消、重试 API
→ 单元与 API 集成测试
```

### 12.1 交付内容

- 新增 `app/` 控制面包；现有 `k8sAgent.py` 聊天原型在本 PR 保持不变，迁移到统一 API 是后续兼容性工作。
- 增加 `work_orders`、`root_cause_events`、`audit_events` 表及可重复执行的 Alembic 初始迁移。
- 定义版本化 `POST /api/v1/root-cause-events` 契约；生产环境要求 `X-Dagger-Signature: sha256=<hex>` HMAC-SHA256 验签。
- 使用数据库唯一约束保证 `(source, external_event_id)` 幂等；首次投递返回 `201`，重复投递返回既有工单并返回 `200`。
- 增加工单查询、人工触发、取消、重试 API。Worker 领取和租约恢复在下一 PR 实现；本 PR 先持久化 `next_run_at` 与租约字段。
- 输入和审计持久化前对常见 `token`、`secret`、`password`、`authorization`、`api_key` 字段脱敏。
- 不提供 MCP 执行配置、命令执行器、Kubernetes 写 RBAC 或执行 API。

### 12.2 验收

- 重复提交同一 DAGGER 事件只得到一个事件和一张工单。
- 创建事件、创建工单、初始状态迁移和审计事件在同一事务中提交。
- `manual_only` 事件进入 `WAITING_MANUAL`，人工触发后才进入 `QUEUED`；`auto_triage` 事件直接进入 `QUEUED`。
- 非执行中工单取消后进入 `CANCELED`；执行中或验证中的工单只能进入 `CANCEL_REQUESTED`。
- `FAILED` 和 `ESCALATED` 工单允许人工重试；其他状态重试返回冲突。
- 生产环境缺少签名密钥或签名无效时拒绝 DAGGER 事件。

### 12.3 本地联调记录（2026-10-19）

- FastAPI 与 Alembic 统一读取项目根目录 `.env`，进程环境变量优先。ORM 枚举按 `.value` 持久化，与迁移中的检查约束一致。
- PostgreSQL 位于 WSL Docker，Windows 后端通过 `127.0.0.1:5432` 连接；开发数据库已执行 `20261019_0001` 迁移。
- PostgreSQL 集成测试通过 Alembic 在独立随机 schema 中建表，并检查 ORM/迁移一致性；覆盖并发重复投递、人工操作、脱敏与新应用实例读取。测试结束后清理独立 schema。
- 本地 HTTP 服务使用 `127.0.0.1:38889`，已验证首次提交 `201`、重复提交 `200`、人工触发进入 `QUEUED`、取消进入 `CANCELED`。可用 `examples/root-cause-event.json` 进行手工测试。
- PR1 仅接受 `manual_only` 和 `auto_triage`，其他自动化模式拒绝入库。人工操作 API 当前为开发接口，操作者请求头只用于审计；正式部署前还需补齐认证授权。

## 13. PR2：上下文 Worker 交付与验证（2026-10-20）

PR2 已提供独立 Worker 生命周期、PostgreSQL 短事务领取、续租、代次防护、固定处理截止时间、有限退避重试、取消失效与租约回收，以及独立 Agent 服务的交接契约。`PROCESSING → QUEUED` 仅经显式采集恢复入口开放，人工操作不能借此跳过状态约束；`DIAGNOSING` 和真实分析交接仍在 PR5。

- Alembic 新增 `20261020_0002`，空库与已有 PR1 数据均可升级；本地开发库已升级，升级前后的原工单、事件、审计内容摘要一致，ORM/迁移检查通过。
- 真实 PostgreSQL 验证行锁竞争、SKIP LOCKED、同一 owner 的新旧代次、租约在等待锁/结果持久化期间过期、续租不突破处理截止时间、取消与结果竞争、自动预算耗尽、人工重试，以及真实 Worker 子进程强杀后的接管。
- 开发处理器不调用 LLM/MCP；演示工单保留独立来源与队列，可通过原工单详情接口查看框架审计，不表示真实诊断或修复完成。
- 降级会移除新增的调度元数据；已有 Worker 审计时拒绝降级，不自动删除或重写不可变审计。测试只清理各自独立 schema，不对开发工单执行破坏性回退。

测试数量与启动演示结果见 PR 实现计划的 PR2 验证记录；真实上下文、Outbox、Session 与 HTTP 分析服务仍属于后续交付。

## 14. PR3：Chat UI 内的工单工作台（2026-10-20）

现有 Vue Chat UI 已扩展为双入口工作台：保留普通聊天，新增工单分页筛选、详情、脱敏事件、审计时间线、人工触发/取消/重试和操作原因。详情通过地址关联工单，刷新后读取数据库；工作台轮询获取控制面的状态，不在浏览器启动后台处理。

分页 API 增量提供事件摘要、目标范围、可用操作及演示标识；原列表与操作路径保持兼容。服务端仍按原状态约束校验操作，原因与状态迁移同事务写审计。Chat Markdown 净化后展示，工单事件与审计采用文本插值；本地开发代理分别连接 Chat 和工单 API，正式身份认证留在 PR7。

页面明确显示未创建的工单分析 Session、未接入的真实上下文采集和独立诊断能力；PR2 演示结果有独立标识，不表示真实业务成功。没有新增数据库字段或迁移，没有扩展 Worker 或 Agent 服务职责。

全量 PostgreSQL 测试 57 passed，前端构建、核心操作和窄屏浏览器验收通过；Chat 只验证 HTTP 测试替身及展示兼容，未运行真实 LLM/MCP。详细证据见实现计划第 4.1 节和 [工作台 API 与截图](work-order-api.md)。

## 15. PR4：只读上下文预填充（2026-10-21）

上下文 Worker 现在具备真实只读处理器：按事件 `scope` 校验集群标识与 namespace 白名单，通过 MCP `resources_get`、`pods_list_in_namespace`、`events_list`、`pods_top`、`pods_log` 采集目标对象、Pod、事件与日志，通过 Prometheus 采集 Pod Ready、重启次数、内存、CPU、Deployment 副本与可用副本，并保存 1 小时内存窗口。每个采集步骤写入带 `ok / empty / error / skipped` 状态的证据项，缺失来源显式记录，不把“无数据”当作健康。

采集完成后，Worker 在同一个短事务中写入不可变 `fault_contexts` 版本、`CONTEXT_READY`、`context.collected` 审计和 `agent_analysis_requests`（Outbox，`PENDING`），随后释放上下文租约。重复完成、崩溃回滚、取消和人工重试都不会产生重复或过期的有效交接：取消把待投递行置为 `CANCELED`，人工重试递增 `analysis_generation` 并把旧行置为 `FAILED / superseded_by_retry`。Outbox 的 `run_id` 稳定且唯一，Dispatcher/Reconciler 与 `DIAGNOSING` 属 PR5。

限定：MCP 为明文 HTTP 且无认证，只用于开发；生产要求 HTTPS 与认证，namespace/工具白名单始终由控制面强制。Prometheus 保留期 1 天，指标窗口默认 1 小时；集中日志与 Trace 未接入，上下文以 `missing` 标注。真实联调证据见实现计划第 5.1 节。
