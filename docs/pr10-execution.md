# PR10 受控执行：实现与启用

日期：2026-10-31。PR9 基线为本地提交 `8df5805`。PR10 实现及隔离集群写入验收已完成，已本地提交（本记录随 PR10 提交），尚未部署业务环境。生产开关保持关闭；验收结束后恢复集群启动锁并将测试 executor 缩为 0 副本。PR11 核心链路已在工作区实现，真实健康与补偿试点尚未验收，见 [PR11 实施计划](pr11-implementation-plan.md)。

## 范围与行为

仅开放注册的 Deployment 扩容与滚动重启，命名空间固定为 `k8sagentsystem`，实际目标名称另列白名单。部署清单进一步固定为可丢弃的 `pr10-test-web`，不复用已有 PR8 测试对象，不扩大 `social-network` 的只读范围。生产写入继续关闭，PR11 健康验证和补偿尚未实现。

人工模式需 operator 显式启动执行；审批通过不替代执行启动。`automatic + approval_required` 在有效的人类审批后由执行 Worker 持久排队。`auto_validate` 和 `auto_triage` 不自动执行。现有 approver 自审批规则保持有效；开发身份不能发起真实执行。

`execution_runs` 保存不可变授权/请求、幂等键和受限状态投影；`execution_events` 追加记录每次领取、提交意图、API 结果和对账。工单、执行事件和审计同事务提交，执行任务本身就是数据库持久队列，不依赖内存消息。单个审批最多产生一个 ExecutionRun。目标名称及 UID 两个唯一在途约束跨工单生效；目标删除重建不能利用名称复用绕过互斥。

执行顺序：`QUEUED → PRECHECK → SUBMITTING → APPLIED`。APPLIED 只令工单到 `VERIFYING`；没有健康结论，不进入 `RESOLVED`。提交前明确拒绝进入 REJECTED；无法确定写入效果进入 UNKNOWN，之后只读对账。重启的 restartedAt 在 PR8 封存，执行和恢复不会重新生成。

## 写入边界与恢复

独立 mTLS executor 只接受 execution_id/lease_token，不接受命令、URL、调用者提供的绑定或安全事实。它以独立的 Kubernetes ServiceAccount 和受限 PostgreSQL 运行角色读取封存授权。诊断 Agent 不获得该服务路由、客户端证书或集群写入 Token。mTLS CA 应专用于执行 Worker，不得复用 sandbox/validator 的客户端 CA。

执行前在事务外读取目标、namespace 接入标记、HPA/PDB、Quota/LimitRange，复用注册动作的确定性校验，复核准入策略和绑定。随后在短事务中重新检查审批、策略、身份版本、范围、报告期限、控制版本及执行阶段租约，持久记录 SUBMITTING 意图。实际 merge PATCH 沿用已批准的 body，携带原 UID/resourceVersion，只移除 dryRun 查询项。冲突停止，不放宽 resourceVersion，也不补写展示命令或审计注解。

最终写入门在工单/执行记录锁下再次复核，并只发出一次有 **8 秒总期限** 的 API 请求。此处有意让取消/撤销与提交门串行，锁不覆盖前面的慢速事实采集、审批等待或健康窗口。取消先提交则不写；写入先通过提交门则取消不能声称撤销已有副作用。数据库断连或事务提交失败时，先前 SUBMITTING 意图仍在，恢复后只对账。

API 成功响应及前后精简快照入账后才确认 APPLIED。响应丢失或落库失败时，读取目标的 UID/RV/摘要作为观察证据；副本数相同、唯一重启标记相同都不足以在缺少持久响应时断言由本次请求产生，因此保守升级人工，不重发 PATCH。对账服务不可达有有限领取预算。未知结果、已应用及升级人工均保留目标互斥；本阶段没有自动解锁或补偿入口，需后续有证据的人工处置/PR11 恢复流程。

提交前取消可到 CANCELED；提交后或效果未知取消到 ESCALATED，并保留实际写入和证据。API 返回明确 401/403/404/409/422 时记 REJECTED；其他传输错误、5xx、无效响应或异常均作 UNKNOWN。

## 代码入口

