# PR11 服务器协同（2026-11-02）

已读取 `tools/pr11-server-preflight.json`，报告时间为 2026-11-02 03:30:58 UTC。报告是当时的只读快照，不证明后续状态不变。

## 核对结果

- Kubernetes 服务端 v1.30.1，客户端 v1.30.14。此前文档的实际集群 v1.30.14 说法须以此服务器报告修正；CEL 使用 1.30 系列 schema 的本地结果仍不能代替实际准入检查。
- `pr10-test-web` UID 为 `907688c9-33fb-4563-9a7b-a66c2948261a`，4 个副本全部可用；`pr10-executor` 为 0，仍使用 PR10 镜像。
- 启动锁 binding 为 Deny；scope/字段策略均存在，报告中的 typeChecking 无告警。字段规则仍只允许扩容/重启，未安装 PR11 的有限缩容策略。未测试本次真实拒绝。
- `monitoring/k8s` Prometheus 的 ServiceMonitor/namespace/rule 选择器均为空对象，可接收本次新增监控对象。业务指标和 scrape 查询为空。
- executor 网络策略当前只允许 API、PostgreSQL 和 DNS；未增加指标端点通路。HTTP NodePort 30090 存在，可信 HTTPS 接入尚未完成。

## 下一步：接入实测探针

HTTPS 实测：用户提供 `F:/BUFFER/ca.crt` 后，显式 CA 信任下 `https://192.168.3.221:9446/api/v1/query` 通过证书链和 IP SAN 校验，四条查询均成功；默认 CA 信任拒绝该测试证书，管理路由返回 404，未允许的 URL 参数返回 502。证据 `dist/pr11-https-check.json`、`dist/pr11-https-negative-check.json`。仅证明开发机到宿主机的通路；executor Pod 出口与挂载尚未验证。

更新后的 `deploy/pr11-metrics/alerts.yaml` 新增显式 0/1 原告警记录及覆盖请求、桶、心跳、抓取、up、告警记录时间的源年龄记录。要求唯一探针、完整计数/桶、窗口至少 3 个样本、至少 20 次请求以及有效错误率/延迟；缺失不输出健康零值。原恶化告警改为读取同一显式信号。表达式在 HTTPS 实际查询 API 解析成功，原告警计算当前为 0；年龄记录因原告警 recording rule 尚未部署而为空，尚未声称其数值验证通过。需要用户重新 apply 更新后的 YAML 后验证两条记录。证据 `dist/pr11-health-rule-expression-check.json`。

已准备 `deploy/pr11-metrics/health-policy.json`，包含两项合成业务条件、600 秒预算及 300 秒健康窗口；其中 CA 路径是未来 Linux executor 的 `/etc/pr11/metrics-ca.crt`，文件尚未挂载，策略尚未启用，不可直接用于 Windows 的本地 CA 路径。部署时需投影公有 CA 并同步 guard/受限角色/隔离数据库、网络和 Worker。当前仍未部署 PR11 executor、未开启写入或运行补偿演练。

告警已由用户安装。规则 API 确认 `PR11SyntheticProbeUnhealthy` 和 `PR11SyntheticProbeDataUnavailable` 均已加载，health=ok、state=inactive，无 lastError。证据：`dist/pr11-installed-alerts-20261102.json`。尚未注入故障，不把 inactive 当成触发/恢复验收。

下一步使用 `tools/pr11_metrics_https.py` 在 192.168.3.221 宿主机运行 `python3 pr11_metrics_https.py prepare`，再运行 `python3 pr11_metrics_https.py serve` 并保持终端。需要 Python 3 与 openssl。prepare 在 `~/.k8sagent/pr11-metrics-tls/` 创建独立测试 CA（30 天）和包含该 IP SAN 的服务端叶证书（14 天），目录和私钥限制访问，已有目录拒绝覆盖。serve 仅在 192.168.3.221:9446 提供 HTTPS GET `/api/v1/query`，固定转发既有 Prometheus，只允许 query/time/timeout 参数并限制上游超时/响应大小；无写 API、无环境代理和重定向。它是隔离临时验收入口，前台退出即停止，长期托管、访问身份和防火墙规则仍需另验收。不得重用到生产。

用户仅返回公有 `ca.crt` 供本会话校验服务端；不得上传 ca.key/server.key。采集器新增部署端可选绝对路径 `prometheus_ca_file`，使用该 CA 验证链和主机名，不关闭 TLS 验证，不继承环境代理/CA 设置；缺文件或错误 CA 拒绝。尚未修改 executor 网络策略或安装该入口，Pod 内实际通路待测。

