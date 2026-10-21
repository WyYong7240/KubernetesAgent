# Kubernetes 运维智能体 (K8s-Ops-Agent)

这是一个基于 **LangGraph** 和 **MCP (Model Context Protocol)** 构建的高级 Kubernetes 运维智能体。它能够通过自然语言与用户交互，自动执行集群诊断、日志查询、资源管理等任务，并结合 RAG 知识库提供专业的排错建议。

## 🚀 核心功能

- **多智能体协作 (Multi-Agent)**：采用“主管 (Supervisor) + 专家 (Experts)”架构。
    - **Supervisor**：负责任务分发与流程控制。
    - **OPS (运维专家)**：直接对接 K8s 集群，执行 Pod 查询、日志获取、资源描述等操作。
    - **RESEARCH (研究员)**：查阅 K8s 官方文档及内部 SOP，提供理论支持和排错指南。
    - **CHAT (接待员)**：负责日常问候与通用问答。
- **MCP 协议集成**：通过 MCP 协议连接多个工具服务器，实现大脑（LLM）与手脚（Tools）的解耦。
    - 支持本地 stdio 模式 (`local_mcp_server.py`)。
    - 支持外部网络 SSE 模式 (`kubernetes-mcp-server`)。
- **持久化记忆**：使用 `MemorySaver` 实现基于 `thread_id` 的多轮对话记忆，能够联系上下文进行推理。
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

## 📦 部署与运行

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

首个控制面切片已经提供了持久化事件接收和工单状态机；它没有 Kubernetes 写能力，也不会执行任何命令。旧聊天 Demo 仍以 `python k8sAgent.py` 启动，新控制面以独立 ASGI 入口运行：

```bash
# 1. 安装控制面依赖（首次）
pip install -e ".[dev]"

# 2. 启动本地 PostgreSQL（需要 Docker）
docker compose up -d postgres

# 3. 首次配置时复制模板（已有 .env 时直接编辑，不要覆盖），然后执行迁移
cp .env.example .env
python -m alembic upgrade head

# 4. 启动工单 API
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 38889
```

开发环境的 `POST /api/v1/root-cause-events` 接收版本化 DAGGER 事件；`manual_only` 工单先进入 `WAITING_MANUAL`，然后由 `POST /api/v1/work-orders/{id}/trigger` 进入队列。可通过 `GET /api/v1/work-orders` 与 `GET /api/v1/work-orders/{id}` 查询。生产环境必须设置 `DAGGER_WEBHOOK_SECRET`，并通过 `X-Dagger-Signature: sha256=<hex>` 对请求体进行 HMAC-SHA256 验签。

控制面需要 Python 3.12+。FastAPI 和 Alembic 均自动读取项目根目录的 `.env`，进程环境变量优先于文件；Windows 访问 WSL PostgreSQL 时使用 `127.0.0.1:5432`。工单测试不需要 LLM API Key。当前支持的自动化模式为 `manual_only` 和 `auto_triage`，其他模式返回 `422`。人工操作 API 暂用于本地开发，`X-Actor-Id` 仅记录操作者，不代表身份认证；正式部署前需要接入认证和权限控制。

API 启动后，打开 `http://127.0.0.1:38889/docs` 即可在 Swagger 中提交 `examples/root-cause-event.json` 的样例。也可以在 Windows PowerShell 中执行：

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

`/healthz` 仅检查 API 进程，真实数据库连通性应通过工单查询或事件写入验证。PR2 已提供独立上下文 Worker 框架，但默认未配置真实业务处理器，因此人工触发的真实工单仍保留在 `QUEUED`。PR4 接真实只读采集，PR5 通过 HTTP 交给独立 KubernetesAgent 服务的工单 Session 分析。为了重复测试新建路径，可以修改样例中的 `external_event_id`。

运行默认测试使用 `python -m pytest -q`。真实 PostgreSQL 集成测试需要显式提供测试连接；每个测试会创建并清理独立的 `pr1_test_<随机ID>` schema，通过 Alembic 建表，不修改现有工单：

```powershell
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://ops_agent:ops_agent_dev@127.0.0.1:5432/kubernetes_agent'
python -m pytest -q
```

集成测试覆盖迁移重复执行、ORM/迁移一致性、事件创建与并发幂等、脱敏、人工操作及新应用实例读取已有工单。

### PR3：Chat 与工单工作台

在现有 Vue 页面内切换“故障工单”和“Agent 对话”。工单支持分页、状态/来源筛选、详情、脱敏事件、审计时间线、填写原因后触发/取消/重试，以及每 5 秒轮询。选中工单的地址可直接打开，刷新后重新读取数据库。演示工单和未接入的 Agent Session 有明确提示。

Chat 页面沿用工作台的配色，提供会话列表、提问引导、可编辑预设、正文复制、代码高亮及导出。窄屏可通过顶部入口打开会话与设置；Enter 发送，Shift+Enter 换行。原浏览器历史、预设和操作人配置继续使用，接口仍为 `/api/chat`。预览与验证记录见 [Chat 页面设计](docs/chat-ui.md)。

