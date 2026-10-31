# Kubernetes 运维智能体 (K8s-Ops-Agent)

PR7 已实现本地单账号登录、角色和范围授权、DAGGER 签名接入及审计保护。首次切换请按 [PR7 部署与验收](docs/pr7-acceptance.md) 迁移数据库、分离运行账号并初始化密码，再重启服务。PR6A 工单交互见 [交付说明](docs/pr6a-acceptance.md)。

这是一个基于 **LangGraph** 和 **MCP (Model Context Protocol)** 构建的高级 Kubernetes 运维智能体。它能够通过自然语言与用户交互，自动执行集群诊断、日志查询、资源管理等任务，并结合 RAG 知识库提供专业的排错建议。

## 项目状态与交接入口

2026-10-31 PR10 受控执行实现及隔离集群验收完成：真实扩容/重启、取消前后及响应丢失恢复通过，执行账本/API/UI/独立 mTLS executor 已落地；见 [PR10 实现与启用](docs/pr10-execution.md)。验收后恢复写入锁、executor 缩为 0；业务写入保持关闭。PR10 已本地提交，PR9 基线为 `8df5805`；PR11 健康确认与补偿未实现。下文为历史记录。

2026-10-30 PR8 代码收尾：远程 mTLS adapter、Worker 配置与恢复语义已完成；扩容/重启在隔离 PostgreSQL/API 工单经真实服务达到 DRY_RUN_PASSED，目标未变。正式业务库迁移/授权、部署配置及浏览器复验待完成。见 [PR8 接入验收与启用步骤](docs/pr8-code-acceptance-20261030.md)；下文保留较早历史状态。

2026-10-28 PR8-A：已增加固定动作注册表、严格 JSON 策略、动作/策略版本绑定，以及侧栏“修复动作”的目录和管理员策略草稿校验/导出。启用方式与旧数据处理见 [PR8-A 说明](docs/pr8a-operations.md)。尚未部署，真实沙箱与集群 dry-run 待 PR8-B 接入，实际执行保持关闭。

2026-10-27 PR8 代码进展：已实现候选校验任务、版本绑定、报告、后台 Worker、阶段 API/UI 和扩容/重启 dry-run 请求构造。Linux 沙箱与 Kubernetes validator 尚待接入，默认适配器返回不可用；未部署到现有业务环境，也未开放审批或实际修复。迁移与接入说明见 [PR8 控制面实现](docs/pr8-control-plane.md)。以下段落保留本轮开发前的环境快照。

截至 2026-10-27，PR1–PR6A 已交付事件、采集、独立 Agent 分析、版本化计划及工单会话交互；PR7 增加身份与部署权限边界，并已在当前环境完成账号、业务库迁移和受限运行角色配置，真实登录、Chat 只读查询及上下文采集通过。PR8 专用测试 namespace `k8sagentsystem` 与双副本测试 Deployment 已准备，沙箱、dry-run、审批和写执行仍待 PR8–PR11 实现；新环境工单全链路尚待复验，RAG 延期。最新进度见 [PR8 实施准备](docs/pr8-implementation-plan.md) 和 [交接说明](docs/agent-handoff.md)。下文旧 Agent 功能介绍描述早期 Chat Demo，当前运行入口与认证以 [PR7 交付记录](docs/pr7-acceptance.md) 为准。

- 接手开发先读：[Agent 交接说明](docs/agent-handoff.md)，包含架构边界、代码入口、提交基线、验证记录和 PR5 前置条件。
- 总体设计：[自愈 Agent 设计](docs/self-healing-agent-design.md)。
- 逐 PR 范围与验收：[实现计划](docs/self-healing-agent-implementation-plan.md)。
- 已交付页面与接口：[工单工作台 API](docs/work-order-api.md)、[Chat 页面设计](docs/chat-ui.md)。

## 🚀 核心功能

- **多智能体协作 (Multi-Agent)**：采用“主管 (Supervisor) + 专家 (Experts)”架构。
    - **Supervisor**：负责任务分发与流程控制。
    - **OPS (运维专家)**：直接对接 K8s 集群，执行 Pod 查询、日志获取、资源描述等操作。
    - **RESEARCH (研究员)**：查阅 K8s 官方文档及内部 SOP，提供理论支持和排错指南。
    - **CHAT (接待员)**：负责日常问候与通用问答。
