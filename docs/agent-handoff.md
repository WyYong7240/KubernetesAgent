> 2026-11-05 PR12 代码进展：PR12a 服务分批、PR12b 资源建议、PR12c 资源受控修改与补偿、PR12d 已验证 Revision 镜像回退已实现；默认回归572 passed，隔离 PostgreSQL13 passed，准入表达式252次检查及前端构建通过。按用户决定，后续统一部署、建立健康基线并构造故障做整链路验收，本轮不注入故障。PR11 已本地提交 `41c8ae2`，PR12 未提交；PR11 例外及生产写入关闭边界继续保留。见 [PR12 实现记录](pr12-implementation.md)。

> 2026-11-05 PR11 本地归档：本说明随独立 PR11 提交保存，迁移 head 为 `20261031_0014`；独立快照回归519 passed、真实 PostgreSQL 专项31 passed、前端构建通过。提交范围及证据保留方式见 [本地归档核对](pr11-local-commit-20261105.md)。PR11 已知例外继续保留。

> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

> 2026-11-04 20:48：第五阶段受控503试点已实际运行。真实模型诊断/Checkpoint/结果导入通过，但只生成只读调查候选，修复闭环0/1，不标PR11通过。故障已人工撤销；executor0、Deny、目标4/4，失败和模型结果保留。见 [第五阶段记录](pr11-stage5-acceptance.md)。

> 2026-11-04 第五阶段增量：整库一致快照隔离恢复、六项受限身份检查、真实 MCP 观察的恢复库人工处置 API，以及非空模拟 Checkpoint 恢复重放已完成。真实事件/模型执行闭环、负向浏览器及受限 Checkpoint 身份复验仍待完成。见 [第五阶段记录](pr11-stage5-acceptance.md)。

> 2026-11-04：第四阶段真实集群异常矩阵 **17/17 通过，逐项收尾通过**。最终核对执行器0、启动锁Deny、目标4/4，临时故障策略撤回。恢复期限缺陷已修复并实机复验；历史失败保留。详见 [第四阶段验收记录](pr11-stage4-acceptance.md)。第五阶段真实事件/模型诊断、负向界面/人工处置及一致备份恢复尚未验收，PR11 不标整体验收完成。

# KubernetesAgent 开发交接说明

2026-11-03 最新验收：SSH 已接通，镜像权限和 Windows/Linux 健康契约解析问题已修复；真实 Pod 预检、12项准入、5项mTLS门禁，以及真实 API→审批→执行→持续健康链路通过（12次采样，361.55秒，RESOLVED且释放互斥，补偿0）。浏览器真实账本展示已复验并修正完成状态标题，前端构建通过。收尾 executor 0、启动锁 Deny、目标4/4；凭据不入库、README未修改。失败/补偿矩阵、真实事件/模型试点和一致备份恢复仍未完成，PR11不标整体验收通过。详见 [最新验收记录](pr11-acceptance-20261103.md)。

以下段落为此前进度记录：

2026-11-03 最新阻点：刷新镜像 `sha256:31d562c2...c3a5a5` 已 staged，但真实 Pod 在导入时报 `ModuleNotFoundError: app.security.database`（已通过只读 MCP 取得日志），不是预检通过；executor 0/锁 Deny/数据库会话保留。已更新 `dist/pr11-pod-preflight.tar.gz` 补导入阶段路径/权限/模块来源诊断，等待用户回传新 JSON，无需盲目重建。后续 Dockerfile 加非 root import/CA smoke check，尚未实际构建。详见 [executor 记录](pr11-executor-handoff-20261103.md)。

2026-11-03 最新：真实 Pod 只读预检已成功（数据库/TLS/Kube GET/HTTPS collector），保持 executor 0/锁 Deny。但旧镜像仍含已独立确认的 Prometheus 毫秒舍入误拒绝问题；已交付 `dist/pr11-runtime-refresh.tar.gz` 组合刷新包，合并修正重建→摘要校验→containerd 导入→模板更新→Pod 复检，不改数据库或启动服务。待用户返回 `pr11-runtime-refresh.json` 后进入真实准入与 mTLS 阶段；完整验收未完成，详见 [最新 executor 协同](pr11-executor-handoff-20261103.md)。

