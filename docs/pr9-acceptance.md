# PR9 实现与验收

日期：2026-10-31。本地 dev 已提交 `8df5805`，尚未部署或启用业务环境。PR10 后续工作区进展见 [受控执行](pr10-execution.md)，下文记录 PR9 当轮验收边界。

## 实现

新增 app/approvals、审批 API/界面、迁移 `20261030_0012` 和运行账号 grants。申请及事件只追加，状态为受限投影；授权绑定方案摘要、精确目标、指定成功报告、策略、健康判据、补偿及期限。审批人必须有 approver 权限，允许同一人申请与审批。

批准前在数据库事务外读取目标 UID/resourceVersion，再短事务复核控制版本、身份、范围、报告和绑定；失败或过期无法授权。拒绝、撤回、撤销、取消、控制切换和验证失效关闭旧资格。重放请求不复活已撤销批准。等待审批不持有 Worker 租约或常驻 Agent Run。

approval_required 自动验证后由独立审批 Reconciler 申请审批；auto_validate 保持原停止点。审批通过保持 PENDING_APPROVAL，执行始终关闭。补偿默认无授权；部署明确允许时可封存一次有限恢复副本数授权，PR9 不实施补偿。

界面集成工单与会话，支持 `#/approvals/{order_id}` 独立审阅链接和纯 approver 读取。历史原始报告保留，不修改历史能力说明。审批绑定和报告可展开审阅。

## 验证证据

- 默认回归：441 passed、163 deselected；运行时尚未加入 opt-in 浏览器测试文件。
- 真实 PostgreSQL：32 passed、1 deselected，覆盖审批生命周期、并发批准/拒绝、远端观察期间取消、不可变历史、PR7 角色及受限运行账号；隔离随机 schema 自动清理。排除旧 PR6A 升级场景，本轮未复跑该项。
- 真实 LAN：2 passed，scale/restart 经真实 mTLS sandbox、集群 dry-run、只读 MCP 复核，申请并批准到 APPROVED。目标 metadata/spec 前后相同，工单仅到 PENDING_APPROVAL。
- 浏览器：独立本地 Chrome、测试账号及隔离 SQLite/显式测试 adapter，完成登录、申请、批准、刷新恢复和撤销。此项验证 UI，不作为真实服务器隔离或 PostgreSQL 并发证据。
- 前端生产构建及 git diff --check 通过。日志在未提交的 dist/pr9-*-tests.log；不包含连接密码或私钥。

## 部署与恢复

1. 先完成 PR8 验收记录中的业务环境迁移/授权和配置，再备份业务库并用迁移账号升级至 `20261030_0012`。
2. 以 schema owner 执行 deploy/pr9-runtime-grants.sql，变量 schema_name/runtime_role 沿用 PR7；运行账号无审批历史修改权限。启动检查会拒绝缺表、危险权限或缺失保护触发器。
3. APPROVAL_POLICY_FILE 留空使用自审批允许、补偿关闭的默认策略。可选严格 JSON 字段：schema_version=1、policy_version、require_distinct_approver=false、allow_restore_replicas=false。不要改 PR8 动作策略来配置审批。
4. 同步重启 API/Worker，并启动 `python -m app.approvals.reconciler`。该进程每两秒短事务调度/检查；重启不丢失决定。没有扫描器时资格查询仍即时判定过期。
5. 配置/身份更新需所有进程一致重启。当前是单账户部署；启用不同审批人策略会阻止自审批，并不凭空提供多账户认证。
6. 正式浏览器、真实事件/模型生成候选链路的业务环境复验另行安排。本轮真实候选是手写验收候选，不代表诊断质量验收。无生产写入、无 PR10 执行器或 PR11 健康闭环。

报告窗口仍受原事实 15 分钟上限限制。批准不会锁住集群对象，PR10 必须在写前再次实时核验并使用原子前置条件。设计详见 [PR9 设计](pr9-approval-design.md)。