- **MCP 协议集成**：通过 MCP 协议连接多个工具服务器，实现大脑（LLM）与手脚（Tools）的解耦。
    - 支持本地 stdio 模式 (`local_mcp_server.py`)。
    - 当前旧 Demo 通过 stdio 启动 `kubernetes-mcp-server`；带权限范围的远程只读 MCP 接入在 PR4 实现。
- **多轮会话记忆**：旧 Demo 使用 `MemorySaver` 按 `thread_id` 保存进程内上下文，重启后不保留；数据库持久化 Session/Checkpoint 在 PR5 实现。
- **数据清洗与兼容**：针对 DeepSeek 等模型进行了 ToolMessage 的数据清洗，确保复杂工具输出的兼容性。
- **REST API 服务**：基于 FastAPI 构建，方便前端（如 Vue）集成。

## 🛠️ 技术栈

- **后端框架**：FastAPI
- **Agent 编排**：LangGraph (StateGraph)
- **大语言模型**：DeepSeek (通过 LangChain 调用)
- **通信协议**：MCP (Model Context Protocol)
- **工具链**：kubernetes-mcp-server, langchain-mcp-adapters

## 🏗️ 架构设计

智能体内部采用有向无环图 (DAG) 进行状态流转：

1. **START** -> **Supervisor** (决策下一步路由)
2. **Supervisor** -> **OPS** / **RESEARCH** / **CHAT**
3. **OPS** <-> **ops_tools** (调用 K8s MCP 工具)
4. **RESEARCH** <-> **rag_tools** (调用 RAG 文档工具)
5. 专家处理完毕后返回 **Supervisor**，决定是否 **FINISH**。

## 📦 早期 Chat Demo（历史说明）

以下 `k8sAgent.py` 是早期独立 Demo，不是当前工作台入口；仅用于本机调试，不纳入 PR7 认证服务。当前部署使用下节的独立控制面和 Agent 服务。

### 1. 环境准备

确保已安装 Python 3.10+，并安装相关依赖：

```bash
pip install fastapi uvicorn langchain-openai langgraph mcp langchain-mcp-adapters python-dotenv
```

### 2. 配置文件

```bash
# 复制模板文件并填入你的真实 API Key
cp .env.example .env
```

然后编辑 `.env`，将 `sk-xxx` 替换为你的真实 API Key。

### 3. 启动服务

```bash
python k8sAgent.py
```

服务将启动在 `http://0.0.0.0:38888`。你可以通过 POST 请求访问 `/api/chat` 接口：

```json
{
  "message": "查看 kube-system 命名空间下的 Pod 状态",
  "thread_id": "user-001"
}
```

## 📝 运维原则

1. **严谨求证**：不凭空猜测，所有结论均基于工具获取的客观数据。
2. **格式化输出**：所有集群资源数据均以整洁的 Markdown 表格呈现。
3. **安全确认**：高危操作（如删除、重启）前会明确列出影响范围并要求用户确认。

## 工单控制面（进行中）

当前控制面支持事件、上下文采集、独立 Agent 分析及 PR6 修复计划校验。控制面尚无 Kubernetes 写执行通道。旧聊天 Demo 以 `python k8sAgent.py` 启动，工作台默认使用独立 Agent 服务的新 Chat；控制面以独立 ASGI 入口运行：

```bash
# 1. 安装控制面依赖（首次）
pip install -e ".[dev]"

# 2. 启动本地 PostgreSQL（需要 Docker）
docker compose up -d postgres

# 3. 首次配置时复制模板（已有 .env 时直接编辑，不要覆盖）
cp .env.example .env
# 按 PR7 部署说明先配置 MIGRATION_DATABASE_URL，用专用迁移账号升级
python -m alembic upgrade head

# 4. 完成 PR7 Checkpoint 准备、运行账号授权、DATABASE_URL 切换和本机密码初始化后启动
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 38889
```

`POST /api/v1/root-cause-events` 接收版本化 DAGGER 事件；`manual_only` 工单先进入 `WAITING_MANUAL`，然后由已登录 operator 触发进入队列。local 模式使用 `DAGGER_SIGNING_KEYS` 与 v1 签名协议，绑定 key ID、时间戳、请求 UUID 和原始请求体，支持防重放和密钥轮换；完整协议见 [PR7 交付记录](docs/pr7-acceptance.md)。旧 `DAGGER_WEBHOOK_SECRET` 仅兼容显式 development 模式。