2026-11-03 executor 后续：用户已完成 BuildKit 构建及 master 节点 containerd k8s.io 导入，固定 manifest digest `14419b74...7d10` 核对通过。当前交付 [启动锁下预配置步骤](pr11-executor-handoff-20261103.md)，待用户回传 stage JSON；只配置 PR11 guard、精确指标出口和 0 副本镜像模板。隔离数据库/受限角色/备份及真实执行矩阵仍待完成，不得先启动 executor 或移除 bootstrap lock。

2026-11-03 最新协同入口：[PR11 executor 接入准备](pr11-executor-handoff-20261103.md)。用户已完成探针、发现 RBAC、告警/记录规则和临时 HTTPS 入口接入；真实查询五项健康信号各唯一且有效，规则 health=ok。已交付仅构建镜像的源代码包，待用户回传构建结果；PR11 executor/隔离数据库/准入与写入演练尚未部署，不标整体验收通过。README 未修改。

2026-11-01 PR11 已开始验收，首读 [当前验收记录与服务器协同](pr11-acceptance-20261101.md)。本轮默认全集独立复验 507 passed、2 skipped、183 deselected；真实 PostgreSQL 执行/验证专项 18 passed，前端构建及本地 CEL 106 次检查通过，真实只读上下文采集 complete。首轮默认回归出现一项 TLS 无证书探针不确定失败，单项与全集复跑通过，首轮证据保留，根因未确认。SSH 现有密钥认证失败，用户选择在服务器执行 `tools/pr11_server_preflight.py` 并交回 JSON；业务指标、HTTPS 接入及真实故障试点尚未完成，不标 PR11 整体验收通过。

2026-10-31 当前交接：PR10 已提交 `82911ea`，代码与隔离集群验收完成。PR11 核心代码现已接通：持久健康队列、Kubernetes/Prometheus 采集、基线与三态判定、受限一次补偿/逆向 dry-run、人工互斥释放、API/UI、运行指标及迁移 `20261031_0014`；当前工作区未提交、未部署。默认回归批次 505 passed、181 skipped，真实 PostgreSQL 专项 31 passed，前端构建和 CEL 106 次检查通过；最终增量专项见 [PR11 实施计划](pr11-implementation-plan.md)。实现与启用详见 [PR11 交付说明](pr11-verification.md)。真实事件/模型/健康与失败补偿试点、指标源接入、备份恢复和浏览器实机验收仍未完成，不标 PR11 整体验收通过；业务写入仍关闭，README 本轮未改。历史 PR10 收尾为启动锁恢复、executor 0 副本、目标 4 副本，非本轮实时观察。下文旧进度为历史记录。

2026-10-31 PR9 工作区已实现并验证：首读 [PR9 实现与验收](pr9-acceptance.md)。审批、失效恢复、API/UI 和 PR8 衔接已落地；真实 sandbox/dry-run/MCP 的两个方案到 APPROVED 且目标不变。尚未提交或部署业务环境，执行仍关闭。下方“仅设计”是历史进度。

2026-10-30 PR9 设计已完成、代码尚未实现：首读 [PR9 精确审批设计](pr9-approval-design.md)，包含数据、API、状态衔接、权限、并发及验收矩阵。用户确认允许有 approver 权限的提交人自审批；PR9 审批后仍不执行。PR8 本地代码提交为 `6cde4fc`，业务环境启用仍按下方验收记录办理。

2026-10-30 代码收尾后先读 [PR8 代码与真实接入验收](pr8-code-acceptance-20261030.md)：adapter/Worker 已接入，扩容/重启在隔离真实工单到达 DRY_RUN_PASSED；正式业务库迁移/授权、部署配置和正式浏览器复验待完成。下列“adapter 尚未实现”为先前进度。

## 2026-10-30 PR8 最新交接入口

**新会话先读 [PR8 当前进度与后续任务](pr8-handoff-20261030.md)。** 沙箱、正式 dry-run 准入、独立 validator、同 Pod Token 轮换、续期 timer、独立账本恢复及固定 NodePort 已部署验收；Windows 带证书 LAN 访问也已实测通过。控制面远程 adapter 仍未实现，Worker CLI 默认 UnavailableAdapter，真实工单/UI 尚未接通，PR8 整体未完成。

