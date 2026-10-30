# PR8 实施准备：远程沙箱与集群 dry-run

2026-10-30 收尾更新：两个 HTTPS adapter、Worker 配置和恢复/重试语义已完成；扩容/重启经真实服务在隔离 PostgreSQL/API 工单到达 DRY_RUN_PASSED，目标未变。正式业务库仍为 PR7，下一项为部署配置、迁移/授权及正式工作台复验。首读 [PR8 代码收尾验收](pr8-code-acceptance-20261030.md)；下文“adapter 未实现”为历史。

2026-10-30 新会话交接已整理：以 [PR8 当前进度快照](pr8-handoff-20261030.md) 为首读入口，包含两项服务的实际 URL/证书目录/镜像摘要、各项真实验收与未确认边界、未提交工作区状态，以及 adapter → Worker → 数据库部署核对 → 工单/UI 的具体后续任务。当前阶段是外部环境可供接入，远程 adapter 尚未实现；下文按时间排列的准备记录不能当作最新状态重复执行。

2026-10-30 Windows 入口实际复核：客户端证书/公开 CA 已交付，实际直连 192.168.3.221:30444 时，带证书 TLS 1.3/1.2 均返回空请求 HTTP 400。无证书连接只出现 EOF/reset，未见明确 certificate-required 告警，不能将该反向检查计为通过。endpoint-smoke.py 默认限定为带证书访问验收，严格反向检查保留为 --check-no-client；16 项回归通过，本机实际重跑得到 VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED、退出码 0。服务端准入和 TLS 要求未变，Linux 侧既有完整验收仍有效；下一步远程 adapter/Worker 联调，Windows 严格反向告警、非 LAN 阻断和真实证书重签热加载仍待分别验收。

2026-10-30 固定入口验收通过：用户确认 NodePort 30444/LAN 入站清单部署及服务器直连 HTTPS 全量探针运行成功，无需 port-forward。下一步 Windows 专用客户端证书交付和实际 LAN 访问。已在本机创建 C:/Users/25189/.k8sagent/pr8-validator，关闭 ACL 继承并核验仅当前用户和 SYSTEM 两条授权；尚无证书文件，不读取或复制服务器私钥。控制面 adapter/Worker/UI 和非 LAN 阻断实测仍待推进。

2026-10-30 恢复验收与 LAN 准备：用户确认 recovery-smoke.py 实际运行成功，独立测试账本/子进程持久恢复已验收。固定入口预检显示 30444 未占用，k8sagentsystem 无 NetworkPolicy。已新增仅选择 validator 的 LAN 入站策略、NodePort/Local Service、支持指定主机的完整 HTTPS 探针，以及不需要集群凭据的 Windows 入口探针；16 项相关回归通过。固定入口清单、Windows 客户端证书交付及 LAN/非 LAN 数据面均未部署验收，控制面 adapter/Worker/UI 尚待接通；下一步部署清单后直接测试 192.168.3.221:30444。详见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 凭据轮换与续期调度确认：用户得到 PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED，证明同 Pod 专用 Token 已轮换并能继续认证。证书至少剩 7 天，服务端续期 oneshot 在 15:06:37 CST 成功执行 NOT_DUE/发布当前 Secret，每日 timer 已启用（下一次 2026-10-31 00:04:52 CST）。尚未重签叶证书或实测集群内证书热加载。新增无需重建镜像的 Pod 内 recovery-smoke.py：独立 PVC 测试账本、自有子进程、真实 fixture dry-run，验证完成缓存跨进程复用及 API 返回后被强杀的 RUNNING 任务不重复 PATCH；5 项本地回归通过，实际集群运行待反馈。正式账本和 PID 1 不受探针改动，详见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 独立 validator 真实 HTTPS 验收通过：用户使用版本化新版主机探针得到 VALIDATOR_HTTPS_SMOKE_ALL_PASSED。实际专用身份的 scale/restart server dry-run、幂等、请求/目标/策略绑定与越界拒绝、目标前后未变化及无客户端证书拒绝均确认。保留当前 Pod 与已记录 Token 基线，下一步验证同 Pod Token 轮换、启用服务端证书续期 timer 并验证持久恢复；固定远程入口、控制面 adapter/Worker 和真实任务/UI 尚未接通，PR8 整体未完成。