该 CA 增量验证：采集器/工作流专项 34 passed（`dist/pr11-ca-regression-20261102.log`）；新增真实回环 HTTPS 的 CA 接受/错误 CA 拒绝测试后，采集器专项 17 passed（`dist/pr11-ca-tls-20261102.log`）。首轮新测试夹具使用响应时间而非请求指定求值时间，触发未来时间拒绝，已改为遵守 Prometheus time 参数；未放宽采集器时间校验。查询桥的固定上游、强制超时、参数允许列表和管理路由拒绝本地检查通过，真实服务器端 TLS 尚待用户启动后验证。未重跑默认全集。

后续进展：用户执行发现脚本，确认 `monitoring/prometheus-k8s` 对本 namespace 的 services/endpoints/pods 九项 get/list/watch 权限全部缺失；Role/Binding 已由用户安装。等待发现重试后，Prometheus active target 为 up、lastError 为空。最近 60 秒实测约 117.33 次请求（Prometheus increase 外推值）、错误率 0、p95 约 0.03 秒；60 秒有 4 个采样点，探针完成时间年龄约 4.48 秒，抓取年龄约 3.90 秒。证据：`dist/pr11-probe-after-rbac-20261102.json`。这是合成探测采集通路通过，不是 PR11 执行后 300 秒健康确认。

已准备 `deploy/pr11-metrics/alerts.yaml`：业务恶化与缺数据/低流量/过期分别报警。两条表达式通过当前真实 Prometheus 查询 API 解析和求值，均未返回触发表达式序列；仅证明当前表达式可用，规则尚未安装，未测试 pending/firing、通知或故障注入。证据：`dist/pr11-probe-alert-expression-check-20261102.json`。用户将 YAML 复制到服务器后执行 `kubectl apply --dry-run=server -f alerts.yaml`，通过后 `kubectl apply -f alerts.yaml`。规则不代替 PR11 所需的精确健康策略、可信 HTTPS、原告警显式状态和覆盖所有必需源的新鲜度契约，这些继续待办。空 ALERTS 不算恢复。

用户已回报安装成功，目标 spec 未变、executor 保持停止。随后开发机查询确认探针可用副本为 1、目标为 4、executor 为 0；但 up/全部探针指标为空。Prometheus 实际配置已含 `serviceMonitor/k8sagentsystem/pr11-health-probe/0`，activeTargets 中无该目标。证据：`dist/pr11-probe-metrics-20261102.json`、`dist/pr11-probe-discovery-20261102.json`。不能将 rollout 成功等同于采集成功。下一步使用 `tools/pr11_scrape_discovery.py --grant-discovery` 检查端点与 Prometheus SA；仅在发现权限确实缺失时补命名空间级 services/endpoints/pods 的 get/list/watch Role/Binding，不授 Secret 或任何写权限，不动 executor/启动锁。若权限已齐全则不修改，交回输出继续定位。

协同包 `dist/pr11-metrics-server.zip` 包含 `deploy/pr11-metrics/` 的三个文件。将包上传服务器并解压，在解压目录执行：

```bash
python3 pr11-metrics/install.py
```

需要已有 kubectl 管理权限和 Python 3；若节点无法获取固定摘要的 Python 镜像，返回 rollout 错误和 Pod describe 输出，不换成浮动 tag。安装器先核对目标 UID、4 副本、executor 停止和启动锁，再做 server dry-run。安装只新增/更新 `pr11-health-probe` 的 ConfigMap、Deployment、Service、ServiceMonitor 和 NetworkPolicy；不修改目标 nginx、旧准入保护、executor、数据库或既有 Prometheus 配置。检查不锁定外部管理员的后续修改，仍需独占验收窗口。

探针每次完成后等待 0.5 秒，向原测试 Service 发出真实 HTTP 请求，超时 3 秒，记录成功/失败请求计数、耗时 histogram 和最后完成时间。指标前缀 `pr11_probe_`，明确为合成探测，不冒充应用内埋点。NetworkPolicy 仅允许 DNS、原测试 Pod 的 8080 及 monitoring 到 metrics 8000；CNI 执行情况和采集成功仍需实测。

安装完成后返回终端输出；等待至少 90 秒后检查已有 Prometheus 中的 `pr11_probe_requests_total` 和 `up{namespace="k8sagentsystem",service="pr11-health-probe"}`，由本会话继续核对。计数器初始化为零不表示健康，必须有真实流量增长、源数据新鲜且达到观察窗口。该探针只验证合成请求链路，不证明扩容能修复故障，也不代替真实事件/模型诊断验收。

本地已用真实回环 HTTP 200/503 检查成功/错误计数、histogram 和 metrics endpoint，解析了全部四个 YAML 对象。尚未在服务器安装、未通过集群 schema/server dry-run，未增加告警规则和 HTTPS。下一阶段在实际采集可用后配置有明确缺数语义的原告警/新鲜度规则、可信 HTTPS、PR11 executor 及隔离数据库，再执行健康与补偿矩阵。

停止流量可只执行 `kubectl -n k8sagentsystem scale deployment/pr11-health-probe --replicas=0`，保留报告与采集历史。不操作原测试 Deployment 的副本。