下一项为两个 HTTPS adapter、Worker 固定配置和超时/租约接入，再核对数据库部署并联调到 DRY_RUN_PASSED。严格 Windows 无证书告警、非 LAN 阻断及真实叶证书重签热加载仍待分别补验，不能将 EOF 算作拒绝通过。当前为 `dev` / HEAD `6f20994`，大量 PR8 改动尚未提交；接手须继续同一工作区。下列早期“外部环境尚未实现/部署”及旧基线描述仅为历史记录，以新交接快照及代码为准。

2026-10-28 PR8-A 已实现：见 [动作注册表、策略与版本绑定](pr8a-operations.md)。静态策略与 dry-run 共用注册动作；策略可通过管理员 UI 编辑、校验、导出草稿，经部署应用。旧版候选/验证不得补写新绑定，须重新生成；本轮没有新数据库列。下一步推进 PR8-B，当前代码尚未部署，也未启用写执行。

2026-10-28 已确认方案：后续开发先读 [自愈工作流具体实现方案](self-healing-workflow-implementation-design.md)。用户已同意总体流程；本文档将其细化为动作注册表、版本化策略、精确审批、受限执行/对账、健康验证与有限补偿，并列出 PR8-A/B、PR9–PR11 任务。该方案尚未实现；接手从 PR8-A 开始，继续复用现有控制面，外部 Linux/Kubernetes 支持到位后再推进真实接入。

2026-10-27 PR8 代码更新：控制面已新增持久校验任务、不可变报告、租约恢复与迟到结果隔离、候选提交/阶段启动/撤回 API、人工/自动门控及 UI。迁移 head 为 `20261027_0011`，未应用到现有业务库。Linux 沙箱与 Kubernetes dry-run 实现待用户后续提供；默认适配器明确返回不可用。接手先读 [PR8 控制面实现与接入契约](pr8-control-plane.md)，以下“尚未实现”描述是本轮之前的历史准备记录。

2026-10-27 最新进展：本机 PR7 账号、服务器业务库迁移、独立运行账号及 Checkpoint 已配置，工作台真实登录、Chat 的 MCP 查询和上下文采集通过。PR8 专用测试范围为 `k8sagentsystem`，`pr8-test-web` 两副本就绪；`social-network` 保留已有只读诊断。集群实际为 Kubernetes `v1.30.1`，服务器 Ubuntu 22.04.5、nerdctl/containerd 已核实。沙箱、受限 dry-run validator 及准入保护尚未实现或部署，详见 [PR8 实施准备](pr8-implementation-plan.md)。

当前代码基线：本地 `dev` 已归档至 `9f79d4a`（环境准备与测试清单），PR7 功能提交为 `8021a85`，均未在本轮推送。PR7 历史全量回归 **317 passed**，本轮未重跑全量回归；本轮验证为运行账号权限、真实登录/Chat 与真实只读采集。工单事件到候选的新环境完整链路尚待复验，DAGGER 正式发送端待建设。下一开发阶段为 PR8，不需要用户先自行搭建完整沙箱或设计准入规则。

后续实施注意：先核实 namespace 接入标记（最近采集为 `enrolled=false`），再实现持久校验任务、远程隔离 Runner、限定 validator 和准入策略及 UI 阶段操作；部署时验证禁网和资源限制。服务器曾因缺少 CNI bridge 插件无法启动 nerdctl 默认网络，PostgreSQL 改用 host 网络并监听指定 LAN 地址，该方式不能用于 PR8 沙箱。应用仍从本机回环工作台登录，尚未验收局域网 HTTPS 工作台。当前代理执行上下文无法使用 root SSH 免密，服务器操作暂由用户终端执行。修改身份/范围配置须同步重启控制面与 Agent 并重新登录，避免配置版本不一致造成 Chat 401。

2026-10-24 PR7 更新：已实现本地单账号登录、角色及 cluster/namespace 范围授权、DAGGER 防重放、个人会话归属和审计保护。当前迁移 head 为 `20261024_0010`；部署步骤、验证及尚待启用事项见 [PR7 交付记录](pr7-acceptance.md)。PR8–PR12 待实施，RAG 继续延期。下文早期交付记录保留为历史事实。

