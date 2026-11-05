> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

> 2026-11-04：第四阶段真实集群异常矩阵 **17/17 通过，逐项收尾通过**。最终核对执行器0、启动锁Deny、目标4/4，临时故障策略撤回。恢复期限缺陷已修复并实机复验；历史失败保留。详见 [第四阶段验收记录](pr11-stage4-acceptance.md)。第五阶段真实事件/模型诊断、负向界面/人工处置及一致备份恢复尚未验收，PR11 不标整体验收完成。

# 第四阶段增量

当前暂存镜像为 `docker.io/library/pr11-executor@sha256:b51d4a050fedecd94fd10dc01f2bcbebcde0dd4c97fa0e7edbdcd0936e9c4bbb`，包含中断后只读恢复窗口修复。35项验证/工作流回归通过；实机重跑进行中，逐项结果与历史失败以 [第四阶段验收](pr11-stage4-acceptance.md) 为准。下方为此前阶段的历史记录。

# PR11 executor 接入准备（2026-11-03）

2026-11-03 最新验收：SSH 已接通，镜像权限和 Windows/Linux 健康契约解析问题已修复；真实 Pod 预检、12项准入、5项mTLS门禁，以及真实 API→审批→执行→持续健康链路通过（12次采样，361.55秒，RESOLVED且释放互斥，补偿0）。浏览器真实账本展示已复验并修正完成状态标题，前端构建通过。收尾 executor 0、启动锁 Deny、目标4/4；凭据不入库、README未修改。失败/补偿矩阵、真实事件/模型试点和一致备份恢复仍未完成，PR11不标整体验收通过。详见 [最新验收记录](pr11-acceptance-20261103.md)。

## 当前状态：已改为 SSH 自主协同

用户提供可用 SSH 账号并授权直接操作原服务器目录，凭据不写入仓库或验收文档。只读诊断 Pod `pr11-executor-preflight-5f21ba72d2` 已证实镜像 `/opt/pr10/app/security` 权限为 0700、owner root，UID 65534 无 read/search，数据库模块路径报 PermissionError。已修复 Dockerfile 的公有源码/配置权限，并加入 USER 65534 下 import/CA smoke check；不修改运行时 Secret 权限。

修正版镜像 `sha256:4998703c076fa435d5f58f7efb6be1f8c2ae216cbedf29ea9e3a6be8b7a1f6c1` BuildKit 构建/containerd 导入/同身份 Pod 数据库、TLS、API GET 和 HTTPS collector 复检均通过。证据 `dist/pr11-permission-fix-build.log`、`dist/pr11-runtime-refresh-passed-20261103.json`。永久准入真实 server dry-run 共12项通过，包括 bounded scale up/down、restart，拒绝0副本、超预算、镜像/元数据/策略越界及锁恢复后的请求。测试期间 executor 0；仅短时移除 bootstrap binding，finally 恢复并实测 Deny，目标 spec 未改变。证据 `dist/pr11-live-admission-20261103.json`。

该镜像 mTLS 实测5项通过：无客户端证书明确 handshake_failure、未受信任客户端 unknown_ca、未受信任服务器 certificate_verify_failed；正确客户端两个接口任意命令载荷均400。临时启动 executor 时保留启动锁，完成后停止为0；临时上传的验收客户端材料位于0700目录、文件0600，测试后删除，CA私钥未上传。containerd 在负向 TLS 连接 reset 后可能关闭 kubectl port-forward，因此各探针独立建立隧道；EOF/连接拒绝未作为认证成功证据。证据 `dist/pr11-live-mtls-20261103.json`。此项不证明 Worker 投递或 Pod 间网络。

Windows Worker 解析服务端封存健康契约时发现 Linux CA mount 被 Path.is_absolute() 拒绝；已允许 POSIX 绝对路径原样保存在跨平台契约中，相对路径仍拒绝，不在 Worker 本机重写远程路径。新增序列化回归，项目 conda 环境采集/刷新专项23 passed。base环境初次负向证书测试抛原始 SSLCertVerificationError 而非 httpx.ConnectError；断言现接受这两种明确证书验证失败并核对 CERTIFICATE_VERIFY_FAILED，不放宽为任意连接失败。