2026-10-30 带证书 TLS 验收确认：用户在刷新 port-forward 后，以 validator 专用 CA/client 证书通过 curl 收到空请求 HTTP 400；Pod 持续 Running、0 重启。完整 HTTPS dry-run 尚待验证。主机探针已将无证书检查移至最后，并改为只读 TLS 告警、仅明确 certificate-required 告警计为通过，不再把 EOF/reset 当作认证拒绝；主机探针及真实 TLS 测试共 16 项通过。需同步新版 https-smoke.py，保持原 Pod 和 Token 轮换基线。

2026-10-30 专用凭据基线验收通过：用户将修复后 credential_probe.py 通过 stdin 送入现有 Pod，得到 PROJECTED_CREDENTIAL_BASELINE_RECORDED_API_AUTHENTICATED。专用投影 Token 的真实 namespace GET 认证和 PVC 基线保存已确认；保持该 Pod 与基线，下一步执行完整 mTLS HTTPS dry-run smoke，随后检查同 Pod 实际 Token 轮换。此结果不等同于完整 dry-run 或自动续期通过。

2026-10-30 凭据探针修复：实际 Pod 的 namespace API 读取已成功，但原镜像探针因 `Path.open(opener=...)` 参数不受支持而未保存轮换基线。已改为内置 open，并新增记录/轮换及 API 失败不落基线回归，validator 主测试文件 53 项通过。同步修复后的 credential_probe.py 后，通过 `kubectl exec -i ... python - record/check < 文件` 在原 Pod 执行；无需重启或为此次探针修复重建镜像。e907ba6e 镜像内旧模块尚未更新，完整 HTTPS 和同 Pod 实际轮换仍待验收，详见 [独立 validator](pr8-independent-validator.md)。

2026-10-29 validator 工作负载已就绪：用户确认 pr8-dry-run-validator Pod 在 master 为 1/1 Running、0 重启，pr8-validator-ledger 为 Bound（1Gi/RWO/local-path），日志 PR8_VALIDATOR_READY。真实专用凭据 API 认证、HTTPS 验收及 Token 轮换仍未确认。主机 HTTPS 探针已移除控制面/第三方依赖，只使用标准库和纯操作注册表，8 项协议、隔离导入与模拟 API 服务交互测试通过；需同步这一个脚本，不重建镜像。下一步记录同 Pod 轮换基线，并通过 loopback port-forward 执行专用 mTLS 服务验收。详见 [独立 validator](pr8-independent-validator.md)。

2026-10-29 validator 镜像 CRI 接入确认：用户提供 master 的 k8s.io 清单与 CRI ImageStatus，完整摘要引用 pr8-validator@sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1 已被管理，实际 target 与构建一致，CRI 可解析、UID=65534。已本地渲染具体 master/local-path/Never runtime 清单，下一步安装新增只读保护核查授权、签发独立测试证书并创建 PVC/Pod；这些部署结果、真实凭据和 Token 轮换尚待用户执行确认。详见 [独立 validator](pr8-independent-validator.md)。

2026-10-29 validator 镜像构建已确认：服务器 pr8-validator-build 中实际 Docker v2 manifest 为 sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1，linux/amd64、48.8 MiB；master 的 hostname=master，控制面 taint 为 NoSchedule。下一步按完整摘要名称导出并导入 master 的 k8s.io namespace，核对 ctr 实际 target 与 CRI ImageStatus；尚未视为 kubelet 可用，也未创建本批 Secret/PVC/Pod。后续渲染使用 local-path、master 节点选择、控制面 NoSchedule 容忍与 imagePullPolicy=Never。详见 [独立 validator](pr8-independent-validator.md)。