PR7 部署约束已确认：单人本机／局域网使用、无统一登录平台、暂不多租户；仅 DAGGER 来源，正式发送机制尚未构建。实施方案收敛为本地单账号会话认证、范围授权、独立服务身份与审计保护，详见 [PR7 实施准备](pr7-implementation-plan.md)。不再要求准备 OIDC 或多个真实用户；真实 DAGGER 发送联调单独记录依赖。

2026-10-24 基线归档：PR6 与 PR6A 已共同提交到本地 `dev` 的 `bf4319c`，未推送远端。本轮真实 PostgreSQL 全量回归 293 passed、前端构建通过。PR7 的代码现状、实施拆分及用户准备事项见 [PR7 实施准备](pr7-implementation-plan.md)；该文保留实施前准备，最终交付以 PR7 交付记录为准。

2026-10-24 实现更新：PR6A 已新增阶段门控、模式配置、工单 Chat 会话与多轮草案交互；实际交付范围和验收状态见 [PR6A 交付记录](pr6a-acceptance.md)。后续章节包含历史交付记录和目标设计，当前实现以交付记录为准；沙箱／dry-run、审批和执行仍未开放。

## 2026-10-24 PR6A 交付与下一步

PR6A 已按 [工单自动／人工处理与会话交互设计](work-order-interaction-design.md) 交付模式配置、人工接管、阶段启动与可交互会话。自动工单的分析与草案记录可从 Chat 的工单会话目录访问；人工逐阶段启动，开始分析后自动注入上下文并给首版草案，同 Session 可多轮讨论或生成新版。当前自动上限到草案，提交候选校验的 UI 入口禁用、API 返回 501；PR8 接入校验后，人工选择版本并显式提交，自动模式按配置推进。PR7 已补齐可信身份、权限与审计约束；后续校验、审批与执行依赖 PR8–PR11。

以下保留原有接口与页面的交付记录，实际行为以各版本说明为准。

上轮交付更新：2026-10-23。PR5 修复已提交到本地 `8e8be88`；PR6 已实现版本化计划、受限写候选和控制面策略闭环，当时迁移 head 为 `20261023_0008`。PR6 当轮能力、启动和验收以 [PR6 交付记录](pr6-acceptance.md) 及实现计划第 7.1 节为准。下文 2026-10-21 快照中的“mock”“完成 PR5”等描述为历史上下文，不再代表当前引擎或剩余任务。该段为 PR6 时的交接快照；当前 PR7 已实现，PR8–PR12 未实施，RAG 继续延期。

历史同步日期：2026-10-21。适用于接手当前项目的开发者或 Agent。本文件记录当前事实、已确认的架构与后续交付边界，不代表启动后续 PR 的授权。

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
| PR5 | 进行中 | 已交付：独立服务入口、内部 202/409/404/取消协议、Session/消息/Run 持久化、每 Session 串行运行租约、可回收 Runner、mock 确定性引擎、Outbox Dispatcher/Reconciler、`DIAGNOSING` 迁移与结果导入、显式重新分析（新 generation/Run、旧结果保留）、分析结果页签、全局并发/排队上限、Session 读取接口与工单 Session 历史展示、LangGraph 诊断图与 PostgreSQL Checkpointer、真实模型（DeepSeek `deepseek-flash`，JSON 模式）诊断/草案/Chat、`/api/chat` 兼容层（chat Session/消息/有界历史，无模型时 503）、远程 MCP/Prometheus 只读工具（7 个，namespace 白名单，Secret 拒绝），Vite 已默认使用该服务；未交付：RAG/知识库对齐 |
| PR6–PR12 | 待实施 | 命令策略、认证、沙箱/dry-run、审批、受控执行、效果验证/补偿和灰度 |

当前真实工单的可演示路径：

```text
manual_only：事件 → WAITING_MANUAL → 人工触发 → QUEUED → Worker 只读采集 → CONTEXT_READY
auto_triage：事件 → QUEUED → Worker 只读采集 → CONTEXT_READY
CONTEXT_READY → Dispatcher 提交 → DIAGNOSING → Agent Runner（mock）→ Reconciler 导入 → DIAGNOSED
```

