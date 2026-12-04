# PR8 控制面实现与外部接入契约

2026-10-30 收尾更新：[两个 mTLS adapter、Worker 与真实隔离工单验收已完成](pr8-code-acceptance-20261030.md)。CLI 已接入远程配置；远端失败/中断需撤回后新建验证，网络错误可复用任务恢复结果。正式迁移/授权、配置部署和浏览器验证尚待执行；以下“尚无远程配置”等为历史记录。

2026-10-30 后续开发首读 [PR8 新会话交接](pr8-handoff-20261030.md)。服务参数和外部验收已齐，下一项实现远程 HTTPS adapter 与 Worker CLI 配置，尤其对齐超时/租约、validator 60 秒缓存及中断/失败不重跑语义，再核对数据库部署并完成真实工单/UI。当前仍未接通，PR8 不标记完成；下文没有远程配置的说明描述当前代码，早期未部署外部服务的说明为历史记录。

2026-10-30 Windows 固定入口就绪：validator 客户端证书/公开 CA 已交付；实际 TLS 1.3/1.2 带证书访问返回 HTTP 400，本机新版探针得到 VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED。严格无证书告警检查在 Windows 只观察到 EOF/reset，仍不确定；其保留为可选严格探针，不影响带证书连通性结果，也未放宽服务端认证。下一步实现远程 adapter、Worker 超时/租约和真实任务/UI 联调。

2026-10-30 固定入口外部准备更新：用户确认 https://192.168.3.221:30444 的清单部署与服务器直连完整验收成功。本机已准备 ACL 受限的 validator 专用证书目录，待安全交付 ca.crt/client.crt/client.key 后运行 endpoint-smoke.py 验证 Windows LAN mTLS；不向控制面交付 Kubernetes Token 或管理员 kubeconfig。远程 adapter/Worker/UI 仍未接通。

2026-10-30 用户确认独立 validator 的测试账本/子进程持久恢复验收成功。固定 LAN 入口及 Windows mTLS 连通性探针已准备，30444 端口/namespace 网络策略预检已通过，尚待部署。此阶段仍未实现远程 adapter，未接通 Worker/UI，详见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 凭据进度：用户确认同 Pod 投影 Token 实际轮换认证，以及服务端证书检查/当前 Secret 发布与每日续期 timer 启用。实际叶证书重签热加载和 validator 持久恢复待验收，控制面远程 adapter/Worker 状态不变。详见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 外部环境更新：独立 validator 已在 master 部署、PVC Bound，用户确认专用 Token API 认证/基线以及 VALIDATOR_HTTPS_SMOKE_ALL_PASSED，真实 scale/restart dry-run、幂等、异常/越界拒绝、目标未变化和 mTLS 认证均通过。Token 实际轮换、证书续期与持久恢复仍待验收；控制面远程 adapter 尚未实现，默认 Worker 仍为 UnavailableAdapter，不能将外部服务验收当作任务/UI 已接通。详见 [独立 validator](pr8-independent-validator.md)。下文未构建部署等为历史记录。

2026-10-29 外部环境进度：服务器沙箱已通过本机、LAN 与崩溃恢复验收；集群身份/RBAC/正式准入已获用户确认 ADMISSION_SMOKE_ALL_PASSED，包含合法 dry-run、实际写入和越界拒绝及目标未变化。临时锁 Binding 已移除。独立 validator 已本地实现固定校验、实时事实/准入核查、mTLS、持久幂等及集群内 projected SA Token/证书续期部署工具，见 [独立 validator](pr8-independent-validator.md)，尚未构建部署或签发其凭据。控制面远程 adapter 尚未实现，默认 Worker 仍为 UnavailableAdapter；下文 2026-10-27 记录为控制面交付时的历史状态，不能将环境验收当作任务/UI 端到端接通。详见 [集群侧准备](pr8-cluster-preparation.md)。

日期：2026-10-27。当前交付为控制面代码，尚未部署到业务环境；Linux 沙箱、HTTPS 调用通道、集群 validator 与准入策略由后续环境联调补齐，不能据此认定 PR8 整体验收完成。

## 本轮实现