- `app/execution/`：记录、资格、持久调度、独立执行核心和 mTLS 客户端。
- `app/api/executions.py`：GET 工单 executions；POST 工单 approvals/{id}/execute；幂等提交、控制版本和授权摘要必须一致。
- `server/pr10_executor/service.py`：独立串行 mTLS 服务、严格入参、投影凭据逐请求读取。
- `alembic/versions/20261031_0013_executions.py`：迁移、目标互斥、账本和绑定不可变触发器；有执行历史时拒绝 downgrade。
- `deploy/pr10-runtime-grants.sql`：运行角色只能更新执行状态列，不能修改绑定/历史或删表记录。
- `ExecutionPanel.vue`：工单和会话中的启动条件、执行时间线、停止原因及证据。审批页显示已用于执行的授权，不能再次使用。

## 启用步骤（隔离环境已执行；业务环境待办）

1. 完成 PR8/PR9 业务环境迁移、授权和配置。备份业务库，以迁移账号升级到 `20261031_0013`，schema owner 执行 `deploy/pr10-runtime-grants.sql`。API、Worker、Agent 的启动保护均要求最新迁移和受限运行身份；不要给运行角色表所有权。
2. 在隔离测试环境准备 `pr10-test-web`。可参考 `deploy/pr8-test-workload.yaml`，所有名称/selector/PDB 换为 pr10-test-web，镜像选择已验证摘要。不对现有测试或业务 Deployment 做清理/缩容。
3. 构建 `deploy/pr10-executor/Dockerfile`，显式提供获准的 Python 3.12 基础镜像摘要，记录产物摘要。镜像不包含证书、数据库密码、Token、kubeconfig。
4. 先安装 `10-bootstrap-lock.yaml` 保持 executor 所有变更被拒；再安装 `20-scope.yaml`、`25-deployment-fields.yaml`、只读 RBAC 与 `40-identity-write.yaml`。核对两项策略的 CEL 类型检查无告警、binding 为 Deny；真实拒绝越 namespace、Secret、pods/exec、镜像/其他字段和非允许目标。Kubernetes 1.30 字段清单来自 PR8，升级 Kubernetes 前必须重新审查。
5. 建立独立执行 PKI。Secret `pr10-executor-tls` 保存 tls.crt/tls.key/client-ca.crt；Worker 使用 ca.crt/client.crt/client.key。CA 私钥留运维侧，保持续期及叶证书热加载演练。此服务每次连接重新读取叶证书。
6. ConfigMap `pr10-executor-config` 保存 config.example.json 和与控制面完全一致的动作 policy.json。新建不继承表所有者权限的独立 executor LOGIN 角色，schema owner 仅执行 `deploy/pr10-executor-grants.sql` 授予其所需读取、事件追加及状态列更新权限；不套用更广的 PR7 应用账号 grants。Secret `pr10-executor-db` 的 url 键使用该角色、持久业务/隔离测试库的 asyncpg URL，不能使用迁移账号。执行账本存于该 PostgreSQL，备份恢复时必须与审批/工单一致，禁止只回滚执行状态。
7. Secret `pr10-control-config` 配置 executor 所需的可信环境：`AUTH_MODE=local`、AUTH_USER_ID/AUTH_PASSWORD_HASH/AUTH_ROLES/AUTH_CLUSTER_ID/AUTH_ALLOWED_NAMESPACES、CONTEXT_CLUSTER_ID/CONTEXT_ALLOWED_NAMESPACES、EXECUTION_CLUSTER_ID，以及动作/审批策略文件路径。**人类身份、密码哈希及权限配置必须与控制面完全一致**，否则审批身份版本校验会拒绝；不得在模型工具或日志中暴露这些值。若使用非默认审批策略，额外投影对应文件并设置 APPROVAL_POLICY_FILE。
8. 用 prepare.py 指定 image@sha256、API Server 与 PostgreSQL 的精确宿主 CIDR，输出运行清单。NetworkPolicy 只放行 LAN mTLS、指定 API/数据库和集群 DNS；核对 CNI 实际执行，不能把 YAML 存在当作网络验收。Service 默认 ClusterIP；Windows Worker 可经已授权的安全隧道访问，不默认新增公网/NodePort。
9. 配置 API 和执行 Worker 的 EXECUTION_TEST_ENABLED=true、EXECUTION_CLUSTER_ID、EXECUTION_ALLOWED_NAMESPACES=k8sagentsystem、EXECUTION_ALLOWED_TARGETS=pr10-test-web；Worker 增加固定 EXECUTION_URL（https，路径 /v1/execute）和 EXECUTION_CERT_DIR。模型、事件和前端都不能设置这些开关。生产部署保留 false。
10. 策略/身份/网络真实拒绝检查通过后，移除 bootstrap **binding**（保留 policy 便于重新锁定），启动 `python -m app.execution.worker`。先以人工模式走新上下文→新候选→沙箱→dry-run→审批→执行；测试扩容和重启、断连/崩溃及取消。已有报告期限最多 15 分钟，不能延长旧授权供联调用。