配置 `CONTEXT_MCP_URL`、`CONTEXT_CLUSTER_ID`、`CONTEXT_ALLOWED_NAMESPACES` 后，`python -m app.worker` 消费真实工单；未配置时仍报告未配置并退出。`python -m app.worker --once` 处理完当前到期工单后退出，`python -m app.context.smoke` 可单独跑一次真实采集而不写数据库。PR2 的 DemoHandler 仍只在新 `demo:*` 队列验证领取框架，结果 `ESCALATED` 表示需要人工处理，不是故障已修复。

当前数据库表为 `work_orders`、`root_cause_events`、`audit_events`、`fault_contexts`、`agent_analysis_requests`，以及 PR5 的 `agent_sessions`、`agent_messages`、`analysis_runs`；仓库迁移 head 为 `20261021_0007`。Outbox 由 Dispatcher 提交、Reconciler 导入，工单可到达 `DIAGNOSED`；Agent 服务仍是 mock 引擎，不调用模型、不产生命令草案，因此 `DIAGNOSED` 不代表真实根因结论。

目前事件入口仅接受 `manual_only` 与 `auto_triage`，其他自动化模式返回 422。设计中的更高自动化等级仍属后续阶段。人工 API 的 `X-Actor-Id` 是开发用声明标记，正式用户/服务身份与权限在 PR7 接入；PR7 完成前不把这些入口作为共享环境正式服务发布。

## 4. 代码基线与入口

本次同步前分支为本地 `dev`，PR5 已提交到 `574107e`，其上是本次文档提交；相对本地保存的 `origin/dev` 引用领先多个提交，未执行远端推送。其他 Agent 接手时须重新查看 `git log`/`git status`，不假定这份快照一直不变。

| 提交 | 内容 |
| --- | --- |
| `bba5ab3` | PR1 工单控制面与事件接收；已进入现有历史 |
| `0ce124e` | PR2 Worker 队列、租约与 Agent 网关契约 |
| `f5b1328` | PR3 工单工作台 |
| `0266fce` | Chat 页面视觉与交互优化 |
| `3b6e683` | PR4 FaultContext/Outbox 迁移、只读采集器与 Worker 真实模式 |
| `a01aeb4` | PR4 准入、适配器、原子交接与 API 测试 |
| `50c5928` | PR4 工作台“故障上下文”页签 |
| `df84ac3` | PR4 Outbox 改存网关 `AnalysisRequest` 信封（哈希与 generation 对齐契约） |
| `4650719` | PR5 Session/消息/Run 表、内部协议 API、运行租约与 mock 引擎 |
| `574107e` | PR5 内部协议、租约与恢复测试 |
| `ca23429` | PR5 Dispatcher/Reconciler、`DIAGNOSING` 迁移与结果导入 |
| `6c0523c` | PR5 工作台“分析结果”页签 |
| `e30b8cc` | PR5 网关/调度/导入/取消测试 |
| `4d3952d` | PR5 显式重新分析与 `analysis.reanalysis_requested` 审计 |
| `826710e` | PR5 重新分析、崩溃窗口测试与 UI 状态 |
| `9df7b79` | PR5 并发/排队上限与 Session 读取接口 |
| `2632da4` | PR5 容量、超时与 Session 视图测试 |
| `5252035` | PR5 控制面 Session 历史代理 |
| `d1ee43e` | PR5 工作台 Session 历史展示 |
| `01ed90e` | PR5 Session 代理与绑定测试 |
| `8cfd422` | PR5 页签深链、Session 自动加载与页头能力标识 |
| `553e479` | PR5 工作台截图 |
| `8345114` | PR5 并发交接/导入与取消补发测试 |
| `300fe5c` | PR5 LangGraph 诊断图与 PostgreSQL Checkpointer |
| `6457c42` | PR5 图、草案拒绝与 Checkpointer 测试 |
| `771588c` | PR5 模型修复上限、证据引用校验与版本记录 |
| `eae6b1b` | PR5 Chat 兼容层（thread Session、历史、503） |
| `9386ab1` | PR5 Chat 持久化与并发测试 |
| `0b31229` | PR5 JSON 模式结构化输出与代理安全的模型客户端 |
| `cfdcfee` | PR5 Chat 接入远程 MCP/Prometheus 只读工具并切换前端默认 |