最新镜像 `sha256:f956d083f6bc941f95a46ff2b6f83df39579e29f2515203e0dc6186657a2a7e6` 已包含上述跨平台修正，BuildKit非root检查与真实 Pod `pr11-executor-preflight-af9369f01d` 复检通过（requests117、error0、p95≈0.045、alert=false、目标4）。证据 `dist/pr11-portable-contract-build.log`。独立 opt-in 手写候选正常链路已通过：沿用真实上下文、沙箱/dry-run和审批/执行接口，受限PR11 API角色写隔离schema，经专用mTLS隧道投递，12次真实采样后RESOLVED/COMPLETE/healthy、互斥释放；1 passed，361.55秒。不是事件/模型诊断质量证明，也不能证明扩容修复合成探针的业务问题。清理已恢复启动锁、停止executor，并在RESOLVED后明确以operator操作将测试副本5恢复4，原账本和采样保留。浏览器展示缺陷已修复并刷新复验，详见最新验收记录。

以下为历史协同记录：

已收到用户更新规则成功的输出。实际规则 API 确认两条 recording rule 和两条 alert 均 health=ok，无 lastError；alert 当前 inactive。HTTPS 健康策略五条查询各返回唯一序列：error_rate=0，latency_p95_seconds≈0.01275，requests≈118.67/60s，alert_firing=0，source_age_seconds≈12.35。证据：`dist/pr11-health-policy-check-20261103.json`、`dist/pr11-rule-status-20261103.json`。仅证明当前采集与规则，不是执行后持续健康验收。

公有 CA 现位于 `deploy/pr11-metrics/ca.crt`，其 SHA-256 与前次 HTTPS 验证记录一致；原临时 `F:/BUFFER/ca.crt` 已不存在。本次未更换信任根或关闭证书校验。

## 服务器下一步：仅构建镜像

组合刷新回执：新镜像 manifest `sha256:31d562c2f56a6ca337a1a0f991508443588a2f493544ff6bddc19dc26cc3a5a5` 已构建/导入/配置，但 Pod `pr11-executor-preflight-36370c1b38` Failed/NoSanitizedResult；executor 0、锁 Deny、数据库会话保留。证据 `dist/pr11-runtime-refresh-failed-20261103.json`。不能将新镜像刷新标记通过。

本机直接通过既有只读 MCP `resources_get`/`pods_log` 检查保留 Pod：新 imageID 与上述摘要一致，进程启动后一秒内 exitCode=1/reason=Error，日志为 `ModuleNotFoundError: No module named 'app.security.database'`。证据 `dist/pr11-refresh-pod-status.json`（状态摘要）；未读取 Secret 或执行 Pod 内命令。失败发生在应用导入阶段，不是数据库/TLS/健康检查已失败。源包包含该文件，镜像中路径/权限/包来源仍需确认，不能推断具体原因。

已更新 `dist/pr11-pod-preflight.tar.gz`：把应用依赖导入移入异常保护，并在导入失败时仅输出固定路径 mode/uid/read/search 权限与 app 模块来源，不输出配置/凭据/源码。独立入口检查当前已 staged 的固定摘要，而非旧镜像硬编码值；组合流程仍显式传入本次构建摘要。用户重新下载、解压并运行 `python3 pr11_run_pod_check.py`，只返回新 JSON，不需要再次重建。后续 Dockerfile 已增加 UID 65534 下的应用导入/公有 CA 解析 smoke check，但该 Dockerfile 尚未构建；诊断确认前不盲目构建下一镜像。

组合脚本回归 3 passed（0.13 秒）；新增预检源包编译检查通过。此次只改诊断与构建检查，不把一次源码包编译作为镜像可运行的证据。

增强诊断后的 Pod 预检已由用户回传通过：Pod `pr11-executor-preflight-1594209ba0` Succeeded，数据库身份/TLS 文件/Kubernetes GET/HTTPS collector 均通过，requests=117、error_rate=0、p95≈0.0325、alert_firing=false、目标4；集群/数据库变更均0，持续健康未验证，成功请求删除临时 Pod。证据 `dist/pr11-pod-preflight-passed-20261103.json`。Deployment 0/锁 Deny 保持。首次 ValueError 根因仍未由旧失败 Pod 明确，不能因复跑通过宣称时间缺陷已不存在。

为减少协同次数，已准备 `dist/pr11-runtime-refresh.tar.gz`：用户在新的解压目录执行一次组合命令即可完成精确毫秒 collector 的 BuildKit 构建、OCI manifest 核对、containerd k8s.io 导入、新摘要镜像模板预配置及真实 Pod 复检：

