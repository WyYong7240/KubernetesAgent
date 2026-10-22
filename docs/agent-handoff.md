# KubernetesAgent 开发交接说明

同步日期：2026-10-21。适用于接手当前项目的开发者或 Agent。本文件记录当前事实、已确认的架构与后续交付边界，不代表启动后续 PR 的授权。

## 1. 先读哪些文件

| 文件 | 用途 |
| --- | --- |
| [总体设计](self-healing-agent-design.md) | 架构、服务边界、Session/Run 协议、完整自愈阶段与集群约束 |
| [实现计划](self-healing-agent-implementation-plan.md) | PR1–PR12 的范围、依赖、验收标准及已完成记录 |
| [工单 API 与页面](work-order-api.md) | 已实现接口、分页与人工操作兼容约定、工作台截图 |
| [Chat 页面设计](chat-ui.md) | 最新 Chat 界面、旧数据兼容、浏览器验收与截图 |
| [README](../README.md) | 安装、启动、环境变量、测试与 Worker 演示命令 |

总体设计描述目标系统；实际完成程度以实现计划的验收记录、当前代码和测试为准。枚举中存在某个状态，不代表对应业务流程已实现。

## 2. 已确认的架构

用户明确要求保留独立部署、随时可 Chat 的 KubernetesAgent 服务，后台工单是其新增入口。上下文 Worker 不承载诊断或规划 Agent。

目标链路：

```text
DAGGER 根因事件 → 工单 API / PostgreSQL
                       ↓
                 上下文 Worker
                 只读采集、预填充
                       ↓
          FaultContext + CONTEXT_READY + 审计 + Outbox
                 同事务持久化并释放租约
                       ↓
              Dispatcher → HTTP → 独立 KubernetesAgent 服务
                                      ├─ 普通 Chat Session
                                      └─ 每张工单独立 Session / 分析 Run
                       ↑                         ↓
                Reconciler ← 查询诊断与命令草案
                       ↓
              控制面导入结果与 UI 展示
                       ↓
            后续 PR 的策略、验证、审批、执行与效果确认
```

- 初期一个上下文 Worker 即可；双 Worker 用于并发和接管验收。独立 Agent 服务也不意味着每张工单独立部署一个服务。
- 每张工单稳定关联一个 Session；重新分析产生新 Run，传输重试复用原 Run。取消、重试及迟到结果必须检查有效处理轮次与绑定。
- 控制面持有工单、上下文、Outbox、计划、审批、执行与审计；Agent 服务持有 Session、消息、AnalysisRun、结果及 Checkpoint。允许共用 PostgreSQL 实例，仍通过 HTTP 交接，不依赖跨服务写表或跨服务事务。
- 模型推理和等待审批不占用上下文 Worker 租约。诊断 Agent 使用准入的只读工具，命令草案本身不授权集群写入。
- 当前部署设计把控制面、数据库和 Agent 放在集群外的本地或可信服务器；集群提供 MCP、观测服务及受控权限。

## 3. 当前实现到哪里

| 交付 | 状态 | 当前实际能力 |
| --- | --- | --- |
| PR1 | 已完成 | DAGGER 事件入库、幂等/关联、工单查询、触发/取消/重试、状态与审计 |
| PR2 | 已完成 | PostgreSQL 竞争领取、租约/续期/回收、过期结果拒绝、重试/取消、独立 Worker 框架与 Agent 网关契约 |
| PR3 | 已完成 | Chat/工单导航、分页筛选、详情/事件/审计、带原因的人工操作、轮询及异常/窄屏交互 |
| Chat 改版 | 已完成 | 统一视觉、会话列表/设置、提问卡片、复制/导出、代码高亮、输入交互和旧存储兼容 |
| PR4 | 已完成 | 真实只读 MCP/Prometheus 采集、namespace/工具准入、FaultContext 与证据、原子提交 Outbox、Worker 真实处理器、详情展示 |
| PR5 | 待实施 | 独立服务的工单 Session/Run、持久化 Checkpoint、后台分析、Dispatcher/Reconciler、诊断与草案展示 |
| PR6–PR12 | 待实施 | 命令策略、认证、沙箱/dry-run、审批、受控执行、效果验证/补偿和灰度 |

