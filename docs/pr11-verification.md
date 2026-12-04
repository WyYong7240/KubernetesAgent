> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

# PR11 实现、部署与验收边界

日期：2026-10-31。PR10 基线 `82911ea`；本轮工作区增量，尚未提交/部署。README 不修改。业务写入继续关闭。本文件记录代码能力，真实试点完成情况须以验收证据为准，不能由测试替身推断。

## 当前链路

正向 executor 在写前读取部署端 `VERIFICATION_POLICY_FILE` 的精确目标配置，合并已审批的业务条件；配置不能降低动作最低要求或忽略批准的资源健康条件。采集真实 Kubernetes/Prometheus 基线并写入 APPLIED 事件的健康契约；成功响应额外保存 spec 摘要和 generation。未配置目标时保持 PR10 兼容，后续健康 Worker 将该工单升级人工，不补造基线。

独立 `python -m app.verification.worker [--once]` 从 APPLIED/VERIFYING 创建唯一 `verification_runs`。Worker 仅通过原有专用 mTLS 通道向 `/v1/verify` 发送 execution_id 和租约令牌。executor 负责实际采集、验证和记账。调用方不能提供 URL、查询、健康结论、逆向请求或授权。诊断 Agent 不获得证书、写身份或此路由。

每次只领取一次有期限的工作；慢采集不占数据库事务。调度时间、观察起点、截止时间和租约持久化，重启后继续；迟到回调/旧令牌不能覆盖新代次。远端长期不可用最终升级人工。健康基线、逐次采样、结论和补偿意图/结果都追加进现有 execution_events，并关联 execution_id/approval_id/work_order_id。verification_runs 的绑定不可修改，补偿次数不可回退；迁移 head `20261031_0014`。

2026-11-03 实机中断验收修复：SUBMITTING 的恢复投递窗口从不可变 COMPENSATION_SUBMITTING 事件时间计算（180秒），不沿用已结束的健康观察期限。已有租约到期后只投递只读核对；窗口耗尽或意图缺失时按补偿结果未知转人工并保留互斥。该分支不会再 PATCH。进度和历史失败见 [第四阶段验收](pr11-stage4-acceptance.md)。

健康要求：目标 UID/generation/spec 一致，控制器已观察最新 generation，目标副本就绪且可用，重启需全部新副本滚动完成；保留已审批的资源条件。持续健康至少 300 秒，业务指标和原告警也需达标。查询必须返回唯一序列；空、多序列、非有限数、缺数据、无流量、过期源、采样间断及未来时间均不能判成功。Prometheus 查询采样时间与源数据新鲜度分别检查；所有业务与流量查询必须按声明的同一窗口配置。没有数据时不可用 `or vector(0)` 伪造恢复。

只有健康确认才 RESOLVED 并自动释放目标互斥。持续失败/超时如无有效补偿资格则 ESCALATED，保留互斥。失败重启直接人工处理，不提供伪回滚。

## 补偿与人工恢复

仅已批准 `restore_pre_execution_replicas` 的 APPLIED 扩容可补偿，且授权策略仍允许、审批/报告和身份仍有效、原 UID 与执行后完整 spec/generation 一致、仍在原截止时间内。最多一次。使用原审批封存副本数，不创建第二个正向 ExecutionRun；verification_runs.execution_id 是唯一关联，补偿在原账本中独立记录。

逆向 validator 位于 `server/pr8_validator/recovery.py`，运行在受保护 mTLS executor 内，读取真实目标及 namespace/HPA/PDB/Quota/LimitRange；匹配 PDB 需允许对应副本减少，存在资源配额或 LimitRange 时保守拒绝。先使用相同 API 身份执行真实逆向 dry-run，核对返回与前后事实，再持久 SUBMITTING 意图，最终在工单/任务锁下复查授权并以当前 UID/RV 发出一次 8 秒 PATCH。不开放通用缩容 CommandSpec。

提交后崩溃/响应丢失绝不重新 PATCH；缺持久成功响应不能从副本数相同推断成功。恢复只读观察后升级人工，保留互斥。补偿成功进入 ROLLBACK_OBSERVING，再观察健康；最终 ROLLED_BACK 与业务健康分别记录，业务仍异常/未知时明确要求人工跟进。回到旧副本数不保证原故障消失，ROLLED_BACK 保留互斥待人工核对。

可信 operator 可先读取当前目标，再提供匹配的 UID/RV、控制版本、处置说明和证据引用释放互斥。API 会重新实时读取目标并拒绝观察变化、未结束的验证、在途执行及开发身份；释放只记录人工处置，不将工单改成 RESOLVED，也不重写历史。新目标可能在读取后继续变化，人工释放不宣称锁住外部集群；下一次执行仍必须重新校验并使用原子前置条件。

## 隔离部署步骤

