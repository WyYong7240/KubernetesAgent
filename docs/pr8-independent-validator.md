# PR8 独立 validator：实现、凭据与集群部署

更新日期：2026-10-30。用户已确认 VALIDATOR_HTTPS_SMOKE_ALL_PASSED：真实专用 SA 身份下扩容/重启 server dry-run、幂等、请求与策略/目标绑定拒绝、越界拒绝、目标未变化，以及明确的无客户端证书 TLS 拒绝均通过。使用版本化主机探针 https-smoke-20261030-v2.py；服务镜像仍为 sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1。Pod 在 master 运行、PVC Bound。用户进一步确认 PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED，同 Pod Token 真实轮换通过；证书至少剩 7 天，服务端续期 oneshot 成功执行（NOT_DUE，发布当前 Secret），每日 timer 已启用。尚未真实重签服务端叶证书或验证集群内热更新；用户随后确认 recovery-smoke.py 运行成功，独立测试账本与子进程恢复验收通过；用户随后确认固定 NodePort 入口部署与完整 HTTPS 验收成功；Windows 带证书 LAN 访问已实测通过，严格无证书告警检查仍不确定。现有服务器沙箱及集群正式准入已通过的结果仍有效。控制面远程 adapter/Worker 尚未接通，PR8 整体未完成。

## 部署位置与两类凭据

推荐部署在集群中，使用 `k8sagentsystem/pr8-dry-run-validator` ServiceAccount。现有 namespace 范围的只读和 Deployment 主资源 PATCH 授权继续沿用，实际写入仍由已验收的准入规则拒绝。对象名称不限；首版只实现注册表中的扩容和固定注解滚动重启。

```mermaid
flowchart LR
    C[控制面验证 Worker] -->|mTLS：离线校验| S[Linux 沙箱 Runner]
    C -->|沙箱通过后，独立的 mTLS 请求| V[集群内 validator Pod]
    V -->|专用短期 ServiceAccount Token| K[Kubernetes API Server]
    K --> G[正式 dry-run、范围与字段准入]
```

- **Kubernetes API 凭据**：Pod 显式挂载 projected ServiceAccount Token，请求有效期 3600 秒，不指定猜测的 audience，使用 API Server 的默认 audience。kubelet 管理签发和轮换；validator 每次 API 请求重新打开 Token 文件与 CA 文件。没有长期 Token Secret、管理员 kubeconfig 或运行时 socket 挂载。`automountServiceAccountToken: false` 保持不变，显式投影是有意授权的唯一 API 凭据来源。
- **调用 validator 的 mTLS 凭据**：独立测试 CA 签发服务端和客户端叶证书。Pod 的 Secret 只含服务端证书/私钥和公开客户端 CA；CA 私钥、客户端私钥留在运维机。独立 CA 避免直接复用沙箱的签发权限。控制面最终只拿客户端证书/私钥及公开 CA，不拿 Kubernetes Token。