| 路径 | 接手时关注点 |
| --- | --- |
| [app/main.py](../app/main.py)、[app/api/work_orders.py](../app/api/work_orders.py) | 控制面入口、事件/查询/人工操作、CORS 与详情上下文/分析结果投影 |
| [app/work_orders/service.py](../app/work_orders/service.py)、[transitions.py](../app/work_orders/transitions.py) | 业务事务、脱敏、分页、状态校验、审计与 Outbox 失效 |
| [app/worker.py](../app/worker.py) | 真实上下文 Worker（`--context`/默认启用、`--once`）与隔离 Demo CLI |
| [app/context](../app/context) | 配置、范围准入、MCP/Prometheus 客户端、采集器、Outbox 持久化、采集 smoke |
| [app/agent_service](../app/agent_service) | 独立服务入口、内部协议、Session/Run 仓储、运行 Runner 与 mock 引擎 |
| [app/agent_gateway](../app/agent_gateway) | 契约、HTTP 客户端、Dispatcher/Reconciler 与取消补发 |
| [app/work_orders/reanalysis.py](../app/work_orders/reanalysis.py) | 显式重新分析：新 generation/Run 绑定既有不可变上下文 |
| [app/work_orders/session_view.py](../app/work_orders/session_view.py) | 通过 Agent 服务读取绑定 Session 的消息与 Run，不跨服务读表 |
| [queue.py](../app/work_orders/queue.py)、[worker.py](../app/work_orders/worker.py) | 行锁领取、数据库时间、租约令牌、取消与接管 |
| [handlers.py](../app/work_orders/handlers.py) | `ContextHandler.prepare()` 与 `PreparedContext.persist()` 扩展点；后者只在短事务持久化 |
| [contracts.py](../app/agent_gateway/contracts.py) | 网关 `AnalysisRequest/Receipt/Snapshot` 契约；PR4 Outbox 与 PR5 服务已复用 |
| [app/db/models.py](../app/db/models.py)、[alembic/versions](../alembic/versions) | 现有表与迁移；新增功能需增量迁移，保留旧数据 |
| [k8sAgentUI/src](../k8sAgentUI/src) | `App.vue` 保持 Chat/工单组件挂载；`WorkOrders.vue` 增加上下文页签与交接状态 |
| [tests](../tests) | API、真实 PostgreSQL 队列竞争/恢复、迁移、网关契约与 PR4 采集测试 |
| [k8sAgent.py](../k8sAgent.py)、[local_mcp_server.py](../local_mcp_server.py) | 旧 Chat Demo，仅保留参考；新 Chat 已改用远程 MCP + Prometheus，RAG 待接入 |

旧 Chat 当前使用 `MemorySaver` 和本地 stdio MCP；启动代码仍会用 `npx ...@latest` 拉起 Kubernetes MCP。本地 MCP 把 Kubernetes 客户端初始化与 Chroma/RAG 放在同一进程，知识检索会受 kubeconfig 初始化影响。它们不是新架构已经完成的只读远程适配层，不能原样导入 Worker。Chat 服务的内存上下文和 UI 的 localStorage 历史都不等于 PR5 的数据库 Session/Checkpoint。

## 5. 启动、配置和验证

运行入口相互独立：

```powershell
# 仓库根目录；先按 README 安装依赖、准备 PostgreSQL 与 .env
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 38889

# 独立 Agent 服务、后台分析 Runner 与控制面 Dispatcher（PR5，三个进程）
python -m app.agent_service
python -m app.agent_service.runner
python -m app.agent_gateway.dispatch

# 另一个终端（可选，仅旧 Demo 参考；工作台默认已不使用）
python k8sAgent.py

# 第三个终端
cd k8sAgentUI
npm ci
npm run dev
```