1. 暂停 API 写任务/相关 Worker，保持 PR10 bootstrap lock。备份控制面数据库与 Agent/Checkpoint，再由迁移账号升级 `20261031_0014`。运行身份不得作为迁移账号。
2. 在原 PR7–PR10 grants 基础上，由 schema owner 对控制面角色和独立 executor 角色分别运行 `deploy/pr11-runtime-grants.sql`。启动检查现在要求 PR11 表/保护触发器以及不可变列无 UPDATE 权限。旧角色未补 grants 时应拒绝启动。
3. 将 `deploy/pr11-executor/20-scope.yaml` 和 `25-deployment-fields.yaml` 作为一套 guard 清单投影到 executor 的 `guard_directory`，并安装对应准入对象。沿用 PR10 精确测试目标和身份，scope/RBAC/网络边界不扩展。PR11 字段策略新增最多减少 5 个副本且最终不少于 1 的边界；确切旧副本数和关联授权由受控 executor 校验。必须在启动锁下完成类型检查和字段拒绝实测，不能仅凭 YAML 存在启用。
4. 更新 executor 镜像，仍使用原 PR10 构建/网络/PKI流程。部署端投影真实服务健康 JSON，并将 `VERIFICATION_POLICY_FILE` 指向其绝对路径；格式见 `deploy/pr11-executor/health-policy.example.json`。此示例含占位 origin 和需部署的 recording rules，不能直接用于判定实际业务。当前测试 nginx 没有这些业务指标，必须先接入受控流量/指标/告警，不能替换为常量成功。
5. Prometheus 必须使用可信 HTTPS origin/系统信任 CA，无重定向或环境代理。NetworkPolicy 仅增加该精确指标端点，验收未授权目标仍不可达。`source_age_seconds` recording rule 必须涵盖所有必需业务指标与原告警规则的实际源数据年龄，不能仅返回查询执行时间。错误率/延迟/requests 的查询窗口与 `metric_window_seconds` 完全一致，所有查询各返回一条序列。原告警需明确输出 0/1；缺序列表示未知。若审批增加业务条件但配置没有对应查询或窗口不匹配，写前拒绝，重新准备配置/候选。
6. 同步 API、executor 与 Worker 代码、策略及身份配置。启用仍仅限原先显式白名单的隔离目标；启动 execution 与 verification 两个独立 Worker。先以人工模式审批（需要补偿时在申请时显式选择），核对基线、执行结果、健康采样和 UI。生产开关保持 false，有限自动执行不随本阶段开放。
7. 必须完成真实场景：正常恢复、业务恶化补偿、补偿失败、缺数据、原告警未恢复、低流量、外部修改、授权过期、补偿响应丢失、Worker/executor 重启、验证/补偿阶段取消。完成真实事件和模型诊断全链路，不能以手写候选替代诊断质量验收。
8. 验收结束恢复启动锁、停用测试 executor/Worker，保留原始账本与证据；是否恢复测试副本应依已批准的补偿或明确人工运维操作决定，不清理已有执行历史。

## 运行与备份恢复

`GET /api/v1/runtime-metrics` 要求可信角色授权，按当前身份工单范围返回各状态数量/最老记录年龄、上下文/分析 Outbox/Agent Run/执行/验证积压与过期租约、待审批数量、待导入结果延迟。失败/超时可从对应状态/过期租约观测；这是当前数据库 gauge，非 Prometheus counter 或历史累计速率。

控制面 PostgreSQL 的工单、上下文、候选、验证、审批、执行和健康账本必须一致备份/恢复，禁止单独回滚 execution_runs 或 verification_runs。Agent 会话/Run/消息存储与 LangGraph Checkpoint 是独立恢复对象：保留同一备份时点/关联标识，不以恢复旧 Checkpoint 作为重新执行写动作的依据。

恢复演练顺序：保持集群启动锁及写开关关闭→停止调度→将数据库备份恢复到独立 schema/数据库→补全受限 grants/触发器并运行 Alembic check→核对请求、审批、执行/补偿意图和实际 Kubernetes 审计→验证只读恢复。任何未取得持久成功响应的 SUBMITTING 都按未知处理，不重新 PATCH；UNKNOWN/ESCALATED 保留互斥待人工。确认事实一致后才显式决定重启哪些 Worker。恢复演练本轮尚未实际进行。

## 验收记录

2026-11-02 隔离 HTTPS 接入增量：部署拥有的服务策略可配置 `prometheus_ca_file` 为 executor 内的绝对 CA 文件路径；采集器显式构建验证上下文，保留链/主机名校验，缺失或不可信 CA 拒绝。不设置时沿用 httpx 默认 CA 信任。`trust_env=False` 不继承环境 CA 或代理配置，不能仅设置 SSL_CERT_FILE 代替本字段。临时服务器查询桥接与证书协同步骤见 [服务器记录](pr11-server-handoff-20261102.md)。

最终结果在 [PR11 实施计划](pr11-implementation-plan.md) 汇总。默认测试和替身工作流不证明真实 Kubernetes/Prometheus 接入或业务修复。真实试点、数据库备份恢复及浏览器实机演练未完成前，PR11 不标整体验收通过。