2026-10-29 validator 存储/构建预检确认：13 节点 Ready，默认 local-path StorageClass 为 WaitForFirstConsumer/Delete、namespace 暂无 PVC；上次工具镜像在服务器配置 BuildKit 镜像源后构建成功。本轮首选 master 单副本、本地持久卷及该节点 k8s.io namespace 镜像导入，prepare.py 已支持节点选择器、明确的控制面 NoSchedule 容忍和本地镜像 Never 策略；不使用绕过调度器的 nodeName。新增最小源码归档工具，下一步同步源码、构建镜像并确认 hostname/taints，尚未创建凭据/PVC/Pod。实施步骤和存储边界见 [独立 validator](pr8-independent-validator.md)。

2026-10-29 独立 validator 已本地实现：固定原始 PATCH/预期 diff/操作策略绑定、实时 UID/resourceVersion/HPA/PDB/namespace/配额约束和正式准入完整性核查、响应差异与前后事实比较、mTLS、持久幂等及中断不重跑。新增集群内单副本部署、显式 projected 短期 SA Token（每次 API 请求重读）、专用测试 PKI/服务端证书续期工具、真实身份 HTTPS 和同 Pod Token 轮换验收脚本。validator 本地 52 项测试通过；镜像构建分发、存储选择、实际凭据签发/Pod 部署和真实轮换仍待完成，控制面 adapter/Worker/UI 接入也未完成。详见 [独立 validator 实现与部署](pr8-independent-validator.md)。下列记录保留安装历史，最新状态以本段和专项文档为准。

2026-10-29 正式集群准入验收通过：用户确认完整 ADMISSION_SMOKE_ALL_PASSED。合法扩容/重启 server dry-run、字段/动作拒绝、实际 no-op 写入拒绝、跨 namespace/子资源/非白名单资源 PATCH 拒绝及前后目标不变均通过。正式 Policy/Binding 与 k8sagentsystem 内全部 Deployment 的受限 PATCH 授权保持生效，临时锁 Binding 已移除、Policy 留存未绑定，未签发凭据。本轮使用管理上下文 impersonation，独立 validator 服务/真实凭据、控制面远程 adapter、Worker 预算与报告/UI 联调仍待实现；PR8 整体尚未完成。当前状态及后续边界见 [集群侧准备步骤](pr8-cluster-preparation.md)。

2026-10-29 正式准入再次回滚：scope 修复后 bootstrap 再次通过，合法扩容请求转而在 deployment-fields 根 metadata 表达式报错；探针输出截断，服务端最终原因未显示。PATCH 已撤回、临时锁已恢复。核对官方 1.30.1 admission 源码并在原始 map 求值环境复现 __namespace__ 取键错误；字段策略已改为 dyn(metadata)['namespace'] 保留同样比较，诊断脚本保留长错误头尾。48 个 CEL 用例在 schema 检查/动态声明两种原始 map 模式下共 96 次通过，脚本回归 44 项通过。待同步 25-deployment-fields.yaml 与 admission-smoke.py，检查新代状态后重跑 bootstrap、admission；真实正式准入验收仍未完成。

2026-10-29 正式准入首次验收回滚：合法扩容 dry-run 因 request.subResource 空值被省略，原直接访问产生 no such key。用户输出确认 PATCH 已撤权、临时锁已恢复且清单核查 PASS。已修复 20-dry-run-scope.yaml 的可选字段存在性判断，默认 CEL 样例改为真实省略 subResource 的请求；46 个 CEL 正反例及 42 项脚本回归通过。待同步 scope 策略并确认新代无警告，再重跑 bootstrap 恢复授权与临时锁验收，继而重跑正式 admission 验收；当前仍未签发凭据、未完成正式准入验收。

2026-10-29 临时锁真实验收通过：用户确认 BOOTSTRAP_LOCK_SMOKE_ALL_PASSED，namespace 内受限 PATCH 授权已安装，临时锁明确拒绝 server dry-run，目标未变化，未签发凭据。已新增 admission-smoke.py，配合同目录新版 bootstrap-smoke.py 受控删除临时锁 Binding，验收正式规则允许扩容/重启 dry-run，拒绝字段越界、非 dry-run no-op 写入及越 namespace/子资源/白名单资源 PATCH；解锁后失败撤权并恢复临时锁。正式规则真实验收、独立 validator 与控制面接入仍未完成，详见 [集群侧准备步骤](pr8-cluster-preparation.md)。