当前真实工单的可演示路径：

```text
manual_only：事件 → WAITING_MANUAL → 人工触发 → QUEUED → Worker 只读采集 → CONTEXT_READY
auto_triage：事件 → QUEUED → Worker 只读采集 → CONTEXT_READY
```

配置 `CONTEXT_MCP_URL`、`CONTEXT_CLUSTER_ID`、`CONTEXT_ALLOWED_NAMESPACES` 后，`python -m app.worker` 消费真实工单；未配置时仍报告未配置并退出。`python -m app.worker --once` 处理完当前到期工单后退出，`python -m app.context.smoke` 可单独跑一次真实采集而不写数据库。PR2 的 DemoHandler 仍只在新 `demo:*` 队列验证领取框架，结果 `ESCALATED` 表示需要人工处理，不是故障已修复。

当前数据库业务表为 `work_orders`、`root_cause_events`、`audit_events`、`fault_contexts`、`agent_analysis_requests`，仓库迁移 head 为 `20261021_0003`。PR4 的 Outbox 只落 `PENDING`，没有 Dispatcher/Reconciler、没有 Agent Session 或 AnalysisRun 表；`DIAGNOSING` 留待 PR5 新增。Agent 网关路径常量存在，但尚未注册真实内部 HTTP 路由。

目前事件入口仅接受 `manual_only` 与 `auto_triage`，其他自动化模式返回 422。设计中的更高自动化等级仍属后续阶段。人工 API 的 `X-Actor-Id` 是开发用声明标记，正式用户/服务身份与权限在 PR7 接入；PR7 完成前不把这些入口作为共享环境正式服务发布。

## 4. 代码基线与入口

本次同步前分支为本地 `dev`，PR4 代码提交止于 `50c5928`，其上是本次文档提交；相对本地保存的 `origin/dev` 引用领先多个提交，未执行远端推送。其他 Agent 接手时须重新查看 `git log`/`git status`，不假定这份快照一直不变。

| 提交 | 内容 |
| --- | --- |
| `bba5ab3` | PR1 工单控制面与事件接收；已进入现有历史 |
| `0ce124e` | PR2 Worker 队列、租约与 Agent 网关契约 |
| `f5b1328` | PR3 工单工作台 |
| `0266fce` | Chat 页面视觉与交互优化 |
| `3b6e683` | PR4 FaultContext/Outbox 迁移、只读采集器与 Worker 真实模式 |
| `a01aeb4` | PR4 准入、适配器、原子交接与 API 测试 |
| `50c5928` | PR4 工作台“故障上下文”页签 |

| 路径 | 接手时关注点 |
| --- | --- |
| [app/main.py](../app/main.py)、[app/api/work_orders.py](../app/api/work_orders.py) | 控制面入口、事件/查询/人工操作、CORS 与详情上下文投影 |
| [app/work_orders/service.py](../app/work_orders/service.py)、[transitions.py](../app/work_orders/transitions.py) | 业务事务、脱敏、分页、状态校验、审计与 Outbox 失效 |
| [app/worker.py](../app/worker.py) | 真实上下文 Worker（`--context`/默认启用、`--once`）与隔离 Demo CLI |
| [app/context](../app/context) | 配置、范围准入、MCP/Prometheus 客户端、采集器、Outbox 持久化、采集 smoke |
| [queue.py](../app/work_orders/queue.py)、[worker.py](../app/work_orders/worker.py) | 行锁领取、数据库时间、租约令牌、取消与接管 |
| [handlers.py](../app/work_orders/handlers.py) | `ContextHandler.prepare()` 与 `PreparedContext.persist()` 扩展点；后者只在短事务持久化 |
| [contracts.py](../app/agent_gateway/contracts.py) | 输入哈希、RunBinding、提交/查询/取消协议；PR5 真实 HTTP 实现需复用 |
| [app/db/models.py](../app/db/models.py)、[alembic/versions](../alembic/versions) | 现有表与迁移；新增功能需增量迁移，保留旧数据 |
| [k8sAgentUI/src](../k8sAgentUI/src) | `App.vue` 保持 Chat/工单组件挂载；`WorkOrders.vue` 增加上下文页签与交接状态 |
| [tests](../tests) | API、真实 PostgreSQL 队列竞争/恢复、迁移、网关契约与 PR4 采集测试 |
| [k8sAgent.py](../k8sAgent.py)、[local_mcp_server.py](../local_mcp_server.py) | 旧 Chat Demo；PR5 需拆分复用其中的 RAG 与 MCP 能力 |

