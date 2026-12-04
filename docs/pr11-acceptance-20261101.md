# PR11 验收记录（2026-11-01）

后续进展以 [2026-11-03 自主验收记录](pr11-acceptance-20261103.md) 为准；以下为11月1日历史批次，不覆盖后续实测。

状态：验收进行中，尚未整体验收通过。范围为当前 PR11 工作区增量，基线 `82911ea`；README 不修改。实际集群写入仅限既定隔离目标 `k8sagentsystem/pr10-test-web`，生产写入不启用。

## 本轮执行与证据

| 项目 | 本轮结果 | 证据 |
| --- | --- | --- |
| 默认回归（排除 postgres 标记） | 首轮 506 passed、1 failed、2 skipped、183 deselected，210.63 秒；失败见下 | `dist/pr11-acceptance-20261101-default.log` |
| 默认回归独立复验（排除 postgres 标记） | 507 passed、2 skipped、183 deselected，190.87 秒 | `dist/pr11-acceptance-20261101-default-recheck.log` |
| 真实 PostgreSQL：PR11 与 PR10 执行专项 | 18 passed，183.86 秒；使用随机隔离 schema，不迁移业务 schema | `dist/pr11-acceptance-20261101-postgres.log` |
| 前端生产构建 | 通过 | `dist/pr11-acceptance-20261101-frontend.log` |
| Kubernetes 1.30 本地 CEL | 53 场景 × 2 模式，106 次通过；非集群 Admission 实测 | `dist/pr11-acceptance-20261101-cel.log` |
| Prometheus 开发机访问 | HTTP readiness 正常；应用业务指标仍未接入 | `dist/pr11-acceptance-20261101-local-preflight.json` |
| 真实只读上下文采集 | `pr10-test-web` 采集成功，completeness=complete；仅证明上下文通路，不证明健康或模型诊断 | `dist/pr11-acceptance-20261101-context.log` |
| 服务器访问 | 现有 SSH 密钥认证失败，用户选择在服务器执行协同脚本 | 本轮 SSH BatchMode 检查 |

首轮默认回归失败为 `test_real_mtls_gate_bound_report_and_server_leaf_hot_reload`：无客户端证书的探针未收到明确 `certificate-required` TLS alert，按既有规则记为不确定而失败，没有把 EOF 当作认证拒绝。两个真实 TLS 测试随后独立复跑均通过（2 passed，17.00 秒，`dist/pr11-acceptance-20261101-tls-recheck.log`），默认全集独立复验也通过。未修改认证要求或放宽断言；首轮不确定失败保留为探针稳定性观察项，未确认其根因，不以复跑覆盖首轮记录。

## 服务器协同第一步

2026-11-02 后续：合成探针部署与发现 RBAC 补齐已由用户执行，真实 Prometheus target up，已取得 60 秒流量/错误率/延迟/新鲜度数据。合成采集通路通过，健康/缺数告警 YAML 已准备并通过真实 API 表达式求值，等待服务器安装；HTTPS、受控健康契约、PR11 executor 与真实执行/补偿验收仍未完成。详见下方服务器协同记录。

2026-11-02 已收到报告，第一步完成。报告结论及下一份指标接入包见 [服务器协同记录](pr11-server-handoff-20261102.md)。当前待用户在服务器安装独立实测探针，再验证实际采集；尚未完成 HTTPS、PR11 executor 部署或真实补偿演练。

将仓库中的 `tools/pr11_server_preflight.py` 复制到有现有 kubeconfig 和 kubectl 管理权限的服务器，在其所在目录执行：

```bash
python3 pr11_server_preflight.py --output pr11-server-preflight.json
```

将输出 JSON 交回本验收会话。脚本仅 GET Kubernetes/Prometheus，既不读取 Secret，也不执行 exec/apply/patch/scale 或数据库操作。报告用于确定 Prometheus Operator 的采集/规则选择器、现有镜像、准入保护、Service 和网络策略。仅从服务器宿主机可访问指标不证明 executor Pod 可访问。

## 真实验收门槛

以下各项必须分别记录实际输入、工单/执行/审批标识、逐次采样、实际目标变化和最终账本，不用默认回归或手写候选替代：

1. 接入真实测试流量、请求量/错误率/延迟指标、原告警及源数据新鲜度；建立可信 HTTPS 入口与精确网络放行，实测唯一序列和缺数据拒绝。
2. 在启动锁下部署 PR11 executor、迁移隔离 schema、补受限 grants，并实测永久准入允许/拒绝；核对 API、Worker 与 executor 版本一致。
3. 真实事件 → 模型诊断 → 候选 → 沙箱/dry-run → 人工审批 → 执行 → 至少 300 秒持续健康 → RESOLVED/释放互斥。
4. 恶化触发一次授权补偿、补偿失败、响应丢失不重发；回滚后的业务健康独立记录，锁保留。
5. 缺数据、低流量、告警未恢复、外部修改、授权过期、Worker/executor 重启、验证和补偿期间取消；核对无意外重写和正确升级人工。
6. 可信人工读取/释放与审计、真实浏览器展示、控制面与 Agent/Checkpoint 一致备份恢复。
7. 收尾恢复启动锁、停止验收 Worker/executor，保留证据与账本，复核隔离目标状态。

在服务器前置报告返回、真实指标接入和以上演练完成前，集群真实验收保持待办，不宣布 PR11 通过。
