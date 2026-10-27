# PR8 实施准备：远程沙箱与集群 dry-run

日期：2026-10-25。状态：部署方向已确认，PR8 尚未实现。基线为本地 dev 的 PR7 代码 `8021a85`，交接补充 `41448a3`。本文不是已部署或已验收记录。

## 已确认的环境

- 沙箱部署在 Kubernetes master 所在的 Linux 服务器，当前系统远程调用。
- 使用现有提供 MCP 的测试集群；最初拟沿用 `social-network`，后由用户指定 `k8sagentsystem` 为 PR8 专用测试范围。`social-network` 仅保留已有只读诊断接入。
- 2026-10-27 用户提供只读预检输出：Kubernetes 服务端实际为 `v1.30.1`，客户端为 `v1.30.14`（linux/amd64）；`social-network` 为 Active。
- 同次预检：`x86_64`、20 个可用逻辑 CPU，内存总量 62 GiB、available 53 GiB，无 swap；根分区总量 914 GiB、可用 769 GiB。以上为检查时快照，不代表已预留沙箱资源。
- 补充预检确认系统为 Ubuntu 22.04.5 LTS（Jammy）。PATH 中发现 `/usr/local/bin/nerdctl` 和 `/usr/local/bin/containerd`，未发现 Docker/Podman；`nerdctl version` 成功返回服务端信息：nerdctl `v2.1.1`、containerd `v2.1.0`、runc `1.1.15`、buildctl `v0.21.1`。服务连接可用，但沙箱所需隔离与资源限制、调用账号权限及 kubelet 使用的运行时端点仍待部署预检验证。
- API discovery 已确认暴露 `admissionregistration.k8s.io/v1` 的 `ValidatingAdmissionPolicy` 和 `ValidatingAdmissionPolicyBinding`；这不代替安装权限及准入规则真实生效验收。此前查询中的粘贴错误已通过重查排除。
- 2026-10-27 用户补充：服务器地址为 `192.168.3.221`，管理用户 `abc` 尚未配置免密，root 已配置 SSH 免密（本轮未验证连接）。认证秘密不记录于本文。
- 用户指定专用测试 namespace 为 `k8sagentsystem`，由用户创建；尚未查询确认其存在。PR8 测试对象及验收权限改以此 namespace 为范围，部署清单不得继续硬编码 `social-network`。现有 `social-network` 诊断配置保留，新增测试范围需显式同步控制面、Agent、上下文采集及 validator 配置；不据此授予业务 namespace 的变更权限。
- 用户确认 PR7 正式账号初始化、业务库迁移与独立运行角色切换均未操作，先引导完成本机启用，再做 PR8 完整用户链路验收。
- 后续启用进展：用户已在服务器以 nerdctl 部署 PostgreSQL 16，并提供业务库迁移至 `20261024_0010 (head)`、Checkpoint 准备及账号初始化成功输出。本机只读检查确认 `AUTH_MODE=local`、账号 `local-owner`；控制面与 Agent 均通过 `k8s_agent_runtime` 连接服务器数据库及运行角色安全检查，Checkpoint 连接安全检查与表读取通过，四张审计/计划/策略表均可读且无 UPDATE 权限。当前授权 namespace 仍为 `social-network`；`k8sagentsystem` 尚未加入。真实浏览器登录、Chat/工单联调与后台进程启动仍待验收，不能据此宣称 PR7 正式启用已整体验收。
- 后续更新：用户确认工作台真实登录成功并修改 `.env`；本机复查确认用户授权、上下文采集及 Agent 三处 namespace 均为 `social-network,k8sagentsystem`，认证配置校验通过，Agent 为 `langgraph/openai`。Chat 与工单真实链路尚待验证。当前代理进程尝试以 SSH BatchMode 连接 `root@192.168.3.221` 返回权限拒绝，说明此执行上下文不能使用现有免密配置；不据此认定用户终端的 SSH 配置失效，服务器预检可由用户终端执行。
- 真实只读联调进展：用户确认 Chat 已列出 `k8sagentsystem/pr8-test-web`（Deployment 2/2、两个 Pod Running）。本机执行 `python -m app.context.smoke --namespace k8sagentsystem --kind Deployment --name pr8-test-web` 成功，`completeness=complete`、`errors=[]`；对象、Pod、日志、事件、资源指标及 Prometheus 查询均成功，HPA 为 false，PDB disruptionsAllowed 为 1。当前 `enrolled=false`，尚缺 namespace 的 `ops-agent.io/enrolled=true` 接入标记，变更候选将被静态策略拒绝；此记录仅证明 Chat/上下文真实只读链路，不代表工单全链路或 PR8 沙箱/dry-run 通过。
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

## 你需要提供的环境信息

- Linux 服务器的发行版、CPU 架构、资源余量和现有容器运行时；已有 Docker/Podman 是否可用，不假定 master 安装了 Docker。
- 本机到服务器的局域网可达地址和管理方式。凭据保存在本地受保护配置中，不发送密码、私钥或 kubeconfig 内容到聊天。
- 实际 Kubernetes 版本、`social-network` 是否存在、原生准入 API 是否可用；是否可以创建专用测试 Deployment。
- PR7 本地账号与运行数据库角色的启用情况；完整 PR8 用户链路应使用正式 local 认证，不以 development 绕过作为验收。

可由你在服务器执行以下只读预检；提供必要的非敏感结果即可。未安装的命令直接说明不可用，不必立即安装或修改服务：

```bash
cat /etc/os-release
uname -m
nproc
free -h
command -v docker podman nerdctl
kubectl version -o yaml
kubectl get namespace social-network
kubectl api-resources --api-group=admissionregistration.k8s.io
```

## 实现顺序与交付判据

1. 持久校验任务、不可变报告、租约和恢复、版本绑定、权限及阶段门控；自动多候选转人工选择。
2. 远程沙箱 Runner、固定镜像与工具版本、调用认证和隔离测试；镜像摘要与能力版本写入报告。
3. 扩容/重启的等价 dry-run 适配与实时快照检查；重启校验对应固定注解补丁，不能假设展示命令支持 dry-run。
4. 生成和解释集群部署清单，预检后安装，完成真实沙箱及集群联调。
5. 对接选定候选的提交入口、人工分别启动沙箱和集群验证、`auto_validate` 的自动推进与报告展示。

缺少远程运行环境、准入保护或真实集群验证时，可以继续实现和测试其他组件，但不能声明 PR8 整体完成。dry-run 不持久化目标对象，不代表后续 Pod 调度、滚动健康或容量一定满足；这些限制及事实检查结果必须在报告中展示。