旧 Chat 当前使用 `MemorySaver` 和本地 stdio MCP；启动代码仍会用 `npx ...@latest` 拉起 Kubernetes MCP。本地 MCP 把 Kubernetes 客户端初始化与 Chroma/RAG 放在同一进程，知识检索会受 kubeconfig 初始化影响。它们不是新架构已经完成的只读远程适配层，不能原样导入 Worker。Chat 服务的内存上下文和 UI 的 localStorage 历史都不等于 PR5 的数据库 Session/Checkpoint。

## 5. 启动、配置和验证

运行入口相互独立：

```powershell
# 仓库根目录；先按 README 安装依赖、准备 PostgreSQL 与 .env
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 38889

# 另一个终端；旧 Chat 需要已有模型/MCP 依赖与配置，启动会初始化外部能力
python k8sAgent.py

# 第三个终端
cd k8sAgentUI
npm ci
npm run dev
```

- UI 默认 `5173`，工单 API `38889`，旧 Chat `38888`。端口不是常驻服务保证，先检查是否已有进程；需要时按 README 启动，不依赖上一位 Agent 留下的后台进程。
- FastAPI/Alembic 读取根目录 `.env`，进程环境变量优先；不要用模板覆盖已有 `.env`，不要把凭据写入交接文档或提交。
- [根配置模板](../.env.example) 提供 `DATABASE_URL`、`APP_ENV`、`DAGGER_WEBHOOK_SECRET`、`CORS_ORIGINS`、`WORKER_*` 和 PR4 的 `CONTEXT_*`。
- [前端模板](../k8sAgentUI/.env.example) 提供 `CONTROL_API_TARGET`、`CHAT_API_TARGET`、`VITE_CONTROL_API_BASE`、`VITE_CHAT_API_BASE`；通常通过开发代理或部署反向代理访问服务。
- PR4 采集只依赖 `CONTEXT_MCP_URL`、`CONTEXT_PROMETHEUS_URL`、`CONTEXT_CLUSTER_ID`、`CONTEXT_ALLOWED_NAMESPACES`；其余为超时与输出上限，均有默认值。

最近已完成的验证：

| 日期/阶段 | 结果与范围 |
| --- | --- |
| 2026-10-20 PR3 | 真实 PostgreSQL 全量 57 passed；未提供测试连接时 28 passed / 29 skipped；既有 Starlette/httpx 弃用提示不影响断言 |
| 2026-10-20 PR3 | 工作台操作、分页、409/404/断网、恢复与 390×844 布局；Chat 使用 HTTP 测试替身，未调用真实模型/MCP |
| 2026-10-21 Chat 改版 | 前端构建、桌面/手机/默认窗口、消息/配置/草稿/导出、HTML 净化及 Enter/IME 检查通过；同样未调用真实模型/MCP，未实际保存 PDF |
| 2026-10-21 文档同步 | 核对代码入口、Git 基线、迁移文件与文档链接；未重新执行上述代码验收 |
| 2026-10-21 PR4 | 真实 MCP/Prometheus 只读联调通过；事件→`CONTEXT_READY` 端到端成功（context v1 complete、41 Pod、6 组指标、121 点）；真实 PostgreSQL 9 项 PR4 测试通过；全量 89 passed；前端构建通过（JS 340.61 kB） |

