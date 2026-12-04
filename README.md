# KubernetesAgent

**版本说明：本分支是独立部署的本地实现版本，非 DeepSeek Harness（DSH）插件版本。** 工单、流程控制和修复建议由本项目的服务提供。DSH 集成仍处于方案讨论阶段。

KubernetesAgent 将 DAGGER 上报的根因事件转成可追踪的 Kubernetes 运维工单。系统采集只读证据，由独立 Agent 生成诊断和修复建议。候选操作经过策略校验、沙箱与集群 dry-run、人工审批后，才可由专用执行服务提交。执行后持续检查集群和业务健康，并按策略处理补偿或人工升级。

## 当前实现

- **工单工作台**支持事件去重、上下文采集、诊断会话、重新分析、计划版本和审计记录。
- **受控执行**使用版本化操作策略、审批绑定与独立的 mTLS 执行服务。集群执行需要配置目标范围、身份与准入策略。
- **健康验证与恢复（PR11）**支持执行后观察、结果对账和有界补偿。验证范围见 [PR11 验收记录](docs/pr11-acceptance-closeout-20261105.md)。
- **服务分批与资源操作（PR12）**实现按服务分批、容器资源建议及受控调整，以及基于已验证 Deployment Revision 的镜像回退。按现有验收记录，本地回归、隔离 PostgreSQL 和准入表达式检查已通过，真实集群部署与完整故障链路验收待办。见 [PR12 实现与验收准备](docs/pr12-implementation.md)。

## 本地启动

需要 Python 3.12+、PostgreSQL，以及运行前端所需的 Node.js 和 npm。使用 Docker Compose 可以启动本地 PostgreSQL。

在仓库根目录安装依赖并启动数据库。首次配置时，将 .env.example 复制为 .env。按 [部署与认证说明](docs/pr7-acceptance.md) 配置数据库迁移账号、运行账号、检查点表和本机登录，再启动控制面。

```powershell
python -m pip install -e ".[dev]"
docker compose up -d postgres
# 配置 MIGRATION_DATABASE_URL 后运行
python -m alembic upgrade head
# 完成运行账号授权和登录初始化后运行
python -m uvicorn app.main:app --host 127.0.0.1 --port 38889
```

处理真实分析工单时，配置 .env.example 中的 CONTEXT_* 和 Agent 服务相关变量，再从仓库根目录分别启动以下进程。

| 进程 | 命令 |
| --- | --- |
| 独立 Agent API | `python -m app.agent_service` |
| Agent 分析 Runner | `python -m app.agent_service.runner` |
| 工单采集 Worker | `python -m app.worker` |
| 分析调度进程 | `python -m app.agent_gateway.dispatch` |

在另一个终端启动工作台，访问 Vite 输出的本地地址。

```powershell
Set-Location k8sAgentUI
npm ci
npm run dev
```

测试入口为 `python -m pytest -q`。PostgreSQL 集成测试需要通过 TEST_DATABASE_URL 显式提供测试数据库。

## 文档

- [项目介绍](docs/微服务异常监控与受控自愈智能体项目介绍.md) · [总体设计](docs/self-healing-agent-design.md)
- [工单 API](docs/work-order-api.md) · [工单交互](docs/work-order-interaction-design.md)
- [校验控制面](docs/pr8-control-plane.md) · [审批设计](docs/pr9-approval-design.md) · [受控执行配置](docs/pr10-execution.md)