- UI 默认 `5173`，工单 API `38889`，Agent 服务（含 Chat）`38900`；旧 Chat `38888` 仅保留参考。端口不是常驻服务保证，先检查是否已有进程；需要时按 README 启动，不依赖上一位 Agent 留下的后台进程。
- FastAPI/Alembic 读取根目录 `.env`，进程环境变量优先；不要用模板覆盖已有 `.env`，不要把凭据写入交接文档或提交。
- [根配置模板](../.env.example) 提供 `DATABASE_URL`、`APP_ENV`、`DAGGER_WEBHOOK_SECRET`、`CORS_ORIGINS`、`WORKER_*`、PR4 的 `CONTEXT_*` 与 PR5 的 `AGENT_SERVICE_*`。
- [前端模板](../k8sAgentUI/.env.example) 提供 `CONTROL_API_TARGET`、`CHAT_API_TARGET`、`VITE_CONTROL_API_BASE`、`VITE_CHAT_API_BASE`；通常通过开发代理或部署反向代理访问服务。
- PR4 采集只依赖 `CONTEXT_MCP_URL`、`CONTEXT_PROMETHEUS_URL`、`CONTEXT_CLUSTER_ID`、`CONTEXT_ALLOWED_NAMESPACES`；其余为超时与输出上限，均有默认值。
- Agent 服务开发环境为 conda `k8sAgentSystem`（Python 3.12，含 langgraph/langchain/checkpointer/psycopg）；`D:\Anaconda\envs\k8sAgentSystem\python.exe`。当前 base 3.12 环境没有 langgraph，不能用它跑图。
- `AGENT_SERVICE_ENGINE` 可选 `mock` / `langgraph`；`langgraph` 默认配 `recorded` 模型（不调用模型、结果 `simulated`）。设置 `AGENT_SERVICE_INTERNAL_TOKEN` 后内部接口要求 `X-Internal-Service-Token`。

最近已完成的验证：

| 日期/阶段 | 结果与范围 |
| --- | --- |
| 2026-10-20 PR3 | 真实 PostgreSQL 全量 57 passed；未提供测试连接时 28 passed / 29 skipped；既有 Starlette/httpx 弃用提示不影响断言 |
| 2026-10-20 PR3 | 工作台操作、分页、409/404/断网、恢复与 390×844 布局；Chat 使用 HTTP 测试替身，未调用真实模型/MCP |
| 2026-10-21 Chat 改版 | 前端构建、桌面/手机/默认窗口、消息/配置/草稿/导出、HTML 净化及 Enter/IME 检查通过；同样未调用真实模型/MCP，未实际保存 PDF |
| 2026-10-21 文档同步 | 核对代码入口、Git 基线、迁移文件与文档链接；未重新执行上述代码验收 |
| 2026-10-21 PR4 | 真实 MCP/Prometheus 只读联调通过；事件→`CONTEXT_READY` 端到端成功（context v1 complete、41 Pod、6 组指标、121 点）；真实 PostgreSQL 9 项 PR4 测试通过；全量 89 passed；前端构建通过（JS 340.61 kB） |
| 2026-10-21 PR5（进行中） | 内部协议与运行租约；Outbox → Dispatcher → 38900 → Runner → Reconciler 跨进程联调：`DIAGNOSED`、Outbox `CONFIRMED`、13 项证据引用；显式重新分析第二轮（generation 2）→ 再次 `DIAGNOSED`，旧结果保留；真实 PostgreSQL 28 项 PR5 测试（含 2 项崩溃窗口）；全量 144 passed；headless Chrome 浏览器验收与真实服务取消演练通过；LangGraph(recorded) + Checkpointer 真实图端到端 `DIAGNOSED`；模型输出有界修复、证据引用校验与 `prompt_version` 记录；Chat `/api/chat` 兼容层与并发串行测试通过；真实模型验收通过（诊断 11.4s、5 条只读草案、真实端到端 generation 3 在 20.6s 内 `DIAGNOSED`）；Chat 接入远程 MCP（Deployment 表 4.2s）并拒绝越权 namespace；全量 180 passed |

常用复验命令：

```powershell
python -m pytest -q
# 需要验证 PostgreSQL 并发/迁移时，在环境中设置 TEST_DATABASE_URL 后再执行；
# 使用 postgresql+asyncpg 连接，账号需能创建/删除测试专用 schema。
python -m app.context.smoke --namespace social-network --kind Deployment --name compose-post-service
python -m app.worker --once
python -m app.agent_service            # 38900 内部 API
python -m app.agent_service.runner     # 后台分析 Runner
python -m app.agent_gateway.dispatch   # Outbox Dispatcher + Reconciler
cd k8sAgentUI
npm run build
```