控制面需要 Python 3.12+。FastAPI 和 Alembic 均自动读取项目根目录的 `.env`，进程环境变量优先于文件；Windows 访问 WSL PostgreSQL 时使用 `127.0.0.1:5432`。工单测试不需要 LLM API Key。当前支持的自动化模式为 `manual_only` 和 `auto_triage`，其他模式返回 `422`。人工 API 使用登录 Cookie 与 CSRF，actor 由后端固定，不接受客户端声明身份。认证缺失配置会拒绝启动；本机测试可显式设置 `AUTH_MODE=development`，该模式仅允许回环访问。

local 模式可用测试发送器发送签名样例（正式 DAGGER 发送端尚未构建）：

```powershell
python -m app.security.send_event examples/root-cause-event.json
```

以下无签名示例只适用于显式 `AUTH_MODE=development` 的回环测试，且未配置旧 DAGGER secret；local 模式不能直接运行：

```powershell
$baseUrl = 'http://127.0.0.1:38889'
$receipt = Invoke-RestMethod -Method Post -Uri "$baseUrl/api/v1/root-cause-events" `
  -ContentType 'application/json' -InFile '.\examples\root-cause-event.json'
$receipt

# 原样再次提交应返回同一工单，deduplicated 为 true；首次 201，重复 200。
Invoke-RestMethod -Method Post -Uri "$baseUrl/api/v1/root-cause-events" `
  -ContentType 'application/json' -InFile '.\examples\root-cause-event.json'

Invoke-RestMethod -Uri "$baseUrl/api/v1/work-orders/$($receipt.work_order_id)"
```

`/healthz` 仅检查 API 进程，真实数据库连通性应通过工单查询或事件写入验证。配置 `CONTEXT_*` 后，`python -m app.worker` 会领取真实工单并执行只读采集，工单进入 `CONTEXT_READY` 并留下由 Dispatcher 提交的 Outbox 记录；未配置时仍保留在 `QUEUED` 并报告未配置。PR5 通过 HTTP 把上下文交给独立 KubernetesAgent 服务的工单 Session 分析。为了重复测试新建路径，可以修改样例中的 `external_event_id`。

运行默认测试使用 `python -m pytest -q`。真实 PostgreSQL 集成测试需要显式提供测试连接；测试会创建并清理独立的 `pr1_test_<随机ID>`、`pr2_test_<随机ID>` 或 `pr4_test_<随机ID>` schema，通过 Alembic 建表，不修改现有工单：

```powershell
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://ops_agent:ops_agent_dev@127.0.0.1:5432/kubernetes_agent'
python -m pytest -q
```

集成测试覆盖迁移重复执行、ORM/迁移一致性、事件创建与并发幂等、脱敏、人工操作及新应用实例读取已有工单。

### PR5：独立 Agent 服务（进行中）

`app/agent_service/` 是独立部署的 Agent 服务：它持有 `agent_sessions`、`agent_messages` 与 `analysis_runs`，通过 `/internal/v1/analysis-runs` 接收控制面的 `AnalysisRequest`。Run 与 Session 先持久化再返回 `202`；相同 `run_id` 与相同输入幂等返回原 Session/Run，相同 `run_id` 配不同输入返回 `409`。每张工单唯一关联一个 Session，每轮分析拥有独立 Run，同一 Session 同时只允许一个 `RUNNING`（数据库部分唯一索引），不同 Session 可并行。

```powershell
# 终端 A：内部 API，默认 127.0.0.1:38900
python -m app.agent_service

# 终端 B：后台分析 Runner，独立进程与租约
python -m app.agent_service.runner
```

诊断图与 PostgreSQL Checkpointer（需要 Python 3.12 + `langgraph` 环境；本项目开发环境为 conda `k8sAgentSystem`）：

```powershell
$env:AGENT_SERVICE_ENGINE = 'langgraph'
$env:AGENT_SERVICE_MODEL = 'recorded'   # 不调用模型；真实模型改为 openai 并配置 AGENT_MODEL_*
python -m app.agent_service.runner
```