2026-10-29 字段策略修复回执：用户确认 generation=2、observedGeneration=2，未返回警告；typeChecking 空字段未显示不作为继续等待的条件。新增 namespace 范围的 Deployment 主资源 patch Role/Binding 及 bootstrap-smoke.py：核对保护与状态后授权，只以 server dry-run 验证临时锁的实际拒绝和目标未变化，异常撤回专属 PATCH 绑定。脚本本地 14 项回归通过，真实执行待用户反馈；临时锁尚不移除，validator 服务和正式动作通过/拒绝验收仍未完成。

2026-10-29 第二批安装反馈：namespace 范围的正式策略和只读权限已安装，读取成功、PATCH/Secret get 仍 no。scope Policy 类型检查通过；字段 Policy 报 metadata.namespace 未定义，确认为 OpenAPI→CEL 保留字转义遗漏，已本地改为 metadata.__namespace__，待同步复验。临时锁保持绑定，不授予 PATCH；不能把资源安装成功或之前的动态测试当作字段策略验收通过。

2026-10-29 用户确认目标范围调整：k8sagentsystem 整个 namespace 用于自愈草案校验，不再限制 pr8-test-web 对象名称。正式范围策略已移除名称条件，只读 RBAC 改为该 namespace 内全部 Deployment 的 get/list；后续 PATCH 授权同样按 namespace 和白名单资源划分，不按名称限定。当前白名单仍为 Deployment 扩容与滚动重启，dry-run、字段/参数约束及精确任务绑定继续适用。pr8-test-web 保留为验收样例；本地更新尚待同步部署。

2026-10-29 集群第一批安装确认：独立 ServiceAccount 与临时全拒绝 Policy/Binding 已落地，Policy observedGeneration=1、typeChecking 无警告；身份仅有默认自查/发现能力，PATCH 与 Secret get 均 no。已生成正式 dry-run/范围、Deployment 字段策略和最小只读 RBAC，待安装反馈；尚未授权变更或实际验证准入拦截，临时锁保持绑定。详见 [集群侧准备步骤](pr8-cluster-preparation.md)。

2026-10-29 集群预检通过：服务端 v1.30.1，原生 Policy/Binding API 与管理安装权限齐全；k8sagentsystem 已 enrolled，pr8-test-web 2/2、PDB disruptionsAllowed=1。已生成独立 validator 身份与临时全拒绝准入锁，尚待集群安装反馈；正式字段规则、RBAC、validator 与真实请求验收仍未完成。见 [集群侧准备步骤](pr8-cluster-preparation.md)。

2026-10-29 收尾与阶段切换：用户已确认 pr8-sandbox 服务开机启用成功且 enabled/active，开始集群侧准备。先按 [集群侧准备步骤](pr8-cluster-preparation.md) 执行只读预检，再部署独立 validator 身份、准入保护及最小权限；服务器沙箱不增加集群凭据。

2026-10-29 最新验收状态：用户已完成 Windows LAN 远程合成调用（`REMOTE_HTTPS_SMOKE_ALL_PASSED`）与独立子 Runner 崩溃恢复（`RECOVERY_SMOKE_ALL_PASSED`）。后者真实验证强杀测试进程后遗留容器被新 Runner 清理、账本标记 INTERRUPTED、同一任务不自动重跑及最终清理。服务器沙箱已具备接入条件，更新下文准备阶段的历史状态；开机启用结果、整机重启和其他故障场景仍需分别确认。控制面远程 adapter、真实任务/UI 联调及集群 validator/准入尚待实施，PR8 整体未完成。当前接入参数及验收边界见 [服务器沙箱部署与验收](pr8-sandbox-server.md)。