```powershell
# 终端 1：按前文准备数据库后启动真实工单 API
python -m uvicorn app.main:app --host 127.0.0.1 --port 38889

# 终端 2：需要普通 Chat 时启动原 Agent（需要已有模型/MCP 配置）
python k8sAgent.py

# 终端 3：启动工作台
cd k8sAgentUI
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。开发代理默认将工单请求转至 `38889`，Chat 转至 `38888`；两者可独立启动，Chat 不可用不会阻止工单浏览。配置示例见 `k8sAgentUI/.env.example`，需要覆盖时新建 `.env.local`，不覆盖根目录已有 `.env`。端口冲突时以 Vite 实际输出为准。

前端构建使用 `npm run build`。产物在 `k8sAgentUI/dist`，部署时需要配置 `/api/v1`、`/api/chat` 反向代理，或使用两个 `VITE_*_API_BASE`；`vite preview` 不提供开发 API 代理。直接跨域时控制面需要明确配置 `CORS_ORIGINS`。

浏览器验收可使用独立测试服务：在仓库根目录执行 `python tests/workbench_server.py`，它通过 Alembic 建立随机 `pr3_ui_*` schema 并加入合成工单，提供明确标识的 Chat HTTP 测试替身，不调用真实模型或集群。在前端终端临时设置以下变量后运行 `npm run dev`：

```powershell
$env:CONTROL_API_TARGET = 'http://127.0.0.1:38890'
$env:CHAT_API_TARGET = 'http://127.0.0.1:38890'
npm run dev
```

测试服务正常退出时清理私有 schema；结束后移除上述临时变量或使用新终端恢复真实后端。浏览器验收记录、接口兼容与配置说明见 [PR3 工单工作台 API](docs/work-order-api.md)。本地操作身份仍是开发标识，PR7 接入正式认证。

### PR2：上下文 Worker 与故障恢复

Worker 是独立进程，不在 FastAPI 请求中启动，也不在进程内加载诊断/规划 Agent。PR2 默认入口明确报告未配置业务处理器并退出，不领取或回收真实业务工单：

```powershell
python -m app.worker

# 在开发数据库执行新增的非破坏性升级；不会自动执行 downgrade。
python -m alembic upgrade head

# 生成全新的 demo:<随机ID> 队列，只处理其中的模拟工单。
python -m app.worker --demo --demo-scenario success
python -m app.worker --demo --demo-scenario transient --demo-count 2
python -m app.worker --demo --demo-scenario permanent
```

演示要求 `APP_ENV=development/dev/test`，使用 `.env` 的 `DATABASE_URL`，运行前需升级到 `20261020_0002`。演示只新增带 `worker-demo` 来源、独立队列名和“不是真实分析”说明的模拟工单，不修改既有工单；结果保留在数据库，可用已有详情接口查看审计。正常返回以 `ESCALATED` 和 `worker.demo_completed` 审计明确标注未做业务分析、需要人工处理；临时错误退避重试，永久错误进入 `FAILED`。不会创建虚假的 `FaultContext`，也不会将任务标为 `RESOLVED`。

超时故障注入可在当前 PowerShell 会话临时缩短每次处理时长（完成后移除临时覆盖）：

```powershell
$env:WORKER_MAX_PROCESSING_SECONDS = '1'
$env:WORKER_MAX_AUTO_RETRIES = '1'
python -m app.worker --demo --demo-scenario timeout
Remove-Item Env:WORKER_MAX_PROCESSING_SECONDS
Remove-Item Env:WORKER_MAX_AUTO_RETRIES
```

`WORKER_*` 配置见 `.env.example`；进程环境变量优先。每次领取使用数据库时间写入租约与不可延长的处理截止时间，心跳不能突破该截止时间。优先级数值较小的工单先领取，再按到期时间、创建时间和 ID 稳定排序。暂时错误、租约到期和优雅退出超时均消耗有限的自动重试预算；`Ctrl+C` 停止领取并等待 `WORKER_SHUTDOWN_SECONDS`，超时后取消可协作的异步处理器，若租约仍有效则按预算重新排队，已过期则由回收任务处理；进程被强制杀掉由兼容处理器在租约到期后回收。

`attempt_count` 继续仅表示人工重试次数；`auto_retry_count` 表示本轮已安排的自动重试，人工重试归零；`lease_generation` 每次领取递增且永不因重试归零。查询响应新增上述自动计数、租约代次、`processing_deadline_at` 和 `last_error_code`，已有路径、请求和核心字段保留。续租/结果必须匹配代次、状态和有效租约，取消后旧处理器不能提交。Worker 仅接收只读、可重入处理器；处理器必须使用可取消的异步调用，结果持久化钩子只执行短数据库操作，PR4 在该钩子内原子写入真实上下文与 Outbox。

PR2 的 `app/agent_gateway/contracts.py` 仅定义独立 Agent 服务的提交/查询/取消与输入绑定契约，测试替身不代表真实服务。Outbox 在 PR4 实现，独立 Session、HTTP 调用及结果导入在 PR5 实现。分析期间不持有采集租约。

真实 PostgreSQL 测试在独立 `pr2_test_<随机ID>` schema 中覆盖行锁竞争、续租、超时、取消竞争、迟到结果、真实子进程强杀接管、空库与 PR1 数据升级，并回归原 PR1 API；不使用 SQLite 验证这些属性。测试结束清理独立 schema，不修改现有工单。迁移降级会丢失新增调度字段；存在 Worker 审计时主动拒绝降级，禁止为兼容旧枚举删除或重写审计。

详细状态机、取消语义及 PR 1 边界请参阅 [自愈 Agent 设计](docs/self-healing-agent-design.md)。

后续 PR 的工作内容、依赖和验收结果见 [PR 实现计划](docs/self-healing-agent-implementation-plan.md)。