- 图结构为 `evidence → diagnose → plan → finalize`，模型只能填写严格 schema；旧版 `drafts` 仍只接受只读语法；PR6 `candidates` 可包含受控 Deployment 扩容和滚动重启，由控制面独立校验并保存接受/拒绝记录。结构化输出失败只修复一次（`model_output_invalid`），超时记 `model_timeout`，引用不存在证据记 `invalid_evidence`；结果记录 `model` 与 `prompt_version`。
- Checkpointer 使用 `langgraph-checkpoint-postgres`（psycopg），默认由运行连接推导 DSN。local 模式须先用 `python -m app.security.prepare_checkpoints` 以迁移账号建表，再授予运行权限；运行阶段拒绝管理账号。Windows 下 Runner 自动使用 `SelectorEventLoop`。
- `POST /api/chat`（`{message, thread_id} → {reply}`）使用登录 Cookie 与 CSRF，Chat Session 按可信 owner 与 thread 联合唯一，消息持久化且历史有界；未配置模型时返回 `503`。工作台默认使用该服务（38900）。旧个人会话须明确认领，不能通过猜测 thread 读取。
- `recorded` 模型是确定性替身：结果标记 `simulated`、不产生命令草案，只能验证链路；配置 `AGENT_MODEL_NAME` / `AGENT_MODEL_BASE_URL` / `AGENT_MODEL_API_KEY`（或 `DEEPSEEK_*`）后设 `AGENT_SERVICE_MODEL=openai` 走真实模型。已用 DeepSeek `deepseek-flash` 验证：单次诊断约 11 秒、生成只读草案，工单真实端到端约 21 秒到达 `DIAGNOSED`。DeepSeek 不支持 `json_schema`，实现使用 JSON 模式并在提示词中注入 schema；模型客户端显式构造 httpx，规避本机 `NO_PROXY` 中 `[::1]` 造成的解析失败。

控制面 `python -m app.agent_gateway.dispatch` 负责两件事：按短租约领取 Outbox 并 HTTP 提交（成功则工单 `CONTEXT_READY → DIAGNOSING`），以及轮询结果、校验 `run_id/input_hash/context_hash/analysis_generation/context_version` 绑定后导入（成功则 `DIAGNOSING → DIAGNOSED`）。可重试错误按指数退避，永久错误把 Outbox 与工单同时置为失败；业务取消会把已提交的 Run 标记为取消并由 Dispatcher 补发取消请求。

工作台的“分析结果”页签可直接用 `#/orders/{id}?tab=analysis` 打开，展示诊断、证据引用与绑定 Session 的消息/Run 历史；截图见 [工单 API 与页面](docs/work-order-api.md)。`DIAGNOSED` 工单可在工作台点击“重新分析”（`POST /api/v1/work-orders/{id}/reanalyze`）：不重新采集，而是把选定的不可变上下文绑定到新的 `analysis_generation` 与新 Run，旧结果保留为历史；`analysis.reanalysis_requested` 审计记录操作原因。

服务还提供有界的 `GET /internal/v1/sessions/{id}`（消息与 Run 历史），控制面通过 `GET /api/v1/work-orders/{id}/session` 代理给工作台展示，不跨服务读表。容量上限：`AGENT_SERVICE_MAX_CONCURRENT_RUNS` 控制同时运行的 Run，`AGENT_SERVICE_MAX_QUEUED_RUNS` 超限时返回 `429`（幂等重放不受限），`AGENT_SERVICE_MAX_RUN_SECONDS` 到时会以 `run_timeout` 结束。

诊断引擎为 LangGraph 图 + PostgreSQL Checkpointer；默认使用 DeepSeek 真实模型（也可切回 `recorded` 确定性替身）。Chat 已接入远程只读 Kubernetes MCP 与 Prometheus：工具包括列出 Pod/资源、读取单个资源（Secret 被排除）、Pod 日志、事件、`top` 与固定指标查询，namespace 白名单与 PR4 一致；RAG 知识库尚未接入。旧的本地 stdio MCP Chat（`k8sAgent.py`，38888）仅保留参考，不再作为工作台预览目标。

### PR4：真实只读上下文采集

`app/context/` 提供受控只读采集：按事件 `scope` 校验集群标识与 namespace 白名单，通过 MCP 采集目标对象、Pod 列表、事件、`pods_top` 与最多两个 Pod 的日志，通过 Prometheus 采集 Pod Ready、重启、内存、CPU 与 Deployment 副本，并记录 1 小时内存窗口。每个步骤都写入带状态（`ok / empty / error / skipped`）的证据项；缺失数据不会当作健康。

采集完成后，`FaultContext` 版本、`CONTEXT_READY`、`context.collected` 审计和 `agent_analysis_requests`（Outbox）在同一事务提交，随后释放租约。Outbox 目前保持 `PENDING`，Dispatcher/Reconciler 与 `DIAGNOSING` 属 PR5；工单详情页新增“故障上下文”页签，展示证据表、目标快照、事件、日志、指标和原始 JSON。