官方说明：kubelet 在 Token 达到 TTL 的 80% 或年龄超过 24 小时时主动请求轮换，应用负责重新加载；有效期可能受 API Server 配置调整，不能只按请求的 3600 秒断言实际过期时间。见 [ServiceAccount Token 投影与轮换](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/#serviceaccount-token-volume-projection)、[Projected Volumes](https://kubernetes.io/docs/concepts/storage/projected-volumes/#serviceaccounttoken)。

## 服务已经实现的行为

入口为 `POST /v1/dry-run/validate`，沿用 `ValidationInput` / `StageResult` 协议。固定监听 Pod 的 9444，单副本、串行请求、SQLite 持久台账；Deployment 使用 Recreate，持久卷须支持单写者及 SQLite 文件锁，不能扩成多副本共享同一台账。

1. 拒绝重复 JSON 键、非有限数字、错误阶段/attempt、超出 64 KiB 的请求及错误 binding_hash；集群和 namespace 必须匹配部署配置。
2. 检查可信本地操作策略、完整 operation_binding/注册表摘要、计划与上下文摘要格式、快照时间及目标绑定。按固定 builder 重建原始 PATCH 和预期 diff；方法、路径、Content-Type、查询参数、请求体及 expected_diff 全部须与提交内容一致，不能追加字段或传入任意 kubectl、URL、Shell、环境变量。
3. 使用专用真实身份读取正式两条 Policy/Binding，比对镜像内审核清单，检查当前 observedGeneration、无类型警告、无删除标记，并确认 bootstrap Binding 不存在。新增 `50-guard-reader.yaml` 只授予这几个名称的 GET，不授予 list 或修改准入的权限。
4. 实时读取目标 Deployment、namespace 接入标签、完整且有上限的 HPA/PDB/ResourceQuota/LimitRange 列表。分页未取完、读取失败或未知事实均阻断。检查 UID/resourceVersion、旧副本数、活动 RollingUpdate、扩容边界/HPA，以及重启多副本、匹配 PDB 的状态代次和 disruptionsAllowed。
5. 仅向固定的 apps/v1 Deployment 主资源提交 merge PATCH，始终带 `dryRun=All`、`fieldValidation=Strict` 和目标 UID/resourceVersion。直接 HTTPS、不读终端代理、不跟随重定向、不自动重试 PATCH。
6. 对比预期 merge 后完整对象与 API 响应，只忽略根 metadata.generation/managedFields；再次读取目标与安全事实、准入保护，发生并发变化即不通过。报告只输出摘要和固定错误码，不输出对象正文、Token、请求头或 Kubernetes 错误原文。
7. 同 validation_id 不同绑定拒绝；成功缓存最多 60 秒，重试仍重读实时事实和保护，不能用旧报告掩盖变化。台账中 RUNNING 在重启后标记 INTERRUPTED，同任务不重发 PATCH。失败、缓存过期或中断后，需要控制面撤回并重新提交新的 validation_id；不能通过改变 attempt 强制重跑旧任务。

报告中的 plan_hash/context_hash 是调用方通过 mTLS 提交、并被 binding_hash 绑定的标识。validator 没有控制面数据库和完整候选，不能独立重新计算原计划的全部语义摘要；控制面仍负责候选选择、完整计划摘要、上下文有效期及沙箱先后顺序，远程 adapter 必须严格核对返回绑定。自哈希不是签名，也不能代替客户端认证。

首版存在 ResourceQuota 或 LimitRange 时返回 `quota_or_limitrange_requires_review`，不会虚报配额已通过。原因是 Deployment dry-run 不创建 Pod，不能证明将来创建的 Pod 会通过资源默认值、配额及其他 Pod 准入。后续如支持非空约束，需要独立设计 Pod 级资源评估，不能直接把 Deployment dry-run 成功当作证明。即使通过，也不证明调度、滚动重启健康或容量预留。见 [Kubernetes dry-run 语义](https://kubernetes.io/docs/reference/using-api/api-concepts/#dry-run)。

## 部署文件

| 文件 | 用途 |
| --- | --- |
| `server/pr8_validator/` | 固定验证逻辑、API 传输、mTLS 服务和凭据轮换探针 |
| `deploy/pr8-validator/Dockerfile` | 独立最小镜像；只有 Python/pydantic/dotenv/PyYAML 和所需纯模块 |
| `50-guard-reader.yaml` | 新增准入完整性 GET 权限 |
| `60-runtime.yaml` | ConfigMap、PVC、单副本 Deployment、ClusterIP Service 的模板 |
| `prepare.py` | 强制 digest 镜像，选定 StorageClass 后生成可审核清单，不执行 apply |
| `bundle.py` | 按固定文件白名单打包源码与逐文件 SHA256，不包含 .env、数据库、证书或密钥 |
| `pki.py` | Linux 运维机签发/更新独立测试证书，安全发布服务端 Secret |
| `pr8-validator-tls-renew.service/.timer` | 可选的宿主机服务端叶证书每日续期检查 |
| `https-smoke.py` | 通过服务真实专用身份验收，管理员 kubectl 只读取配置/测试对象 |

新代码尚未上传服务器。建议同步上述两个目录以及当前源码；构建最小依赖还包括 `app/__init__.py`、`app/operations/{__init__,registry,policy}.py`、`app/policy/schemas.py`、`app/context/config.py`、`app/core/config.py`、`app/validation/contracts.py`、`server/__init__.py`、`deploy/pr8-cluster/{20-dry-run-scope,25-deployment-fields}.yaml`。Dockerfile 会创建轻量包初始化文件，不会复制整个控制面。PKI 目录不在源码目录，不能加入镜像。

## 第一批：只读确认存储和镜像分发

在服务器源码目录执行，先提供这些公开输出，再确定镜像的可拉取位置、节点分发和 PVC 配置：

```bash
cd /root/WuYong/k8sAgentSystem
kubectl get nodes -o wide
kubectl get storageclass
kubectl -n k8sagentsystem get pvc
```

`60-runtime.yaml` 需要 1Gi RWO PVC，默认使用集群默认 StorageClass；没有默认类会 Pending，不能以 emptyDir 替代台账持久化来宣称恢复验收通过。选用支持 SQLite 锁语义的卷；多节点挂载、故障迁移及存储自身可靠性仍需实际确认。

### 2026-10-29 已确认的部署选择

用户实测：13 个节点全部 Ready，master 为 192.168.3.221/containerd 2.1.0；默认 StorageClass 为 `local-path`，provisioner `rancher.io/local-path`，`WaitForFirstConsumer`，reclaimPolicy `Delete`，不支持在线扩容；目标 namespace 尚无 PVC。用户另确认上次沙箱镜像是在服务器配置 BuildKit 镜像源后构建成功，因此沿用该构建链路。

本次首轮选择 master 节点部署单副本 validator、该节点本地持久卷和本地镜像。调度前须查询实际 `kubernetes.io/hostname` 标签及 taints，再通过 prepare.py 的 `--node-hostname` 指定真实标签；仅按需容忍 control-plane/master 的 NoSchedule taint，不增加任意 taint 的通用容忍。**不使用 nodeName**：它会绕过调度器，影响 WaitForFirstConsumer 的卷供给。见 [Kubernetes StorageClass 延迟绑定](https://kubernetes.io/docs/concepts/storage/storage-classes/#volume-binding-mode)。

该选择无需将镜像分发到所有 worker。镜像先在独立的 `pr8-validator-build` containerd namespace 构建，后续经导出/导入、实际 manifest digest 和 CRI 查询核对后，登记到 master 的 `k8s.io` namespace，渲染时使用 `--local-image`（imagePullPolicy=Never）。不能把 pr8-sandbox/pr8-validator-build 中的存在当作 kubelet 已能使用，也不能只依赖 nerdctl 的 RepoDigests 显示。镜像导入/CRI 核对仍待构建后的真实输出确认。

local-path 的台账仍绑定存储节点，Pod 重建可以重用 PVC，但不能自动迁移数据到另一节点；master 故障期间会不可用。本轮不构成 HA 或存储灾难恢复验收。不要通过删除 PVC 来重启服务，当前 Delete 回收策略会触发数据回收；1Gi 是请求值，不代表本轮已验证磁盘写入硬限制。见 [local-path-provisioner 存储说明](https://github.com/rancher/local-path-provisioner#readme)。

本地源码包可生成到 dist/，只含本服务构建和部署所需的白名单文件，附 `PR8-VALIDATOR-SOURCE-SHA256.json`。上传服务器后在现有项目目录解包，再复用已配置的 BuildKit 镜像源：

```bash
cd /root/WuYong/k8sAgentSystem
tar -xzf /root/pr8-validator-source-20261029.tar.gz -C /root/WuYong/k8sAgentSystem

sudo nerdctl --address /run/containerd/containerd.sock --namespace pr8-validator-build build \
  --build-arg BASE_IMAGE=docker.io/library/python@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159 \
  -f deploy/pr8-validator/Dockerfile -t docker.io/library/pr8-validator:1 .

sudo ctr --address /run/containerd/containerd.sock --namespace pr8-validator-build images list
kubectl get node master -o jsonpath='{.metadata.labels.kubernetes\.io/hostname}{"\n"}{.spec.taints}{"\n"}'
```

基础镜像摘要沿用已确认的 Python 3.12 镜像。构建成功后先反馈镜像清单及 master 标签/taints；此步没有安装 Secret/PVC/Pod，也不修改现有沙箱服务或集群准入。后续渲染参数为实际 digest、`--storage-class local-path --node-hostname 实测标签 --local-image`，存在对应控制面 NoSchedule taint 时加 `--tolerate-control-plane`。

### 镜像已构建：下一步导入 CRI

用户输出确认 `pr8-validator-build` 中 docker.io/library/pr8-validator:1 的实际 target 为 Docker v2 manifest `sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1`，linux/amd64、48.8 MiB；master 的 hostname 标签值为 master，taint 为 node-role.kubernetes.io/control-plane:NoSchedule。因此后续渲染参数已确定为 `--storage-class local-path --node-hostname master --tolerate-control-plane --local-image`，但仍需先确认 CRI 可按完整摘要引用读取镜像。

下一批命令先在构建 namespace 为已核对的镜像添加完整摘要名称，再按这个名称导出/导入，避免依赖 nerdctl RepoDigests 的名称解析。此命令没有镜像拉取或工作负载执行：

```bash
sudo ctr --address /run/containerd/containerd.sock --namespace pr8-validator-build images tag \
  docker.io/library/pr8-validator:1 \
  docker.io/library/pr8-validator@sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1

sudo ctr --address /run/containerd/containerd.sock --namespace pr8-validator-build images export \
  --platform linux/amd64 /root/pr8-validator-e907ba6e56aa.tar \
  docker.io/library/pr8-validator@sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1

sudo ctr --address /run/containerd/containerd.sock --namespace k8s.io images import \
  --platform linux/amd64 /root/pr8-validator-e907ba6e56aa.tar

sudo ctr --address /run/containerd/containerd.sock --namespace k8s.io images list

sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock \
  --image-endpoint unix:///run/containerd/containerd.sock inspecti \
  docker.io/library/pr8-validator@sha256:e907ba6e56aa3e02d3f31f020a5bb96bd07612e63878778e3984466d31c9d3f1 \
  | python3 -c 'import json,sys; s=json.load(sys.stdin)["status"]; print(json.dumps({k:s.get(k) for k in ("id","repoTags","repoDigests","size")},indent=2))'
```

反馈导入后的 ctr 清单及 CRI 摘要信息；ctr 对该完整名称的实际 DIGEST 必须与构建结果相等，CRI 也必须可按该完整名称解析。CRI status.id 通常是配置对象摘要，不要求它与 manifest digest 相等。crictl 不存在、查不到镜像、导入摘要变化等情况先处理，不改用 tag 部署。

2026-10-29 用户随后提供实际导入结果：该完整摘要名称已在 k8s.io 中登记，target digest 与构建结果一致，label 为 io.cri-containerd.image=managed；CRI ImageStatus 成功，repoDigests 包含该完整名称，size=51134156，UID=65534，配置摘要为 sha256:62d271f868edacc05af286430b59f17584192417be4ec9851f9ddfc31319f439。repoTags 为空符合只导入完整摘要名称的结果，不需要另加可变 tag。crictl 的 DEBUG 输出不表示失败；后续无需反复输出完整镜像历史。

已按该实际 digest、local-path、master、对应 NoSchedule 容忍及 Never 拉取策略渲染本地公开清单 `dist/pr8-validator-runtime-master-e907ba6e.yaml`，并核对固定身份、显式 Token 投影和无 hostPath。它不含 Secret 数据，可上传为服务器 `/root/pr8-validator-runtime-master-e907ba6e.yaml`，无需在服务器安装 PyYAML 来重新渲染。

下一批实际操作是安装新增 GET 授权、执行 `pki.py init --publish` 签发并发布专用服务端 Secret，看到 PR8_VALIDATOR_TLS_SECRET_UPDATED 后 apply 上述具体 runtime 文件，再检查 rollout、Pod 所在节点、PVC Bound 及服务日志。Pod/PVC/凭据尚未视为部署成功；Kubernetes API 真实认证、HTTPS 校验和 Token 轮换仍需后续验收。服务端证书续期 timer 留到首次 HTTPS 验收通过后启用。

镜像须有可由调度节点拉取的 registry 地址和 digest，或已安全导入所有可能调度节点的 containerd `k8s.io` namespace。此前沙箱镜像只在服务器 `pr8-sandbox` namespace，不能认为 Pod 已能使用；BuildKit 自有 OCI worker 也不自动复用该镜像缓存。构建继续采用此前已验证的网络/镜像来源方案，传入批准的 Python 3.12 BASE_IMAGE digest，不能盲目重试此前不通的 Docker Hub 直连路径。

下面各阶段是**后续部署步骤**，不要在镜像/存储尚未就绪时整段执行；不要 apply 整个 `deploy/pr8-cluster` 目录或重新绑定 bootstrap 锁。

## 第二批：部署专用凭据与工作负载

确认正式保护仍处于验收后的状态，先只安装新增 GET 授权：

```bash
kubectl apply --server-side --field-manager=pr8-validator-bootstrap \
  -f deploy/pr8-validator/50-guard-reader.yaml
```

在现有管理员上下文的 Linux 运维机首次创建独立测试 PKI 并发布 Secret。目录 0700、文件按 umask 0077 创建；脚本不打印私钥/Secret。CA 有效期 365 天，叶证书 14 天。脚本若发现已有 PKI 会拒绝覆盖。

```bash
sudo /usr/bin/python3 deploy/pr8-validator/pki.py init --publish
```

脚本使用 `kubernetes-admin@kubernetes` 运维上下文安装 Secret；这份管理员 kubeconfig 留在宿主机，不挂给 Pod。Secret 中没有 CA 私钥、客户端私钥或 Kubernetes Token；这些密钥不得粘贴到聊天。

渲染真实 digest 清单（`prepare.py` 需要 PyYAML，可用项目 Python 环境；`pki.py` 仅需 stdlib/openssl/kubectl）。以下 IMAGE/StorageClass 是占位，必须换成第一批确认的值：

```bash
python3 deploy/pr8-validator/prepare.py \
  --image 'REGISTRY/PR8_VALIDATOR@sha256:REAL_MANIFEST_DIGEST' \
  --storage-class 'ACTUAL_STORAGE_CLASS' \
  --output /root/pr8-validator-runtime.yaml
```

配置中的默认 policy 对应 `pr8-default-v1`、当前 cluster_id 和 namespace。如果控制面使用自定义 OPERATION_POLICY_FILE，必须把其**公开策略内容**同步到 ConfigMap，不能放宽服务端策略迁就摘要。准备好后审核渲染文件，再执行指定文件 apply：

```bash
kubectl apply --server-side --field-manager=pr8-validator-bootstrap \
  -f /root/pr8-validator-runtime.yaml
kubectl -n k8sagentsystem rollout status deployment/pr8-dry-run-validator --timeout=180s
kubectl -n k8sagentsystem get pods -l app.kubernetes.io/name=pr8-dry-run-validator -o wide
kubectl -n k8sagentsystem logs deployment/pr8-dry-run-validator --tail=30
```

readiness 只验证本地凭据可读取、未临近过期及证书/配置可加载；API 认证和正式保护检查发生在实际任务中，Ready 不能替代 HTTPS 验收。凭据失效/读取失败会阻断，不回退到管理员或旧 Token。

2026-10-29 用户提供运行结果：Pod `pr8-dry-run-validator-7b849fd48c-s9nsx` 位于 master，Pod IP 10.60.134.20，1/1 Running、0 重启；PVC `pr8-validator-ledger` 已 Bound 至 `pvc-4c59d965-858f-41f9-a63c-eb7193a6439c`，1Gi/RWO/local-path；日志为 PR8_VALIDATOR_READY。实际挂载和本地就绪路径已通过，尚不能据此宣布专用 Token 的 API 认证、完整 dry-run 或自动续期通过。

## 第三批：真实专用身份验收

2026-10-30 验收通过：用户运行版本化新版探针，依次确认 authenticated_tls_and_request_gate、scale/restart_real_identity_server_dry_run、两类 idempotent_retry、tampered_binding_hash、extra_patch、missing_dryrun、stale_target、policy_digest、idempotency_conflict、out_of_scope 的拒绝、final_target_unchanged、mtls_client_certificate_required，最终输出 VALIDATOR_HTTPS_SMOKE_ALL_PASSED。以下排查记录保留为历史；该结果证明实际 HTTPS 服务到 API 的专用身份 dry-run 路径，不替代后续 Token/证书续期、持久恢复或控制面 Worker/UI 接入。

2026-10-30 后续日志确认：用户再次运行的脚本仍以 mtls_client_certificate_required 开头、入口位于第 203 行，属于调整前版本；同期 port-forward 明确出现 connection reset by peer，随后 lost connection to pod，转发通道退出。不能把通道退出后的 EOF 归因于证书本身。已生成不同文件名的主机探针副本 `dist/pr8-validator-https-smoke-20261030-v2.py`，内容与当前源码完全一致，SHA256 为 `6c5ddc07a278cc6025b3f5159d25c2006f9da4c3ba02d6e90f2a4a55b06105fc`。应上传为服务器仓库内 `deploy/pr8-validator/https-smoke-20261030-v2.py`（保持该目录以解析项目根），校验后重开 port-forward，并显式运行此新文件名；不再依赖原同名文件覆盖是否成功。完整验收仍待结果。

2026-10-30 连接排查更新：用户通过全新 loopback port-forward，使用专用 CA/client 证书执行 curl，收到 `{"error":"request_rejected"}` 与 HTTP 400；同一 Pod 持续 1/1 Running、0 重启。已确认带证书的真实 TLS 和空请求拒绝，尚未确认完整 dry-run。原探针把无证书 POST 的 EOF/reset 也计作 mTLS PASS，并在其后遇到带证书握手 EOF；缺少当时转发日志，不能断言服务器故障或证书失效。主机探针现改为先带证书确认 HTTP 400，再进行业务验收，最后单独检查无证书 TLS；该检查在握手后只读取 TLS 告警，不发送 HTTP 数据，只有明确 `TLSV13_ALERT_CERTIFICATE_REQUIRED` 才通过，EOF/reset/其他握手错误均报结果不确定。真实回环测试复现了旧无证书 HTTP 写入可能只看到连接重置的行为；当前脚本及真实 HTTPS 回归共 16 项通过。需再次同步新版 https-smoke.py 并刷新临时端口转发，不修改服务端镜像或重建 Pod。

主机验收脚本已调整为标准库加纯操作注册表，不再导入 pydantic、dotenv 或控制面包初始化，适配此前的服务器 Python 3.10。同步新版 `deploy/pr8-validator/https-smoke.py` 到同一路径即可；此更改只涉及主机探针，不重建或重启 validator 镜像。原源码归档内的旧探针不能替代此更新。已以独立进程阻止第三方应用依赖导入，对照实际 OperationPolicy/CommandSpec/builder/必需检查集合核对生成协议，并将生成的扩容/重启请求交给独立 Validator（模拟 API）完整校验，8 项专项回归通过。

先记录同 Pod 的 Token 轮换基线并尝试真实 API 认证：

2026-10-30 实测发现原镜像内探针使用 `Path.open(opener=...)`，在 namespace API GET 成功后保存基线时报 TypeError。源码已改用支持 opener 的内置 `open()`，保留新建文件 0600 权限；新增基线写入、同 Pod 轮换、拒绝未轮换/换 Pod 及 API 失败不写基线的回归，validator 主测试文件共 53 项通过。将修复后的 `server/pr8_validator/credential_probe.py` 上传至服务器仓库同一路径，使用下列 stdin 执行方式；当前 e907ba6e 镜像内模块仍为旧版，不要继续使用 `-m ...credential_probe`。此方式不修改容器文件、不重建或重启 Pod，后续正常镜像更新时纳入修复。

```bash
cd /root/WuYong/k8sAgentSystem
kubectl -n k8sagentsystem exec -i deployment/pr8-dry-run-validator -- \
  /usr/local/bin/python - record < server/pr8_validator/credential_probe.py
```

预期 PROJECTED_CREDENTIAL_BASELINE_RECORDED_API_AUTHENTICATED。该命令由运维管理员 exec，进程内使用 Pod 自己的投影 Token 只 GET 指定 namespace；不输出凭据。后续不要重复 record 覆盖基线或重建 Pod，否则需重新建立轮换测试基线。

初次使用 ClusterIP，先不开放 LAN 入口。在服务器另一个终端保持运行：

```bash
kubectl -n k8sagentsystem port-forward --address 127.0.0.1 \
  service/pr8-dry-run-validator 19444:9444
```

在源码终端使用项目 Python 和专用客户端证书执行：

```bash
sudo /usr/bin/python3 deploy/pr8-validator/https-smoke.py \
  --cert-dir /root/pr8-validator-pki
```

预期 `VALIDATOR_HTTPS_SMOKE_ALL_PASSED`。包括 mTLS 拒绝无客户端证书、合法扩容/重启、绑定报告和幂等、重封哈希后的额外 PATCH/缺 dryRun/过期目标/策略摘要篡改、任务冲突/越界拒绝及目标前后未变化。合成计划只用于服务验收，不向工作单数据库写入通过状态，也不替代完整 Worker/UI 联调。

本轮不重发非 dry-run 工作负载写入探针；该路径已由前一轮准入验收覆盖。这里所有 Deployment PATCH 都由服务以真实 SA Token 且带 dryRun 发送。新增 guard-reader 不扩展工作负载写权限。

真实 Token 轮换需要保持**同一个 Pod**运行足够时间。如果前面尚未记录基线，先执行一次以下命令；已记录成功时不要重复覆盖：

```bash
kubectl -n k8sagentsystem exec -i deployment/pr8-dry-run-validator -- \
  /usr/local/bin/python - record < server/pr8_validator/credential_probe.py
```

等待 kubelet 实际投影更新后再次检查（请求 1 小时 TTL 时可先在约 50–70 分钟后检查；以实际结果为准）：

```bash
kubectl -n k8sagentsystem exec -i deployment/pr8-dry-run-validator -- \
  /usr/local/bin/python - check < server/pr8_validator/credential_probe.py
```

预期 `PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED`；未轮换会明确报错，Pod UID 变化也会报错，避免把重建 Pod 误当续期。探针台账只存单向 Token 指纹和 Pod UID，不输出 Token/指纹；探针本身只向 API GET 指定 namespace。`kubectl exec` 是运维管理员执行，validator 的 SA 没有 pods/exec 权限。随后再跑一次 HTTPS smoke，证明服务链路在轮换后继续工作。

## mTLS 叶证书续期

服务每个新 TLS 连接重新读取完整 Secret 文件，使用目录挂载而非 subPath。Secret 投影更新有传播延迟；新旧文件短暂不一致或证书链错误会拒绝连接，不降级到明文。当前是短连接，续期后验收新连接证书和请求，不以旧连接成功代替。

手工服务端续期/发布（剩余有效期大于 7 天时不重签，但仍可重新发布当前 Secret）：

```bash
sudo /usr/bin/python3 deploy/pr8-validator/pki.py renew-server --publish
```

确认首次签发、实际认证和上述发布成功后，可在当前运维机安装**可选**每日 timer。它由 root 使用现有管理员上下文只执行脚本指定的 Secret 更新，CA 私钥仍留宿主机；这不是 validator Pod 的 API 身份，也不把管理员凭据授予服务。该运维续期进程具有管理员上下文的信任级别，若不接受其长期在线签发方式，可保留人工续期或后续接入已有证书系统，不要把 CA 私钥挂入 Pod。

```bash
sudo install -m 0644 deploy/pr8-validator/pr8-validator-tls-renew.service /etc/systemd/system/
sudo install -m 0644 deploy/pr8-validator/pr8-validator-tls-renew.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start pr8-validator-tls-renew.service
sudo systemctl enable --now pr8-validator-tls-renew.timer
sudo systemctl list-timers pr8-validator-tls-renew.timer --no-pager
```

客户端证书不会被服务端 timer 自动分发到控制面；到期前在运维机执行 `pki.py renew-client`，再通过既有安全传输方式替换控制面自己的 client.crt/client.key，保持私钥目录 ACL。执行 `pki.py check` 检查服务端和客户端是否至少剩 7 天。CA 少于 30 天时脚本停止自动续期，需要显式规划双信任过渡；本版不声称完成 CA 自动轮换。丢失 CA 私钥时不能静默重建同名 CA。

2026-10-30 用户确认：PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED、PR8_VALIDATOR_CERTIFICATES_VALID_FOR_AT_LEAST_7_DAYS。15:06:37 CST 的 systemd oneshot 输出 PR8_VALIDATOR_SERVER_NOT_DUE、PR8_VALIDATOR_TLS_SECRET_UPDATED，进程成功退出；timer 已启用，下次计划 2026-10-31 00:04:52 CST。这是同 Pod Token 轮换，以及证书检查/当前 Secret 发布/调度安装的真实结果，不代表已经测试叶证书重新签发或集群内新证书热加载。

## 独立测试账本与进程恢复验收

新增 `deploy/pr8-validator/recovery-smoke.py`，只在现有 validator Pod 内通过 stdin 执行，无需放进镜像或安装主机 Python 依赖。上传同一路径后在服务器项目目录运行：

```bash
cd /root/WuYong/k8sAgentSystem
kubectl -n k8sagentsystem exec -i deployment/pr8-dry-run-validator -- \
  /usr/local/bin/python - < deploy/pr8-validator/recovery-smoke.py
```

探针使用运行镜像内的 Validator/固定 builder、实际 projected SA Token 和实际准入规则；只对 pr8-test-web 做两次合法扩容 server dry-run。在现有 ledger PVC 内创建唯一 recovery-probe-* 目录和独立 SQLite，既不打开正式账本也不终止 PID 1 或重建 Pod。先验证完成结果在独立测试进程重启后被复用，不再次 PATCH；再在 API 已返回成功、账本仍为 RUNNING 的边界强杀探针自己创建的子进程，重新构造 Validator，要求台账为 INTERRUPTED、返回 previous_attempt_interrupted，并以持久计数确认不重复 PATCH。全程目标必须前后完全一致；成功时只删除该唯一测试目录，失败时保留目录路径供排查并停止自有子进程。

本地新增 5 项回归通过，其中一个使用真实独立 Python 子进程、SQLite 文件和强制终止，跨进程验证完成缓存、中断恢复与正式测试账本未改变；该测试 API 为模拟，不等同于实际集群验收。2026-10-30 用户确认实际运行成功。本探针不验证 Pod/节点重启、local-path 数据迁移或 HA，也不通过破坏正式账本制造故障。通过后再使用版本化 HTTPS 探针复核轮换与 Secret 发布后的服务链路。

## 固定 LAN 入口（服务器与 Windows 带证书访问通过）

2026-10-30 用户确认恢复探针运行成功。随后只读预检显示 30444 未被现有 Service 占用，k8sagentsystem 无现有 NetworkPolicy。准备使用 `https://192.168.3.221:30444/v1/dry-run/validate`，继续使用已签发的 validator CA/client 证书，服务端 SAN 已含该 IP。无需修改 Deployment 或重建镜像。

`70-lan-ingress.yaml` 只选择 validator Pod 的 TCP 9444 入站，允许 192.168.3.0/24；不设置 egress，不影响 Token/API 请求或 namespace 中的其他 Pod。`80-lan-service.yaml` 将现有 Service 改为 NodePort 30444，externalTrafficPolicy=Local；当前 Pod 固定 master，该节点为固定入口，其他无本地 endpoint 节点不承担转发。Local 保留外部来源 IP，见 [Kubernetes 来源 IP 官方说明](https://kubernetes.io/docs/tutorials/services/source-ip/)。这不是多节点 HA，PVC/local-image/master 调度约束继续有效。

NetworkPolicy 是叠加允许规则，所在节点流量有特殊处理，且 Service NAT 的处理顺序与插件有关；源地址限制需要用实际 LAN/非 LAN 访问验证，不能仅凭清单宣称所有边界均已阻断。现有 Calico 全局策略也可能影响结果。见 [Kubernetes NetworkPolicy 官方说明](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。mTLS 始终为服务入口强制认证，不因来源在 LAN 而免认证。

上传两份清单到服务器同一路径。先应用入站策略，成功后再发布 NodePort，沿用原 runtime 的 field-manager，避免对现有 Service 字段引入无谓 SSA 冲突：

```bash
kubectl apply --server-side --field-manager=pr8-validator-bootstrap \
  -f deploy/pr8-validator/70-lan-ingress.yaml
kubectl apply --server-side --field-manager=pr8-validator-bootstrap \
  -f deploy/pr8-validator/80-lan-service.yaml
kubectl -n k8sagentsystem get service pr8-dry-run-validator -o wide
kubectl -n k8sagentsystem get networkpolicy pr8-validator-lan-only
```

若第一步出错，不执行第二步。若 SSA 冲突，先核对实际字段 owner，不使用 force-conflicts。后续重应用旧 60-runtime.yaml 会将 Service 改回 ClusterIP，升级时需保留 LAN overlay，不能盲目 apply 整个目录。

主机 HTTPS 探针新增 --host 参数；已生成不同名称的副本 `dist/pr8-validator-https-lan-20261030.py`，应上传到服务器 `deploy/pr8-validator/https-smoke-lan-20261030.py`。之后在服务器直接测试 NodePort，无需 port-forward：

```bash
sudo /usr/bin/python3 deploy/pr8-validator/https-smoke-lan-20261030.py \
  --host 192.168.3.221 --port 30444 --cert-dir /root/pr8-validator-pki
```

期望 VALIDATOR_HTTPS_SMOKE_ALL_PASSED。这也复核 Token 轮换/当前 Secret 发布后的实际服务链路，但服务器自身访问不能替代 Windows LAN 访问。

Windows 仅需公开 ca.crt、客户端 client.crt 和客户端 client.key，分别从运维机 validator 专用 PKI 目录安全传至 `%USERPROFILE%/.k8sagent/pr8-validator`，限制该目录 ACL 为当前用户和 SYSTEM。不复制 ca.key、server.key、Kubernetes Token 或管理员 kubeconfig，也不要混用 sandbox 的独立 CA。文件准备后运行本地仓库脚本：

```powershell
& "D:\Anaconda\envs\k8sAgentSystem\python.exe" `
  "D:\CodeRepo\Python\KubernetesAgent\deploy\pr8-validator\endpoint-smoke.py" `
  --cert-dir "$env:USERPROFILE\.k8sagent\pr8-validator"
```

该脚本默认只检查固定 LAN HTTPS 的带证书空请求 HTTP 400 和 request_rejected，期望 VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED；不调用 kubectl，不加载集群凭据，不声称完成 Windows 发起的真实任务/Worker/UI 验收。可选 --check-no-client 仍严格要求明确 certificate-required 告警，成功后额外输出 VALIDATOR_LAN_TLS_SMOKE_ALL_PASSED；EOF/reset/正常读到空字节均不能作为该项通过证据。相关主机协议与真实回环 HTTPS 回归共 16 项通过，包括非默认主机名和该入口探针的实际 TLS 请求。2026-10-30 用户确认固定入口部署与服务器直接 HTTPS 验收成功。Windows 专用证书目录 C:/Users/25189/.k8sagent/pr8-validator 已在本机创建，禁用 ACL 继承并仅授予当前用户和 SYSTEM 权限，已核验规则；随后用户已交付客户端证书/公开 CA。本机实际复现：带证书的 TLS 1.3 与 TLS 1.2 均得到 HTTP 400；无证书 TLS 1.3 只读到 EOF，TLS 1.2 得到连接重置，均未得到明确告警。已将 Windows 入口探针的默认结果限定为带证书访问，严格无证书检查改为可选且保留原判定。16 项相关回归通过后，本机实际执行新版探针得到 VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED（退出码 0）。Windows 证书交付及带证书直连已确认，严格反向告警和非 LAN 拒绝仍未确认；没有修改服务端 TLS 要求。

## 验收状态与后续

本地已有 53 项 validator 测试通过：固定语义/真实事实/准入完整性、幂等与持久中断、模拟投影 Token 替换、真实回环 HTTPS 的客户端证书拒绝与服务证书热加载、API HTTPS 的新 Token 重读和 CA 校验、精简镜像模块导入，以及本地镜像/节点选择不绕过延迟卷绑定。随后标准库主机验收探针新增 8 项协议/依赖/服务交互回归通过。另与既有 bootstrap/admission/validation/operations 回归一并通过；这些不是 Kubernetes 真实凭据验收。

StorageClass 已确定使用 local-path，用户已完成镜像构建、master 节点 CRI 导入核对及 Pod/PVC 部署就绪；完整 HTTPS dry-run、同 Pod 真实 Token 轮换、服务端证书续期任务首次执行及 timer 安装已通过。用户已确认独立测试账本与子进程持久恢复验收成功；后续证书重新签发/投影热加载仍待验证。用户已确认固定 HTTPS 入口与 LAN 入站清单部署、服务器直接 HTTPS 验收成功；Windows 客户端证书交付与带证书 LAN 访问已实测通过。下一步接入远程 adapter 并调整 Worker 超时/租约，再完成真实任务和 UI 到 `DRY_RUN_PASSED`。初次验收使用 ClusterIP/临时 port-forward，现已补齐固定 NodePort 和 Windows 带证书直连；真实 Worker/UI 仍待接入。审批与实际修复执行继续留给后续 PR。
