> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

> 2026-11-04：第四阶段真实集群异常矩阵 **17/17 通过，逐项收尾通过**。最终核对执行器0、启动锁Deny、目标4/4，临时故障策略撤回。恢复期限缺陷已修复并实机复验；历史失败保留。详见 [第四阶段验收记录](pr11-stage4-acceptance.md)。第五阶段真实事件/模型诊断、负向界面/人工处置及一致备份恢复尚未验收，PR11 不标整体验收完成。

# PR11 服务器自主验收记录（2026-11-03）

状态：基础通路、准入、mTLS、正常执行与持续健康链路已通过，**PR11 尚未整体验收通过**。用户授权直接 SSH 操作既有隔离环境；账号密码不写入仓库。README 未修改，未提交或推送代码。

| 项目 | 实际结果 | 证据 |
| --- | --- | --- |
| 镜像导入故障 | 确认源码目录 0700 使 UID 65534 无法读取；构建时修正公有源码/配置权限，非 root import/CA 检查通过 | `dist/pr11-permission-fix-build.log` |
| 最新镜像 Pod 预检 | 数据库受限身份、TLS、Kubernetes GET、HTTPS collector 全通过；保留原隔离数据库 | `dist/pr11-runtime-refresh-portable-passed-20261103.json` |
| 永久准入 | 12 项真实服务端 dry-run 通过；有界扩/缩容与重启允许，零副本、超预算、镜像/元数据/策略变更拒绝；锁恢复后请求拒绝 | `dist/pr11-live-admission-20261103.json` |
| mTLS 门禁 | 5 项通过：无证书、错误客户端 CA、错误服务端 CA 明确拒绝，正确客户端两个接口任意命令载荷均 400 | `dist/pr11-live-mtls-20261103.json` |
| 正常执行及健康 | 真实上下文、沙箱、dry-run、精确审批、受限 API 角色、持久 Worker、mTLS executor，目标4→5；12次采样后 RESOLVED/COMPLETE/healthy、互斥释放、补偿0；1 passed，361.55秒 | `dist/pr11-live-normal-20261103.json`、同名 `.log` |
| 浏览器 | 使用 browser-act 查看真实 PostgreSQL 账本、刷新后状态保持；修正 COMPLETE 后仍显示等待验证的问题；前端生产构建通过 | `dist/pr11-real-health-browser-20261103.png`、同名 `.md` |
| 回归 | 项目 conda 环境 collector/refresh 23 passed；verification/workflow 32 passed；新增 opt-in live 测试收集通过 | 本轮终端输出 |
| 收尾 | bootstrap Deny、executor 0、目标4/4；无运行中的 executor 身份 Pod；仅保留此前失败诊断 Pod | `dist/pr11-final-state-20261103.json` |

最新镜像为 `docker.io/library/pr11-executor@sha256:f956d083f6bc941f95a46ff2b6f83df39579e29f2515203e0dc6186657a2a7e6`。准入与负向 mTLS 测试发生在先前修正版 `4998703c...1f6c1` 上；其后仅增加健康契约 POSIX CA 路径的跨平台解析，最新镜像完成真实正常执行与健康采集。mTLS 负向检查使用独立 localhost port-forward，不代表 Worker Pod 网络验收；正常批次的 Windows Worker 经 SSH 安全隧道实际投递成功。

本轮另修复 Windows Worker 无法解析封存契约中 Linux `/etc/pr11/metrics-ca.crt` 绝对路径的问题，保持路径原样与相对路径拒绝。证书负向 fixture 在 base 环境可能抛原始 `SSLCertVerificationError`，现在接受该明确证书失败或 httpx 包装错误，并核对 `CERTIFICATE_VERIFY_FAILED`；不把 EOF/普通连接失败作为信任拒绝证明。

正常批次 schema `pr11_live_d3823b4e4454421f8d0cbcdb6fe98329`，工单 `e649777a-c339-4730-bbbc-3c7ae90338cf`，执行 `50d1e058-ffd3-41e9-b891-5011bd2550a9`。采样时间为北京时间19:13:45至19:19:32；最初 rollout 未就绪及尚未覆盖执行后完整指标窗口的数据未被用来提前判定成功，随后满足真实连续健康窗口。成功后由独立 operator 收尾将副本5恢复4，带 UID/RV/完整 spec 前置条件，**这不是自动补偿**。清理证据 `dist/pr11-live-normal-cleanup-20261103.json`，原账本与采样保留。

本轮候选手工编写，指标来自访问既有 nginx 的真实客户端合成探针。它验证了执行/健康机制，不能证明模型诊断质量、扩容修复业务故障，或完成真实业务试点。浏览器只连接回环隔离 API，使用 viewer 身份，并额外阻止操作 POST；测试后浏览器会话与临时 API/Vite 服务均关闭。

剩余验收工作：

1. 真实恶化触发一次授权补偿，补偿失败及响应丢失不重发；回滚后健康与人工释放独立记录。
2. 缺数据、低流量、原告警未恢复、目标漂移、过期、重启、验证/补偿期间取消的真实环境矩阵；既有替身测试不替代这些证据。
3. 真实事件与模型诊断闭环、失败/回滚/人工释放的浏览器展示，以及控制面与 Agent/Checkpoint 一致备份恢复。

下一阶段继续使用同一隔离目标和新的受限验收会话，保留本轮历史；不得直接把成功的正常批次当作 PR11 全部通过。