- `validation_requests` 持久化选定候选与不可变输入绑定，`validation_reports` 追加保存各次结果；迁移 head 为 `20261027_0011`。绑定含计划 ID/版本/哈希、分析代次、上下文版本/哈希、目标 UID/resourceVersion、静态策略/能力版本、预期差异及规范 API 请求。
- 原先返回 501 的提交入口改为受身份、工单范围和版本检查保护的持久任务入口。提交时重新执行静态检查、检查上下文时效、在途分析和已有选择；独立候选不会被合并执行。
- 校验 Worker 独立运行，使用工作订单锁、租约令牌及 attempt 防止重复领取和旧结果落库，外部调用在事务外执行，超时早于租约到期。崩溃后以相同绑定重试；外部适配器必须支持幂等。过期绑定停止，旧报告保留。
- 人工提交只启动沙箱；通过后停在 `SANDBOX_PASSED`，需单独启动 dry-run。操作员可以把工单模式调整为 `auto_validate`，唯一合格变更候选自动提交并推进；多个合格候选等待人工选择。接管后不自动启动下一阶段，已经开始的阶段可以完成。
- 验证失败或外部能力不可用时保留 `PLAN_READY` / `SANDBOX_PASSED`，任务分别记为 `FAILED` / `BLOCKED`。不会伪造通过，也不会自动进入审批或执行。恢复外部能力后由人工重试。
- 撤回清除任务执行资格并使旧结果失去推进资格，保留历史报告，工单回到 `PLAN_READY`。生成新版和刷新上下文前必须撤回绑定。撤回后自动调度器不会立即重新提交同一个计划；可人工重新提交或生成新版。
- 工单详情和处理会话新增候选选择、任务状态、重试、撤回、报告展示。通过只证明所报告的校验结果，不保证 Pod 调度、滚动健康或容量预留。

当前 `auto_validate` 通过已认证操作员的工单控制接口启用。系统/来源策略和事件请求仍只接受原有 `manual_only`、`auto_triage`，不因升级自动提升事件的自动化权限。

验证范围单独配置：`VALIDATION_ALLOWED_NAMESPACES` 默认仅 `k8sagentsystem`，与诊断 namespace 列表取交集；空值拒绝全部验证。`VALIDATION_CLUSTER_ID` 空值继承 `CONTEXT_CLUSTER_ID`。因此 `social-network` 可诊断并不意味着可提交其变更验证。提交与阶段领取/结果导入都会复核范围，真实 validator 的独立凭据与准入还需进一步限定同样范围。

## 数据库与启动

本轮未自动迁移现有业务库，也未改动 `.env` 或重启用户进程。实际启用时：

1. 用迁移账号执行 `python -m alembic upgrade head`。
2. 用数据库所有者执行 `deploy/pr8-runtime-grants.sql`，传入现有 `schema_name` 和 `runtime_role`。不能使用所有者身份运行服务。重新执行 PR7 grants 时也会保留 PR8 报告保护。
3. 同步重启控制面、Agent 及相关后台进程。独立启动 `python -m app.validation.worker`；`--once` 处理至多一个阶段后退出。

默认 Worker 的两个适配器都是 `UnavailableAdapter`。在未接入外部实现时，它会生成 `sandbox_not_configured` 或 `dry_run_not_configured` 报告，并停止该任务，不会反复自动重试。未运行 Worker 时任务留在 `QUEUED`。

报告和请求绑定有 PostgreSQL 触发器保护，运行账号对报告只允许 SELECT/INSERT，对请求不可 DELETE/TRUNCATE/修改触发器。应用启动检查覆盖这些权限。报告有效期不得超出原始事实快照的 15 分钟窗口；后续应结合真实外部耗时调整策略，不能通过延长旧报告时间绕过重新采集。

## API

所有路径均在 `/api/v1/work-orders/{order_id}` 下，复用 PR7 角色、范围授权和 CSRF 机制。

| 方法与路径 | 请求 |
| --- | --- |
| `POST /plans/{plan_id}/validate` | `request_id` UUID、`plan_version`、`plan_hash`、`control_revision`、`reason`；202 返回任务 ID/状态/阶段 |
| `GET /validations` | 最近 50 个任务与不可变报告；标记有效期、外部适配器默认未配置、执行关闭 |
| `POST /validations/{id}/start` | `request_id` UUID、`control_revision`、`reason`；开始等待的 dry-run，或重试失败/阻塞阶段 |
| `POST /validations/{id}/withdraw` | 同上；撤回并增加工单控制版本，阻止迟到结果推进 |