PostgreSQL 测试使用随机 `pr1_test_*` / `pr2_test_*` / `pr4_test_*` / `pr5_test_*` schema，不以 SQLite 替代行锁/并发验收。`tests/workbench_server.py` 是可选浏览器验收服务，在 `38890` 创建隔离 `pr3_ui_*` schema 和合成工单，Chat 是明确标识的 HTTP 测试替身；正常退出清理 schema。它不能代替真实 Agent/集群端到端验收。

## 6. 下一步：完成 PR5

PR4 已完成只读采集与交接意图落库：`CONTEXT_READY` 可达，Outbox 为 `PENDING`。PR5 已完成独立服务基础：内部协议可持久接收 Run、每工单唯一 Session、每 Session 串行运行租约、Runner 可回收、跨进程联调成功；当前引擎是 mock 确定性实现，结果标记 `simulated` 且不产生命令草案。

PR5 已完成服务基础、内部协议、运行租约、Dispatcher/Reconciler、`DIAGNOSING` 与结果导入、工单分析结果页签。PR5 剩余工作：

1. LangGraph 图与 PostgreSQL Checkpointer 已接入（`k8sAgentSystem` 环境，Python 3.12）；默认 `recorded` 模型只验证链路，不能当作诊断。
2. 真实模型验收：把 `AGENT_MODEL_NAME`/`AGENT_MODEL_BASE_URL`/`AGENT_MODEL_API_KEY`（或 `DEEPSEEK_*`）写入 `.env`，设置 `AGENT_SERVICE_MODEL=openai`，再验收结构化诊断与草案质量。
3. 普通 Chat 迁移到该服务并保持 `/api/chat` 兼容；Session 追问与历史输入展示。
4. 更多竞争/崩溃注入组合（提交确认前后、导入前后、取消与迟到结果并发）。

外部依赖交接清单：

| 项目 | 现状 | 阶段 |
| --- | --- | --- |
| 只读 Kubernetes MCP | 已接入并验证：`http://192.168.3.221:32337/mcp`，Streamable HTTP，13 个只读工具，7 个准入，无认证/TLS | PR4 完成，PR5 复用 |
| 测试范围与 RBAC | 已确认 `social-network` 白名单；MCP 身份为 `kubernetes-mcp-server`，Secret 被拒绝，但可读 `kube-system`，准入由控制面强制 | PR4 完成 |
| Prometheus | 已接入并验证：`http://192.168.3.221:30090`，2.54.1，30s 采集，1 天保留 | PR4 完成 |
| 日志/Trace | Pod 日志经 MCP 可用；集中日志与 Trace 未接入，上下文以 `missing` 标注 | PR5 按来源接入 |
| DAGGER | 事件入口复用 PR1；真实 DAGGER 投递与验签尚未联调 | 剩余联调项 |
| 模型与知识库 | 仍缺：模型服务地址/模型名/凭据、现有 Chroma/RAG 数据来源 | PR5 剩余前置 |
| Agent 服务 | 运行位置已定为本地独立进程 `127.0.0.1:38900`；生产部署位置与内网地址待定 | PR5 剩余 |

PR5 停在只读分析与命令草案，无需提前部署执行 MCP、validator、沙箱或修复写权限。

## 7. 可以直接转交的上下文

> 请先阅读 `docs/agent-handoff.md`、总体设计和实现计划，再根据我的新请求继续。当前本地 `dev` 已包含 PR1–PR4 与 PR5 的只读闭环（以 `git log` 最新提交为准）；请重新检查 Git 状态。上下文 Worker 只做只读预填充，诊断为独立 KubernetesAgent 服务、每工单一个 Session；Outbox 由 Dispatcher 提交、Reconciler 导入，`DIAGNOSED` 已可达，但当前是 mock 引擎、未调用模型，也不产生命令草案。不要把 Demo、mock 结果或旧 Chat 的内存状态当作已完成的自愈链路。