## 本轮验证与待办

验证环境为 `D:/Anaconda/envs/k8sAgentSystem/python.exe`：

- 默认回归最终批次：**463 passed、178 skipped**，150.30 秒，日志 `dist/pr10-final-default-tests.log`。此后补充 SIGTERM 排空及真实验收脚本，最终执行专项 **19 passed、1 skipped**，25.65 秒，日志 `dist/pr10-final-execution-tests.log`。不同批次不合并为一次全量结果。
- 执行/传输与共享 validator 回归：**74 passed**，46.40 秒，包含真实回环 mTLS、固定 scale/restart、重复投递、响应丢失、结果落库失败、旧 fencing token、取消/撤销、漂移、HPA 与自动阶段门控。
- 最终执行 API/Worker 增量复验：执行/传输专项 **19 passed**，29.08 秒。
- 真实 PostgreSQL：**13 passed、12 deselected**，520.05 秒；另批上一版本升级/目标名称互斥 **2 passed、12 deselected**，53.85 秒。均在随机 schema 迁移，含 Alembic check、并发 Worker、慢速事实观察期间取消、不可变账本及 PR7 受限运行角色。日志 `dist/pr10-pg-tests.log`、`dist/pr10-pg-upgrade-mutex.log`。测试租约使用数据库时钟，不假定客户端与服务端时钟完全一致。
- CEL：Kubernetes 1.30 声明下 50 个用例、两种执行模式，**100 次本地表达式检查通过**。覆盖真实写入允许、精确目标及字段拒绝；不替代集群 Admission 实测。运行 `python tests/cluster_cel/verify_execution.py`，日志 `dist/pr10-cel-tests.log`。
- 独立 executor 最小数据库角色：另批 **1 passed、14 deselected**，32.94 秒。只用 `pr10-executor-grants.sql` 可完成执行/记账，同时拒绝修改审批、修改绑定、删除历史和读取 auth_sessions；日志 `dist/pr10-pg-executor-role.log`。INSERT 审计的 RETURNING 时间戳需要 created_at 列读取权限，已加入该最小授权脚本。
- 浏览器：本机独立 Chrome 会话完成登录、执行原因、显式启动、QUEUED/PRECHECK/SUBMITTING/APPLIED 时间线、VERIFYING 停止及刷新后恢复；使用文件型隔离 SQLite、测试账号与 fake API。截图 `dist/pr10-execution-browser.png`，测试服务和浏览器会话已关闭。初轮测试夹具字段不完整/内存 SQLite 并发连接问题已修正，不能把这些 UI 夹具结果当作真实并发或集群证明。
- 前端生产构建通过。默认测试不触碰真实集群；fake API 不能证明集群 RBAC/Admission/网络隔离。未进行业务环境迁移、生产启用或健康修复验收。

## 真实集群验收与结束状态

用户提供已授权的账号后，SSH/sudo 接入恢复。实际 Kubernetes 为 **v1.30.14**。以下均只涉及独立的 `k8sagentsystem/pr10-test-web`，未修改 PR8 对象、业务库 schema、业务写入配置或 `social-network` 权限。

基础镜像固定为 `docker.io/library/python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159`；最终 executor 为 `docker.io/library/pr10-executor@sha256:dcdc32fd44ae415417ac6d1a2fb70b91ca17f450a220e2b891a30b3beff87e2c`。镜像只加载到 master，验收运行清单固定该节点且 `imagePullPolicy: Never`。新建容器实测发现 SQLAlchemy 异步安装依赖缺失，已将项目依赖改为 `sqlalchemy[asyncio]`；另补 PID 1 的 SIGTERM 排空，收尾实测见下。

两项准入策略 `status.typeChecking` 均无告警，binding 为 Deny。先验证启动锁拒绝正确目标的 dry-run，再移除锁 binding 并等待准入缓存收敛；正确扩容 dry-run 允许，镜像、额外 metadata 标签和 paused 字段修改被永久字段策略拒绝。Secret 读取、其他命名空间、PR8 目标修改及 pods/exec 被 RBAC 拒绝。没有把启动锁尚未传播时的拒绝误记为永久字段策略通过。