```bash
tar -xzf pr11-runtime-refresh.tar.gz
cd pr11-runtime-refresh
python3 tools/pr11_refresh_runtime.py
```

只返回 `pr11-runtime-refresh.json`；失败时返回错误及已生成回执。组合脚本使用本次实际构建的 manifest digest，不沿用旧硬编码摘要；不更新 schema/角色/Secret，保持当前新 PR11 数据库引用、executor 0、启动锁 Deny，全程不启动 mTLS executor 服务/Worker。包只有源码和公有配置，没有私有 URL/.env/Token/私钥。保留旧镜像便于核对，不自动删除旧失败 Pod或构建产物。应在新解压目录执行，已有 build 产物时拒绝覆盖。

辅助脚本已重构为接收组合流程提供的精确摘要；组合流程在构建摘要不一致时停止于导入前、预检失败时保留失败回执并非零退出。真实 BuildKit/导入/复检尚需服务器运行。修正版确认后进入阶段2（真实准入与 mTLS），其后正常执行、故障矩阵、全链路/恢复收尾仍待完成。

刷新增量本地验证：采集器、工作流、组合脚本 40 passed，75.45 秒，`dist/pr11-refresh-regression.log`；覆盖新摘要传递、摘要不一致停止导入、预检失败保留回执、未来/过期指标拒绝及毫秒请求精度。并完成源包编译检查；没有冒充服务器镜像已重建或真实集群准入已通过。

首次 Pod 只读预检失败，用户回执：Pod `pr11-executor-preflight-befd1e0ed9`，phase=Failed，failure_type=ValueError，executor Deployment 仍为 0/启动锁 Deny。临时 Pod 保留诊断，原回执不足以确定失败阶段。已增强预检以输出 config/TLS/数据库/执行配置/健康策略/采集阶段和允许列表中的静态错误码，其余内容继续脱敏；需要重新下载相同预检包重跑并返回新 JSON，不先解除锁或启动服务。

独立确认的采集缺陷：真实 Prometheus 返回毫秒舍入时间，实测可比请求时间晚约 0.33–0.50 ms，原严格未来检查会误拒绝。仓库 collector 已改为精确毫秒查询时间，并保留真正未来/过期数据拒绝；采集器专项 19 passed（`dist/pr11-metric-time-regression.log`），另用真实 HTTPS+Kubernetes fixture 完成五项查询。不能把 fixture 当作真实 KubeClient 或此次 Pod 根因证据。已导入镜像仍为旧 collector，尚未重建；待脱敏阶段码确认本次失败后再准备必要镜像更新，不宣称原 Pod 已恢复。

剩余验收按五个阶段跟踪：1）Pod 数据库/API/HTTPS 预检与缺陷处理；2）真实准入允许/拒绝及 mTLS Worker 通路；3）正常执行后至少 300 秒健康确认/解锁；4）补偿、失败、缺数据、并发取消、过期、漂移、响应丢失与重启矩阵；5）真实事件/模型诊断闭环、浏览器、数据库与 Agent/Checkpoint 一致备份恢复及收尾。部分场景可批量自动化，但每阶段需要原始证据；五阶段不等于五条命令，也不能承诺固定次数。当前在阶段 1，既有基础设施接入已完成，不重复部署。

数据库配置回执已收到并核对：schema 为新 PR11 会话，引用独立 ConfigMap/两个 Secret，executor 0、bootstrap Deny、旧 PR10 对象保留；Pod 数据库访问仍未验证。证据 `dist/pr11-database-configured-20261103.json`。

当前下一步为真实 Pod 只读预检。上传 `dist/pr11-pod-preflight.tar.gz`，执行：

```bash
tar -xzf pr11-pod-preflight.tar.gz
cd pr11-pod-preflight
python3 pr11_run_pod_check.py
```

仅返回 `pr11-pod-preflight.json`。脚本在 Deployment 仍为 0/锁 Deny 时，复制已配置的 Pod template，在 master 使用相同固定镜像、SA、只读 Secret 投影和 app 标签（因此现有网络边界仍匹配），但命令替换为短时只读 Python 检查，不启动 mTLS executor 服务，不运行 Worker。它验证实际 Pod 内 TLS 文件解析、数据库运行身份/隔离 search_path/空账本，以及真正 KubeClient GET + HealthCollector HTTPS 查询。输出仅白名单摘要，不输出 URL、认证配置、Token 或数据库异常详情。它会创建临时 Pod（控制面管理操作），Pod 内没有集群写入或数据库变更。