2026-10-28 服务器验收更新：正式离线工具镜像 `sha256:d01f8b872299fad354932451fea7aaf22f8e9283b6b019e57081df5626b3554f` 已构建并通过合成草案检查；loopback mTLS Runner 已安装启动，用户确认完整 `HTTPS_SMOKE_ALL_PASSED`，覆盖合法动作、幂等、篡改/越界拒绝、持久账本和清理。该记录更新下文“尚未构建部署”的历史准备状态；LAN 受限接入、在途崩溃恢复、控制面远程调用及真实集群 validator 尚未验收。详见 [服务器沙箱部署与验收](pr8-sandbox-server.md)。

2026-10-28 服务器分支进展：用户已完成 BusyBox 基础隔离探针，确认非 root、禁网、只读、AppArmor/seccomp 和 cgroup 限制；一次超时探针返回 137，但随后确认 containers/tasks 均空。已新增本地 Runner、正式离线镜像 Dockerfile、配置与 systemd 模板，尚未构建部署。接下来按 [服务器沙箱部署与验收](pr8-sandbox-server.md) 检查 BuildKit、固定正式镜像摘要、准备专用 mTLS 身份并验收；当前 Worker 默认仍不可用，不自动接通。

2026-10-28 PR8-A 代码交付：固定动作注册表、严格 JSON 策略、动作/策略绑定、历史版本失效与“修复动作”目录/管理员草稿校验导出已实现。当前配置格式与升级规则见 [PR8-A 交付说明](pr8a-operations.md)。尚未部署；下一步为 PR8-B 的服务器与集群真实接入，PR8 整体未完成。

2026-10-28 计划补充：按用户确认的 [自愈工作流具体实现方案](self-healing-workflow-implementation-design.md)，先完成 PR8-A：固定动作注册表、严格版本化策略、动作/策略摘要绑定与兼容规则；外部环境到位后完成 PR8-B：受控沙箱、validator、准入与真实验收。已有校验任务和 API/UI 继续复用；PR8 不启用审批或实际执行。具体任务与完成判据见新方案第 12 节。

更新日期：2026-10-27。环境准备与真实只读联调已完成；本轮已实现 PR8 控制面任务、Worker、版本绑定、报告、阶段 API/UI 和纯 dry-run 请求构造，详见 [PR8 控制面实现](pr8-control-plane.md)。Linux 沙箱、远程调用通道和集群 validator/准入策略待用户后续提供环境后接入。本轮代码尚未部署到业务环境，不代表 PR8 整体验收完成。以下环境部分保留准备阶段事实。

## 已确认的环境