常用复验命令：

```powershell
python -m pytest -q
# 需要验证 PostgreSQL 并发/迁移时，在环境中设置 TEST_DATABASE_URL 后再执行；
# 使用 postgresql+asyncpg 连接，账号需能创建/删除测试专用 schema。
python -m app.context.smoke --namespace social-network --kind Deployment --name compose-post-service
python -m app.worker --once
cd k8sAgentUI
npm run build
```

PostgreSQL 测试使用随机 `pr1_test_*` / `pr2_test_*` / `pr4_test_*` schema，不以 SQLite 替代行锁/并发验收。`tests/workbench_server.py` 是可选浏览器验收服务，在 `38890` 创建隔离 `pr3_ui_*` schema 和合成工单，Chat 是明确标识的 HTTP 测试替身；正常退出清理 schema。它不能代替真实 Agent/集群端到端验收。

## 6. 下一步：PR5

PR4 已完成只读采集与交接意图落库：`CONTEXT_READY` 可达，Outbox 为 `PENDING`，但没有 Dispatcher/Reconciler、没有 Agent Session 或 `DIAGNOSING`。PR4 没有调用任何 Agent 服务，也没有执行集群写操作。

PR5 实现独立服务与 Chat 兼容、每工单 Session/每分析 Run、持久化运行队列和 Checkpointer、只读诊断与命令草案、Dispatcher/Reconciler 和迟到结果隔离，并在 UI 展示 Session/进度/证据/草案。必须实际分进程通过 HTTP 联调；浏览器关闭后分析仍继续。Agent Run 成功不是集群已修复，也不代表草案通过执行策略。

外部依赖交接清单：

| 项目 | 现状 | 阶段 |
| --- | --- | --- |
| 只读 Kubernetes MCP | 已接入并验证：`http://192.168.3.221:32337/mcp`，Streamable HTTP，13 个只读工具，7 个准入，无认证/TLS | PR4 完成，PR5 复用 |
| 测试范围与 RBAC | 已确认 `social-network` 白名单；MCP 身份为 `kubernetes-mcp-server`，Secret 被拒绝，但可读 `kube-system`，准入由控制面强制 | PR4 完成 |
| Prometheus | 已接入并验证：`http://192.168.3.221:30090`，2.54.1，30s 采集，1 天保留 | PR4 完成 |
| 日志/Trace | Pod 日志经 MCP 可用；集中日志与 Trace 未接入，上下文以 `missing` 标注 | PR5 按来源接入 |
| DAGGER | 事件入口复用 PR1；真实 DAGGER 投递与验签尚未联调 | PR4 剩余联调项 |
| 模型与知识库 | 仍缺：模型服务地址/模型名/凭据、现有 Chroma/RAG 数据来源 | PR5 前置 |
| Agent 服务 | 仍缺：运行位置、内部 HTTP 地址、控制面到服务的连通性 | PR5 前置 |

PR5 前置条件：模型访问凭据（`.env` 未配置任何模型 key）与 Agent 服务运行位置。PR5 停在只读分析与命令草案，无需提前部署执行 MCP、validator、沙箱或修复写权限。

## 7. 可以直接转交的上下文

> 请先阅读 `docs/agent-handoff.md`、总体设计和实现计划，再根据我的新请求继续。当前本地 `dev` 已包含 PR1–PR4（以 `git log` 最新提交为准）；请重新检查 Git 状态。上下文 Worker 只做只读预填充，诊断为独立 KubernetesAgent 服务、每工单一个 Session；PR4 的 Outbox 仍为 `PENDING`，Session/Run/HTTP 交接与诊断草案在 PR5。不要把 Demo 或旧 Chat 的内存状态当作已完成的自愈链路。