Pod 150 秒活动上限，脚本等待终态后检查 Deployment 仍为 0/锁 Deny；成功请求删除临时 Pod，失败保留用于定位，回执含 Pod 名称和等待原因。临时 Pod 无 executor 9445 监听；Deployment 仍为 0，检查期间不启动 Worker 或解除锁。包已编译检查，实际 Pod 权限、挂载、网络与采集结果等待服务器实测，不冒充已通过；持续 300 秒健康、mTLS Worker 通路、真实准入拒绝及补偿仍待后续验收。

用户已回传预配置成功：镜像摘要/节点配置、PR11 guard typeChecking 无告警、精确指标出口已设置，executor 0、bootstrap Deny、目标 spec 不变。此项为用户服务器脚本输出证据，仍未完成真实允许/拒绝及 Pod 网络检查。

新隔离数据库已由本机迁移连接准备：schema `pr11_live_d3823b4e4454421f8d0cbcdb6fe98329`，head `20261031_0014`；新 API/executor LOGIN 角色分别应用 PR7–11 受限运行 grants 与 PR10 executor+PR11 grants。两账号 `validate_runtime_database` 通过，实际连接的 current_schema 正确，初始执行/验证表为空，verification DELETE/绑定 UPDATE 权限拒绝，executor 无 auth_sessions SELECT。日志 `dist/pr11-database-preparation.log`，摘要 `dist/pr11-database-preparation.json`。没有迁移旧 PR10/业务 schema，没有备份恢复演练或执行写入。

本机 `~/.k8sagent/pr11-acceptance/` 保存受限连接、匹配旧可信操作员身份的 control.env、新 schema config 和服务器私有转移包 `server-private.tar.gz`，该目录已限制 Windows ACL。只将 executor-url/control.env/config.json 打包，API-url 留本机；不包含 CA 私钥。该包有数据库凭据与认证配置，不能进仓库/公共构建包/聊天。

下一步用户经已有 SSH/SCP 将该私有包和公开的 `tools/pr11_configure_database.py` 放到服务器工作目录，执行：

```bash
umask 077
tar -xzf server-private.tar.gz
chmod -R go-rwx pr11-private
python3 pr11_configure_database.py --private-dir ./pr11-private
```

只返回 `pr11-database-configured.json` 或脚本的已抑制凭据错误类型；不发送私有目录内容。脚本创建独立 `pr11-executor-db`/`pr11-control-config` Secret 和 `pr11-executor-config` ConfigMap，以 server-side apply 避免在 last-applied 注解复制凭据；配置模板保留 0 副本并以 UID/RV 前置条件改为新对象引用。保留所有旧 PR10 对象，不启动 Pod、不移除锁。不证明 executor Pod 可访问数据库；脚本已做语法检查，实际执行待用户验证。若配置失败，保留 0/锁并返回错误，不手动扩容。

用户后续回报导入脚本成功：node=master，containerd namespace=k8s.io，固定摘要引用为 `docker.io/library/pr11-executor@sha256:14419b74d055673686545657ea688ca7aee60225759efff2167454843cca7d10`，imported=true、deployed=false。脚本核对 containerd metadata 后输出上述结果，executor 仍为 0，启动锁保留。

当前下一步为启动锁下预配置。上传 `dist/pr11-executor-stage.tar.gz`，执行：

```bash
tar -xzf pr11-executor-stage.tar.gz
cd pr11-executor-stage
python3 tools/pr11_stage_executor.py
```

回传 `pr11-executor-stage.json` 或完整错误。该步骤对 scope/字段策略/精确指标网络规则先 server dry-run，保持 executor 0 与启动锁 Deny，应用 PR11 guard 并等待 observedGeneration/typeChecking（无 expressionWarnings）。再使用 UID/resourceVersion 与 replicas=0 的 JSON Patch 前置条件，把 executor 模板设为已导入的固定镜像、master 节点、imagePullPolicy=Never 和显式健康策略路径。保留旧数据库/身份 Secret，不读取/输出其中值，不启动 Pod。新增 egress 仅为该 executor 到 192.168.3.221/32 TCP 9446，原边界策略仍保留。