- 沙箱部署在 Kubernetes master 所在的 Linux 服务器，当前系统远程调用。
- 使用现有提供 MCP 的测试集群；最初拟沿用 `social-network`，后由用户指定 `k8sagentsystem` 为 PR8 专用测试范围。`social-network` 仅保留已有只读诊断接入。
- 2026-10-27 用户提供只读预检输出：Kubernetes 服务端实际为 `v1.30.1`，客户端为 `v1.30.14`（linux/amd64）；`social-network` 为 Active。
- 同次预检：`x86_64`、20 个可用逻辑 CPU，内存总量 62 GiB、available 53 GiB，无 swap；根分区总量 914 GiB、可用 769 GiB。以上为检查时快照，不代表已预留沙箱资源。
- 补充预检确认系统为 Ubuntu 22.04.5 LTS（Jammy）。PATH 中发现 `/usr/local/bin/nerdctl` 和 `/usr/local/bin/containerd`，未发现 Docker/Podman；`nerdctl version` 成功返回服务端信息：nerdctl `v2.1.1`、containerd `v2.1.0`、runc `1.1.15`、buildctl `v0.21.1`。服务连接可用，但沙箱所需隔离与资源限制、调用账号权限及 kubelet 使用的运行时端点仍待部署预检验证。
- API discovery 已确认暴露 `admissionregistration.k8s.io/v1` 的 `ValidatingAdmissionPolicy` 和 `ValidatingAdmissionPolicyBinding`；这不代替安装权限及准入规则真实生效验收。此前查询中的粘贴错误已通过重查排除。
- 2026-10-27 用户补充：服务器地址为 `192.168.3.221`，管理用户 `abc` 尚未配置免密，root 已配置 SSH 免密（本轮未验证连接）。认证秘密不记录于本文。
- 专用测试 namespace `k8sagentsystem` 已存在，测试清单见 [pr8-test-workload.yaml](../deploy/pr8-test-workload.yaml)，包含 `pr8-test-web` Deployment、ClusterIP Service 和 PDB；用户确认 Deployment 2/2、两个 Pod Running。PR8 validator 的变更授权仅限专用测试范围，不扩大至 `social-network`。
- PR7 当前环境已完成本机账号初始化、业务库迁移至 `20261024_0010 (head)`、独立运行账号与 Checkpoint 准备；数据库位于服务器 `192.168.3.221:5432`，本机通过局域网访问。控制面、Agent 与 Checkpoint 的运行身份安全检查通过，工作台真实登录及 Chat 查询已由用户确认。详见 [PR7 当前环境启用记录](pr7-acceptance.md)。
- 本机复查确认用户授权、上下文采集及 Agent 三处 namespace 均为 `social-network,k8sagentsystem`，Agent 为 `langgraph/openai`。修改配置后须同步重启控制面与 Agent，再重新登录；此前 Chat 401 已定位为两个进程使用不同会话配置版本并解决。
- 真实只读采集 `python -m app.context.smoke --namespace k8sagentsystem --kind Deployment --name pr8-test-web` 成功：`completeness=complete`、`errors=[]`，对象、Pod、日志、事件、资源指标与 Prometheus 查询均成功，HPA 为 false，PDB disruptionsAllowed 为 1。最近采集 `enrolled=false`，已提供 `kubectl label namespace k8sagentsystem ops-agent.io/enrolled=true --overwrite`，执行结果尚未复核。
- 当前代理进程的 SSH BatchMode 连接 `root@192.168.3.221` 被拒绝，服务器命令暂由用户终端执行；这不表示用户终端已有的免密配置失效。未将任何密码、私钥或 token 写入进度文档。
- nerdctl 默认网络启动曾因缺少 `/opt/cni/bin/bridge` 失败；PostgreSQL 使用 host 网络及指定监听地址运行。PR8 沙箱必须禁网，不能照搬 PostgreSQL 网络配置，也不应为此改动 kubelet 现有运行时或集群 CNI。
- 当前通过的是身份与真实只读链路；新环境事件至候选展示全链路尚待复验。沙箱 Runner、validator、准入策略及校验工作流均未实现或部署。
- 用户可以安装 RBAC 与准入策略；实施时提供带解释的清单、检查、安装及撤销步骤，无需用户先自行设计策略。
- PR8 仅交付验证，不启动 PR9 审批或 PR10 实际修复执行。DAGGER 发送端建设不阻塞 PR8 开发。

## 组件边界与远程部署

控制面提交绑定计划 ID、版本、哈希及目标快照的规范化任务。远程 Runner 验证请求、调用固定工具的隔离容器并返回结构化报告；不接受任意 Shell、模型脚本、任意挂载或任意容器参数。

远程调用优先设计为局域网 HTTPS 的窄接口，具备独立凭据、请求防重放和幂等、大小限制、固定调用方范围；管理用 SSH 与应用调用分离。端口、地址、证书及认证细节待环境核实后落定，不开放 Docker TCP 管理接口。

沙箱容器无 kubeconfig、ServiceAccount token、数据库或模型凭据；禁用网络、非 root、只读根文件系统、删除 capabilities、禁止提权，并设置 CPU/内存/PID、临时存储、日志与超时上限。不得挂载 master 的 `/etc/kubernetes`、`/var/lib/etcd`、宿主根目录或容器管理 socket。容器引擎管理权限仅属于受控 Runner，不能传入沙箱。

与 master 同宿主会共享内核、磁盘和容量，容器不提供独立虚拟机的隔离强度。先检查资源余量和已有运行时；不能为此卸载、替换或重配置 kubelet 正在使用的运行时。若无法落实隔离与资源限制，改用该服务器上的独立虚拟机或其他主机后再做真实沙箱验收。