```powershell
# 启动真实上下文 Worker；CONTEXT_* 未配置时会报告未配置并退出
python -m app.worker

# 处理完当前到期工单后退出，适合本地验收
python -m app.worker --once

# 只跑一次真实采集、不写数据库，用于检查 MCP/Prometheus 连通性
python -m app.context.smoke --namespace social-network --kind Deployment --name compose-post-service
```

配置项（完整模板见 `.env.example`）：

| 变量 | 作用 |
| --- | --- |
| `CONTEXT_MCP_URL` | 只读 Kubernetes MCP 地址（开发可用 http；生产要求 https） |
| `CONTEXT_PROMETHEUS_URL` | Prometheus HTTP API 基础地址 |
| `CONTEXT_CLUSTER_ID` | 事件 `scope.cluster` 必须匹配的集群标识 |
| `CONTEXT_ALLOWED_NAMESPACES` | 逗号分隔的 namespace 白名单，代码强制校验 |
| `CONTEXT_COLLECT_TIMEOUT_SECONDS` | 单次采集总超时，默认 25 秒 |
| `CONTEXT_MAX_EVENTS` / `CONTEXT_MAX_LOG_LINES` / `CONTEXT_MAX_PODS` | 输出上限 |
| `CONTEXT_METRIC_WINDOW_SECONDS` / `CONTEXT_METRIC_STEP_SECONDS` | 指标窗口与步长 |

MCP 的只读工具白名单固定为 `resources_get`、`resources_list`、`pods_get`、`pods_list_in_namespace`、`pods_log`、`pods_top`、`events_list`；节点日志、项目列表与任何写工具在发出请求前即被拒绝。当前开发 MCP 为明文 HTTP 且无认证，只可用于开发环境；生产需要 HTTPS 与认证，且不能依赖 MCP 服务端权限来限制范围。

### PR3：Chat 与工单工作台

在现有 Vue 页面内切换“故障工单”和“Agent 对话”。工单支持分页、状态/来源筛选、详情、脱敏事件、审计时间线、填写原因后触发/取消/重试，以及每 5 秒轮询。选中工单的地址可直接打开，刷新后重新读取数据库。演示工单和未接入的 Agent Session 有明确提示。

Chat 页面沿用工作台的配色，提供会话列表、提问引导、可编辑预设、正文复制、代码高亮及导出。窄屏可通过顶部入口打开会话与设置；Enter 发送，Shift+Enter 换行。原浏览器历史、预设和操作人配置继续使用，接口仍为 `/api/chat`。预览与验证记录见 [Chat 页面设计](docs/chat-ui.md)。

```powershell
# 终端 1：按前文准备数据库后启动真实工单 API
python -m uvicorn app.main:app --host 127.0.0.1 --port 38889

# 终端 2（可选，旧 Demo，仅参考）：旧本地 MCP Chat；工作台默认已不再使用
python k8sAgent.py

# 终端 3：启动工作台
cd k8sAgentUI
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。开发代理默认将工单请求转至 `38889`，Chat 转至 `38900`（独立 Agent 服务）；两者可独立启动，Chat 不可用不会阻止工单浏览。配置示例见 `k8sAgentUI/.env.example`，需要覆盖时新建 `.env.local`，不覆盖根目录已有 `.env`。端口冲突时以 Vite 实际输出为准。

前端构建使用 `npm run build`。产物在 `k8sAgentUI/dist`，部署时需要配置 `/api/v1`、`/api/chat` 反向代理，或使用两个 `VITE_*_API_BASE`；`vite preview` 不提供开发 API 代理。直接跨域时控制面需要明确配置 `CORS_ORIGINS`。

浏览器验收可使用独立测试服务：在仓库根目录执行 `python tests/workbench_server.py`，它通过 Alembic 建立随机 `pr3_ui_*` schema 并加入合成工单，提供明确标识的 Chat HTTP 测试替身，不调用真实模型或集群。在前端终端临时设置以下变量后运行 `npm run dev`：

```powershell
$env:CONTROL_API_TARGET = 'http://127.0.0.1:38890'
$env:CHAT_API_TARGET = 'http://127.0.0.1:38890'
npm run dev
```

测试服务正常退出时清理私有 schema；结束后移除上述临时变量或使用新终端恢复真实后端。浏览器验收记录、接口兼容与配置说明见 [PR3 工单工作台 API](docs/work-order-api.md)。本地操作身份仍是开发标识，PR7 接入正式认证。

### PR2：上下文 Worker 与故障恢复

Worker 是独立进程，不在 FastAPI 请求中启动，也不在进程内加载诊断/规划 Agent。PR4 起，配置了 `CONTEXT_*` 时 `python -m app.worker` 使用真实只读处理器；未配置时报告未配置并退出，不领取或回收真实业务工单：

```powershell
python -m app.worker

