# PR6A：工单阶段控制与可交互 Session

日期：2026-10-24。设计基线见 [工单交互设计](work-order-interaction-design.md)。本轮在已有 PR6 之上增量实现；RAG 继续延期，后续沙箱／dry-run、审批及执行仍为 PR8–PR11。

## 实际交付

- 新增迁移 `20261024_0009`：工单的 `control_mode`、`control_revision`、`mode_source`、稳定 Session 绑定，Outbox 的 `human_requested`，以及默认／来源策略的版本表。已有自动工单保持自动，人工工单不自动升级权限。
- 自动化上限仍仅开放 `manual_only`、`auto_triage`。人工逐阶段模式在采集完成后停在 `CONTEXT_READY`；开始分析动作自动注入不可变上下文，执行首轮诊断与草案生成。自动至草案模式继续后台交接，不依赖页面在线。
- 工单详情提供处理策略设置、模式／接管、开始分析、重新采集及进入会话入口。失败但可重试的工单可以先接管再重试。模式变更用控制版本检查，并与恢复自动时创建持久交接意图共用事务。
- Dispatcher 在领取时锁定关联工单，自动请求只有当前控制权允许时才领取；已经获准启动的阶段可以完成。人工显式提交的任务只授权当前阶段，不能解除下一阶段门控。
- Chat 新增服务端分页的工单会话目录与稳定地址 `#/chat/work-orders/{work_order_id}`。采集完成即可出现在目录中；首次访问时通过内部幂等 ensure API 准备空 Session，首次后台分析也复用同一关联。不会为准备空会话而启动模型。
- 工单会话支持多轮输入、明确按钮或提示词要求生成新版。普通讨论使用 `discussion` 任务，跳过规划节点，不增加草案代次、不改变当前计划或工单业务状态。识别不清的生成要求可以使用明确按钮。
- 用户消息、上下文注入摘要及完整可公开的结构化分析答复持久保存；答复包含模型类型、诊断、假设、观察、缺失证据及候选。消息按游标加载早期记录；最近 Run 与全部候选决策可追溯。历史旧工单只展示当时实际保存的摘要，不伪造完整对话。
- 诊断和规划仍使用现有受限结构化图，以采集快照和有限的会话历史为输入；没有新增动态工具调用或展示模型内部思维链。采集证据和工具结果继续在工单上下文中查看。
- 客户端提交使用持久 Run ID 去重；同 Session 在途请求串行。传输重发不重复消息或候选。正式规划仍有每工单／分析代次唯一的数据库部分索引，讨论可在同代次产生多个 Run。
- 新版草案保持不可变历史并进入既有控制面静态策略审查。当前模式自动上限到草案；UI 的“提交此版本校验”明确禁用并提示 PR8，后端对应入口返回 501，绝不记录虚假的校验通过。

## 配置与接口

新交互接口限既有本地开发／测试环境，可信身份与权限集成由 PR7 完成。系统／来源策略只影响新工单：显式事件参数优先，其次来源配置、最后系统默认；未配置时默认人工。更新既有工单需显式保存模式，不能修改已结束或正在写入的工单。

| API | 行为 |
| --- | --- |
| `GET /api/v1/workflow-policy` | 默认模式、来源映射与当前修订号 |
| `POST /api/v1/workflow-policy` | 带 revision、reason 追加配置版本；`X-Actor-Id` 必填 |
| `POST /api/v1/work-orders/{id}/control` | automation_mode、control_mode、control_revision、reason；操作者必填，过时版本 409 |
| `POST /api/v1/work-orders/{id}/analyze` | TurnRequest，开始首轮分析并给草案，返回 202 |
| `POST /api/v1/work-orders/{id}/session/messages` | request_id（UUID）、message、kind（auto/discussion/plan），返回 202；在途冲突或 ID 输入不一致 409 |
| `POST /api/v1/work-orders/{id}/refresh-context` | 显式新建采集任务，reason 与操作者必填，保留 Session 与旧版本 |
| `GET /api/v1/work-order-sessions?page=1&page_size=20` | 已采集上下文的工单目录；按更新时间和 ID 排序 |
| `GET /api/v1/work-orders/{id}/session?before_sequence=...` | 可选历史消息游标，首轮分析前允许 run_id 为空 |
| `POST /internal/v1/work-order-sessions/ensure` | 服务身份接口，按 work_order_id 幂等关联 Session，不创建 Run |
| `POST /api/v1/work-orders/{id}/plans/{plan_id}/validate` | 返回 501，明确 PR8 尚未接入 |

Session 与工单关联在服务端校验；工单会话不能通过普通 `/api/chat` 的任意 thread_id 访问。终态仅查看；FAILED／ESCALATED 如需继续，先按既有重试流程开启新尝试。

## 运行与验证

重启控制面 API、上下文 Worker、Agent API／Runner 和 Dispatcher 前升级迁移；开发环境切换时先停止旧进程，避免旧 Worker 继续使用人工启动后自动交接的旧语义。

```powershell
python -m alembic upgrade head
python -m pytest -q  # PostgreSQL 项需 TEST_DATABASE_URL
python tests/pr6a_process_smoke.py  # 明确调用真实模型，有模型用量
npm run build --prefix k8sAgentUI
node tests/pr6a_ui_smoke.cjs  # 需 playwright 与已安装的 Chrome
```

真实进程验收在随机私有 schema 中运行五个独立进程，使用真实只读采集和真实模型三轮分析，结束后清理测试 schema 与子进程。UI 验收使用明确的 HTTP 测试数据，覆盖首轮、新版、讨论、接管、刷新、Markdown 净化及桌面／手机发送入口可见性，不能当作真实模型验收。

验证结果：

- 全量回归（含真实 PostgreSQL）**292 passed**，168.45 秒；目录预览增量修改后复验 PR6A 接口测试 **8 passed**（15.14 秒）；最终补齐讨论的证据引用校验后，PR6A 与图相关模块 **19 passed**（16.47 秒）。
- PostgreSQL 验证空库升级、上一版本数据保留、模型／迁移一致性、人工采集不交接、接管与恢复、同会话并发／幂等、讨论保留当前候选、历史游标及有交互数据时拒绝有损降级。
- 真实五进程验收通过：人工采集后确实等待显式分析；同一 Session 完成首次分析、讨论和生成新版，共 3 个 Run、9 条消息、9 项历史候选，最终 DIAGNOSED；每 Run 仅领取一次，所有候选 execution_enabled=false，没有集群写入。私有 schema 与验收子进程已清理。
- 前端构建与无头 Chrome 的桌面 1440×1000、手机 390×844 检查通过：首轮／讨论／新版、模式修改、刷新恢复、输出净化、无横向溢出，发送按钮保持在可见区域；页面脚本错误为 0。该 UI 检查采用明确测试替身。
- 本地数据库已升级到 `20261024_0009`，五个后端进程已重启；控制面、Agent 健康检查及前端代理的配置、目录、历史接口均返回 200，启动日志无 ERROR／Traceback。旧业务工单与原摘要保留，未自动重新采集或调用模型。
- 真实本地页面只读检查通过：Chat 工单目录显示 5 张已有工单，指定旧会话显示原有 1 条消息，页面脚本错误为 0；没有将旧摘要补造为新对话。
- `git diff --check` 通过。

[桌面会话截图](images/pr6a-session.png)、[手机会话截图](images/pr6a-session-mobile.png)。