网络实测：executor Pod 到指定 API 6443、数据库 5432 可连接，到 `1.1.1.1:443` 超时受阻；同命名空间的独立非 LAN 测试 Pod 无法连接 executor Pod IP:9445，随后已删除该探针 Pod。Windows 经 SSH/回环 port-forward 带专用客户端证书联通；无客户端证书在 TLS 1.2 握手收到明确的 `SSLV3_ALERT_HANDSHAKE_FAILURE`，没有把 EOF 当作证明。没有新增 NodePort。

真实链路使用持久隔离 PostgreSQL schema、最小 executor LOGIN 角色、真实 MCP 上下文、沙箱、dry-run、精确审批、Worker 和独立 mTLS executor。候选由验收脚本手工编写，不宣称进行了模型诊断或 PR11 健康修复。

| 场景 | 实测结果 | 日志 |
| --- | --- | --- |
| 扩容 | 2→3 副本，QUEUED/PRECHECK/SUBMITTING/APPLIED，工单 VERIFYING；幂等提交及再次调度无重写 | `dist/pr10-live-scale.log`：1 passed，16.86 秒 |
| 滚动重启及提交后取消 | 固定 restartedAt 应用，保持 3 副本；先 APPLIED/VERIFYING，再取消到 ESCALATED，保留写入证据和互斥 | `dist/pr10-live-restart-cancel-after.log`：1 passed，19.92 秒 |
| 提交前取消 | QUEUED→CANCELED，工单 CANCELED，目标 spec 未变 | `dist/pr10-live-cancel-before.log`：1 passed，29.08 秒 |
| 成功写入后丢弃响应 | 真实扩容 3→4，UNKNOWN→RECONCILING→ESCALATED；新 Worker 仅 GET，不补写 | `dist/pr10-live-response-loss.log`：1 passed，25.20 秒 |

响应丢失由独立验收进程在真实 PATCH 返回后抛出异常注入，入口为 `tests/live_execution_response_loss.py`，显式要求 `PR10_FAULT_INJECTION=response_lost`；生产 entrypoint 不包含此开关。远端计数为 `ACCEPTANCE_SUCCESSFUL_PATCH_RESPONSES_DISCARDED 1`。恢复时仅在测试 schema 将租约置为过期，没有修改封存授权或请求。

各独立验收会话保留原账本，不通过清空历史或释放 APPLIED 互斥来复用审批。前两会话分别使用 schema `pr10_live_6f4fcfa60d384edc8ef56075ccc79110`、`pr10_live_0ebec93be7154bce97cff6063d7a0127`；取消前及响应丢失使用 `pr10_live_2346496923c34cdca7f28742e6271b79`。executor 的操作员配置通过可选 `database_schema` 固定该隔离会话的 search_path；未设置时遵循数据库账号的默认 schema。摘要为 `dist/<schema>-evidence.json`。不同测试 schema 属于独立控制面验收会话，不代表生产目标互斥可以跨数据库或被自动释放。

复验入口 `tests/test_execution_live.py` 默认跳过；需显式 `PR10_LIVE_EXECUTION=1`，操作员预先准备上述隔离数据库及 `~/.k8sagent/pr10-acceptance/` 下的 `state.json`（schema/role）、`control.env`（隔离可信身份）和 ca.crt/client.crt/client.key，确保与远端配置一致，再建立本机 19445 的授权隧道。`PR10_LIVE_ACTION=scale|restart`，`PR10_LIVE_SCENARIO=normal|cancel_before|cancel_after|response_lost`。响应丢失场景只能连接上述故障进程。私钥、密码和数据库 URL 始终留在工作区外的受限目录/Secret。

结束时恢复 `pr10-executor-bootstrap-lock` binding，将 executor 缩为 0 副本；Pod 删除实测耗时 1 秒，故障注入子进程随容器退出。再次真实 dry-run 确认 `PR10_BOOTSTRAP_LOCK` 拒绝。关闭 port-forward 和 SSH 隧道；保留测试 Deployment 的 4 副本及账本供核对。不自动补偿，也不改变业务环境的 `EXECUTION_TEST_ENABLED=false`。正式业务部署、证书运维接入及 PR11 仍是后续工作。