# 在开发数据库执行新增的非破坏性升级；不会自动执行 downgrade。
python -m alembic upgrade head

# 生成全新的 demo:<随机ID> 队列，只处理其中的模拟工单。
python -m app.worker --demo --demo-scenario success
python -m app.worker --demo --demo-scenario transient --demo-count 2
python -m app.worker --demo --demo-scenario permanent
```

演示要求 `APP_ENV=development/dev/test`，使用 `.env` 的 `DATABASE_URL`，运行前需执行 `python -m alembic upgrade head`（当前 head 为 `20261021_0006`）。演示只新增带 `worker-demo` 来源、独立队列名和“不是真实分析”说明的模拟工单，不修改既有工单；结果保留在数据库，可用已有详情接口查看审计。正常返回以 `ESCALATED` 和 `worker.demo_completed` 审计明确标注未做业务分析、需要人工处理；临时错误退避重试，永久错误进入 `FAILED`。不会创建虚假的 `FaultContext`，也不会将任务标为 `RESOLVED`。

超时故障注入可在当前 PowerShell 会话临时缩短每次处理时长（完成后移除临时覆盖）：

```powershell
$env:WORKER_MAX_PROCESSING_SECONDS = '1'
$env:WORKER_MAX_AUTO_RETRIES = '1'
python -m app.worker --demo --demo-scenario timeout
Remove-Item Env:WORKER_MAX_PROCESSING_SECONDS
Remove-Item Env:WORKER_MAX_AUTO_RETRIES
```

`WORKER_*` 配置见 `.env.example`；进程环境变量优先。每次领取使用数据库时间写入租约与不可延长的处理截止时间，心跳不能突破该截止时间。优先级数值较小的工单先领取，再按到期时间、创建时间和 ID 稳定排序。暂时错误、租约到期和优雅退出超时均消耗有限的自动重试预算；`Ctrl+C` 停止领取并等待 `WORKER_SHUTDOWN_SECONDS`，超时后取消可协作的异步处理器，若租约仍有效则按预算重新排队，已过期则由回收任务处理；进程被强制杀掉由兼容处理器在租约到期后回收。

`attempt_count` 继续仅表示人工重试次数；`auto_retry_count` 表示本轮已安排的自动重试，人工重试归零；`lease_generation` 每次领取递增且永不因重试归零。查询响应新增上述自动计数、租约代次、`processing_deadline_at` 和 `last_error_code`，已有路径、请求和核心字段保留。续租/结果必须匹配代次、状态和有效租约，取消后旧处理器不能提交。Worker 仅接收只读、可重入处理器；处理器必须使用可取消的异步调用，结果持久化钩子只执行短数据库操作，PR4 已在该钩子内原子写入真实上下文与 Outbox。

PR2 的 `app/agent_gateway/contracts.py` 仅定义独立 Agent 服务的提交/查询/取消与输入绑定契约，测试替身不代表真实服务。Outbox 在 PR4 已实现并保持 `PENDING`，Dispatcher/Reconciler、独立 Session、HTTP 调用及结果导入在 PR5 实现。分析期间不持有采集租约。

真实 PostgreSQL 测试在独立 `pr2_test_<随机ID>` schema 中覆盖行锁竞争、续租、超时、取消竞争、迟到结果、真实子进程强杀接管、空库与 PR1 数据升级，并回归原 PR1 API；不使用 SQLite 验证这些属性。测试结束清理独立 schema，不修改现有工单。迁移降级会丢失新增调度字段；存在 Worker 审计时主动拒绝降级，禁止为兼容旧枚举删除或重写审计。

详细状态机、取消语义及 PR 1 边界请参阅 [自愈 Agent 设计](docs/self-healing-agent-design.md)。

后续 PR 的工作内容、依赖和验收结果见 [PR 实现计划](docs/self-healing-agent-implementation-plan.md)。
