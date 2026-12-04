# PR8 代码收尾与真实远程接入验收

更新：2026-10-30，Asia/Shanghai。本页替代早期交接中“远程 adapter 尚未实现”的当前状态描述；早期验收记录保留其历史含义。

## 交付结论

控制面两个 HTTPS/mTLS adapter、Worker 配置、错误处理和 UI 重试语义已完成。真实采集 → 登录/CSRF/范围鉴权 API → PostgreSQL 校验任务 → 服务器沙箱 → 人工启动集群 dry-run → `DRY_RUN_PASSED`，已对扩容、固定注解滚动重启分别实测通过，Deployment metadata/spec 前后完全不变。

两例使用隔离随机 PostgreSQL schema、新鲜真实集群上下文及人工编写的验收候选，不代表真实故障或模型诊断验收。测试 schema 结束后自动清理，远端验证账本保留正常幂等记录。没有变更业务 schema、`.env`、既有进程、服务器部署或集群准入，没有实际修复。

正式业务库仍是 `20261024_0010`，所有者连接确认校验表尚不存在。正式工作台还需部署配置、迁移/授权、加载新代码，并完成浏览器交互复验，才能声明 PR8 在业务环境启用。

## 实现及恢复语义

- `app/validation/remote.py`：固定管理员配置的 HTTPS stage URL，独立 CA/client cert/key，主机名校验和 TLS >=1.2；忽略环境代理、不跟随重定向、不自动网络重试。每个 adapter 并发 1，总期限包含排队/握手/响应读取。
- 请求/响应各最大 64 KiB。拒绝重复 JSON key、NaN、错类型、缺失检查、错 ID/attempt/stage/binding hash，以及未知能力/工具/镜像。沙箱成功还须明确 `cleanup_confirmed=true`。Worker 脱敏后追加写入报告。
- `app/validation/config.py` / `worker.py`：CLI 加载 `.env`/环境变量，环境变量优先。默认 HTTP/Worker/lease=60/70/100 秒，强制预算顺序和余量。未配置服务保持不可用；错误配置拒绝启动。API 的 `configured` 只表示有配置，不表示实时健康或 Worker 在线，不暴露端点或凭据路径。
- UI/API 的 `can_retry` 区分网络恢复与重新验证。传输/超时/服务不可用可复用原 validation ID、封存 binding 恢复结果；远端失败、缓存过期、中断、协议错绑定等须撤回后新建任务。新任务仍受原事实 15 分钟时效限制，过期后须重新采集/生成候选。
- 崩溃恢复仍复用任务 ID/binding。validator 成功缓存仅 60 秒，100 秒租约恢复时可能已失效；此时要求新任务，不延长缓存或重新 PATCH。失败/中断的同 ID 不重跑。

## 正式启用步骤（本轮未执行）

1. 统一控制面/Agent/Worker 的动作策略。当前默认策略继承两个诊断 namespace，摘要与远端单 namespace 不同；配置匹配当前 validator 的 `deploy/pr8-operation-policy.json`，并重新生成旧候选。勿通过放宽远端规则凑摘要。
2. 用业务库所有者迁移至 `20261027_0011`，执行 `deploy/pr8-runtime-grants.sql`。服务继续使用受限运行账号；按 PR7 部署方式提供迁移凭据。
3. 设置以下配置，分别使用已交付的客户端材料：

```dotenv
OPERATION_POLICY_FILE=deploy/pr8-operation-policy.json
VALIDATION_CLUSTER_ID=cluster-192-168-3-221
VALIDATION_ALLOWED_NAMESPACES=k8sagentsystem
VALIDATION_SANDBOX_URL=https://192.168.3.221:9443/v1/sandbox/validate
VALIDATION_SANDBOX_CERT_DIR=C:/Users/25189/.k8sagent/pr8-sandbox
VALIDATION_DRY_RUN_URL=https://192.168.3.221:30444/v1/dry-run/validate
VALIDATION_DRY_RUN_CERT_DIR=C:/Users/25189/.k8sagent/pr8-validator
VALIDATION_HTTP_TIMEOUT_SECONDS=60
VALIDATION_WORKER_TIMEOUT_SECONDS=70
VALIDATION_LEASE_SECONDS=100
```

4. 加载新控制面/Agent 代码，独立运行 `python -m app.validation.worker`（`--once` 至多一个阶段）。初期只运行一个验证 Worker，避免远端串行服务无限排队。
5. 正式工作台刷新上下文/生成新候选，人工选择 → 沙箱报告 → 显式 dry-run → 报告，再验证唯一候选自动门控/接管。浏览器实机交互本轮未验收，前端生产构建已通过。

## 本轮验证

使用 `D:/Anaconda/envs/k8sAgentSystem/python.exe`（Python 3.12.15）；base 环境缺少 langgraph，不用于全项目回归。

- 非 PostgreSQL 全集：`422 passed, 143 deselected`，109.38s。含真实回环 mTLS、过期客户端证书、错 CA、超时/取消、协议与大小/绑定检查及既有业务回归。
- 最终配置/重试增量：`8 passed, 22 deselected`，3.98s，验证同 ID/同 binding 网络恢复。
- PostgreSQL 验证/动作专项：`23 passed`，139.36s；随机 schema 迁移、Alembic check、不可变保护、竞争/租约、人工/自动门控、API/鉴权及 mTLS 失败再提交。
- 受限运行账号/追加审计专项：`2 passed, 11 deselected`，14.27s；运行角色可追加但不能修改审计，所有者身份被运行检查拒绝。
- 真实 LAN：`tests/test_validation_live.py`，`2 passed`，24.51s；扩容/重启分别经真实沙箱/validator 达到 `DRY_RUN_PASSED`，目标未变。
- `npm run build`、`git diff --check` 通过。上述为分批验证，未重跑全部 PostgreSQL 回归。

默认测试不会运行 LAN 专项。手动复验时，仅在当前进程提供 `TEST_DATABASE_URL`（可创建/清理随机 schema 的测试连接）和 `PR8_LIVE_VALIDATION=1`，运行：

```powershell
& D:/Anaconda/envs/k8sAgentSystem/python.exe -m pytest -q tests/test_validation_live.py
```

该测试只在进程内选择配套策略和端点，不写 `.env`。测试对象固定 `k8sagentsystem/pr8-test-web`，正式能力仍支持该 namespace 内符合规则的 Deployment，不按此名称限制。仅远端持有 dry-run 身份；控制面持有 mTLS 客户端材料。

外部运维待办沿用旧交接：证书续期/热加载、Windows 严格无证书告警、非 LAN 阻断及 Pod/节点恢复。沙箱和客户端证书须分别续期，validator 服务端 timer 不管理它们。审批、执行及效果确认属 PR9–PR11。