集群 validator 是独立于无凭据沙箱的组件，只有它持有受限集群凭据。它将允许动作转换成固定的 dry-run API 请求；先检查 MCP 是否支持等价且受限的能力，缺失时实现最小适配器。只读诊断 MCP 不直接扩大为可任意写入的端点。

## 集群身份与准入

1. 为 validator 创建独立 ServiceAccount，Role/RoleBinding 限定 `k8sagentsystem`，读取目标及相关 HPA/PDB/Quota 等必要事实，仅增加规范动作所需的变更 verb/subresource。
2. RBAC 不能区分 dry-run 与实际写入。必须配套准入规则：匹配 validator 的精确身份，变更请求只有 dry-run 才允许；再约束资源、字段、目标和 namespace。策略需要覆盖实际采用的主资源与子资源路径，不能只覆盖其中一条。
3. 优先使用 Kubernetes 原生 ValidatingAdmissionPolicy 与 Binding。该能力从 1.30 稳定；实际集群是否暴露 API、启用控制器、具备正确权限，须预检并通过真实请求验证。
4. deny-only 规则应按 validator 身份覆盖其变更请求，namespace 与资源白名单另行收紧；避免仅匹配允许 namespace 而留下其他路径漏洞。管理员及原有业务身份不纳入这套 validator 专属限制。策略不可由 validator 修改。
5. 安装顺序：创建无变更授权的身份 → 安装并核对准入规则 → 最后授予限定变更权限 → 执行拒绝/通过验收。撤销时先收回变更权限，再删除准入规则，避免出现无保护的凭据。
6. 验收必须包括真实 dry-run 成功、同身份实际写入拒绝、越范围请求拒绝、禁用字段拒绝及目标对象未变化。实际写入拒绝探针只针对专门的可丢弃测试对象；若规则错误导致意外放行，也不得触及既有业务 Deployment。

原生策略说明：[ValidatingAdmissionPolicy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)。dry-run 与普通请求授权相同，详见 [API Concepts](https://kubernetes.io/docs/reference/using-api/api-concepts/#dry-run-authorization)。

## 剩余配合与责任分工

环境信息已足够开始 PR8 开发，无需用户先自行实现沙箱或设计 RBAC/准入策略。

- 用户保留专用测试 namespace 与工作负载，核实上述接入标签；服务器操作暂在用户终端执行。
- 开发侧实现校验任务、Runner、固定工具镜像、validator、准入清单、部署/撤销步骤及报告/UI；部署时再确定 HTTPS 窄接口端口、独立凭据与证书，并验证隔离和资源限制。
- 准入 API 已暴露，但原生策略的实际生效、dry-run 成功、实际写入拒绝、越界/禁用字段拒绝及目标未变化，必须在部署后用专用身份和可丢弃测试对象验收。
- 集群凭据只交给独立 validator；现有诊断 MCP 保持只读，不要求提前扩大其写权限。正式 DAGGER 发送端不阻塞 PR8。

## 实现顺序与交付判据

1. 持久校验任务、不可变报告、租约和恢复、版本绑定、权限及阶段门控；自动多候选转人工选择。
2. 远程沙箱 Runner、固定镜像与工具版本、调用认证和隔离测试；镜像摘要与能力版本写入报告。
3. 扩容/重启的等价 dry-run 适配与实时快照检查；重启校验对应固定注解补丁，不能假设展示命令支持 dry-run。
4. 生成和解释集群部署清单，预检后安装，完成真实沙箱及集群联调。
5. 对接选定候选的提交入口、人工分别启动沙箱和集群验证、`auto_validate` 的自动推进与报告展示。

缺少远程运行环境、准入保护或真实集群验证时，可以继续实现和测试其他组件，但不能声明 PR8 整体完成。dry-run 不持久化目标对象，不代表后续 Pod 调度、滚动健康或容量一定满足；这些限制及事实检查结果必须在报告中展示。