重复提交复用同一个 `request_id`，不同输入复用该键会被拒绝。阶段启动重试复用上一次启动键；开始新阶段使用新键。前端请求未确认时保留原输入重试。API 不提供外部调用方直接提交“通过”的入口。

## 后续适配器接入

接入点为 `app.validation.contracts.ValidationAdapter.validate(ValidationInput) -> StageResult`，通过 `ValidationWorker(..., sandbox=..., dry_run=...)` 注入。当前没有启用远程配置或任意 URL 加载插件的通道，CLI 保持默认不可用；两个服务的固定入口和凭据目录现已明确，按新交接文档实现受信固定配置与受认证 HTTPS 客户端。

`ValidationInput` 含 validation ID、attempt、stage、binding。`binding_hash` 封存全量规范任务，外部结果必须原样返回 ID、attempt、stage 和该哈希；API 的任意展示命令不能被当作 shell 执行。

`StageResult` 的结果为 `passed`、`failed` 或 `unavailable`，带能力版本、工具版本、镜像摘要（沙箱必需）、受限错误码、布尔检查和证据。结构化结果最大 64 KiB，错误异常不直接透传，证据落库前脱敏。通过报告不得带错误码，必须包含全部必需检查，字符串 `"true"` 不能代替布尔值。详见 `SANDBOX_CHECKS`、`DRY_RUN_CHECKS`；这些断言只能由受控适配器根据真实验证产生，不能由模型或未认证远端声明。

扩容、重启请求由 `app.validation.operations.dry_run_request` 纯函数生成：固定 PATCH 到 Deployment 主资源，`dryRun=All`、`fieldValidation=Strict`、merge-patch、固定 UID/resourceVersion。扩容只修改副本数；重启只修改固定 `kubectl.kubernetes.io/restartedAt` 注解，时间在首次任务提交时封存，重试不重新生成。适配器必须复核实时事实、允许差异和保护策略；当前仅构造请求，不调用 API。

后续接入必须完成：独立调用身份、认证与防重放、幂等、固定调用方和请求上限；沙箱禁网/资源隔离/无凭据；validator 专属 RBAC 与 dry-run-only 准入；真实 dry-run 成功及同身份实际写入/越界/禁用字段被拒绝；目标资源前后不变的证据。现有诊断 MCP 保持只读。审批与实际修复继续留给 PR9/PR10。

## 验证范围

新增测试覆盖幂等、人工阶段门控、缺失适配器、错误/超大/超时报告、撤回、取消、版本替换限制、租约恢复、自动接管/恢复、多候选选择和过期。PostgreSQL 测试在独立随机 schema 中运行迁移、模型一致性检查、行锁竞争及报告/绑定不可变检查；测试 schema 在结束时清理。

通过适配器是显式注入的测试替身，不是 Linux 沙箱或真实 Kubernetes 验收。前端已完成构建，真实浏览器交互验收与外部服务联调仍待后续。

本轮验证记录：

- 最终本地新增用例：`tests/test_validation.py` **18 passed**。
- PostgreSQL 专项：初次补齐权限/接口兼容后 **18 passed**（含当时 16 项 PR8 数据库场景、PR7 运行角色与 PR6A 会话用例）；最终范围限制、讨论衔接、人工/自动流程及不可变性另做 **5 passed**。迁移重复执行与 `alembic check` 通过。
- 完整回归实际执行结果为 **343 passed / 3 failed**，耗时约 18 分钟。失败项为旧 501 占位断言、旧 Worker 处理超时测试、优雅退出成功分支。旧接口断言改为验证缺少请求体返回 422；两项 Worker 测试的租约/期限/退出预算调整为可覆盖真实 LAN 数据库往返，保留原有通过与拒绝断言，不改生产 Worker 行为。三项分别复验通过；优雅退出的取消分支也通过。
- `npm run build`、Python 编译及 `git diff --check` 通过。最终增量后未再次重跑整个测试集，不能将上述分批结果表述为一次全量全绿。