预配置不代表真实准入拒绝/允许检查或 Pod 网络通过，也不代表数据库已准备。若中途失败，可能留下部分 guard/网络预配置，启动锁与 0 副本仍应保留，返回错误后逐项核对，不继续解锁。包已完成语法和 YAML 解析检查，实际 server dry-run、类型检查和模板更新待用户执行。下一阶段需先准备新的 PR11 隔离数据库、受限角色和备份证据，不能直接连接旧 PR10 历史会话后放开写入。

用户已回传 BuildKit 构建结果，构建成功：linux/amd64 OCI manifest digest 为 `sha256:14419b74d055673686545657ea688ca7aee60225759efff2167454843cca7d10`，与 BuildKit descriptor/containerimage.digest 一致；config digest 为 `sha256:bb6a929d221f3dbc1146500b16df665ec2106de319f6f0788b4ce1ac53e099cb`，两者不混用。证据保存在 `dist/pr11-image-build-20261103.json`。尚未读取服务器 OCI archive 或核对 containerd，因此不宣称已导入或可调度。

当前下一步是将 `tools/pr11_import_executor.py` 复制到 192.168.3.221，并在包含构建产物 `pr11-executor.oci.tar` 的目录执行：

```bash
python3 pr11_import_executor.py --archive pr11-executor.oci.tar
```

需现有 `ctr`、`ip`、kubectl 和 containerd socket 权限。脚本核对本机地址、对应 Kubernetes 节点、executor 0 与启动锁，再检查 OCI index 平台/manifest digest 和 manifest blob 哈希；只向本机 `k8s.io` 镜像缓存导入并建立固定摘要引用。回传 `pr11-image-import.json`。不修改 Deployment/数据库/准入/网络，不移除锁，不运行 executor。其他节点没有该镜像，后续 Deployment 必须固定已导入节点或另行分发；不能假设集群自动共享本地镜像。导入脚本已做语法检查，真实导入待服务器验证。

下载 `dist/pr11-executor-build.tar.gz` 上传服务器，执行：

```bash
tar -xzf pr11-executor-build.tar.gz
cd pr11-executor-build
python3 tools/pr11_build_executor.py
```

用户已明确服务器采用 containerd + BuildKit；初版 Docker 构建假设不适用，脚本和源代码包已改为 `buildctl`。将完整结尾输出及生成的 `pr11-image-build.json` 返回本会话。需现有 buildctl/BuildKit daemon 的构建权限；使用现有 BUILDKIT_HOST 配置，不安装或替换 Kubernetes 容器运行时。构建可能需要拉取固定摘要的 Python 基础镜像及安装项目 Python 依赖。

包内只包含 app/server Python 源码、pyproject、PR11 guard、健康策略、公有 CA 和构建脚本；没有 .env、kubeconfig、数据库 URL 或私钥。构建前检查 executor 0、副本基线与精确目标 UID、启动锁 Deny。不会 apply guard、更新 Deployment、迁移数据库、移除锁或启动 Worker。

新的 PR11 Dockerfile 使用对应 PR11 guard（原 PR10 Dockerfile只复制旧 guard），投影 `/etc/pr11/health-policy.json` 和 `/etc/pr11/metrics-ca.crt`，并设置健康策略路径。Dockerfile 是镜像构建描述，可由 BuildKit 直接读取，不要求 Docker。输出 `pr11-executor.oci.tar`、BuildKit 元数据及 OCI index descriptors；构建已由用户完成，尚未导入 containerd 或部署，后续需核对 k8s.io namespace 和节点上的实际 manifest digest。

执行器是 Kubernetes Deployment 中的 Pod，沿用 `k8sagentsystem/pr10-executor`、独立 ServiceAccount、mTLS 和受限数据库身份，不作为宿主机 systemd 服务。Agent 草案先转换为注册动作并经过沙箱、dry-run、精确审批；Worker 仅发送 execution_id/lease_token。executor 自行读取封存授权、再次校验后调用 Kubernetes API，不运行模型生成的任意 shell。当前仅支持批准范围的 Deployment 扩容/滚动重启，以及 PR11 授权的一次旧副本恢复。前面临时 HTTPS 指标桥才是宿主机前台进程，与 executor 不同。

后续仍需：镜像导入/固定运行节点与 manifest digest；隔离数据库备份、迁移和受限 grants；保留启动锁期间安装 PR11 准入并实测；挂载配置与网络精确放行/Pod 内 HTTPS 实测；同步 API/两个 Worker；真实事件和诊断至健康确认、一次补偿及失败矩阵；收尾恢复锁。当前生产写入关闭，PR11 不标整体验收通过。
