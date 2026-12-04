# PR8 集群侧准备

2026-10-30 Windows 客户端证书已交付，实际带证书 LAN 访问 HTTP 400 通过；本机运行修正后的入口探针得到 VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED。Windows 无证书连接只有 EOF/reset，严格告警检查未通过，不归因于证书失效，也不放宽服务端认证。控制面远程 adapter 和 Worker/UI 仍未接通。

2026-10-30 固定 NodePort 入口部署与服务器直接 HTTPS 验收已获用户确认成功，下一步将 validator 客户端证书/公开 CA 交付 Windows 控制面并验证真实 LAN 访问。Windows 专用目录已创建并限制为当前用户和 SYSTEM；尚未交付证书，不代表控制面 adapter 或 Worker/UI 已接通。

2026-10-30 恢复验收通过（用户确认成功）。固定入口预检显示 30444 未被 Service 占用、k8sagentsystem 无 NetworkPolicy；已准备 NodePort 30444/Local 与 LAN 入站策略及探针，待实际部署。控制面 Windows 客户端证书交付和直接 LAN 访问尚未确认，详见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 后续确认：同 Pod Token 实际轮换认证通过；服务端证书检查/当前 Secret 发布成功，每日续期 timer 已启用。叶证书重新签发热加载尚未实测。下一步通过 Pod 内独立测试账本和子进程执行持久恢复验收，无需重启正式服务；探针与命令见 [独立 validator](pr8-independent-validator.md)。

2026-10-30 最新进度：独立 validator 已实际部署，master Pod 运行且 ledger PVC Bound；专用投影 Token 的 namespace GET 与基线保存通过。用户进一步确认 VALIDATOR_HTTPS_SMOKE_ALL_PASSED，涵盖实际 SA 身份的 scale/restart dry-run、幂等、异常与越界拒绝、目标未变化和 mTLS 无证书拒绝。下文尚未签发/安装的描述为较早准备记录。当前待验收同 Pod Token 轮换、证书续期任务及持久恢复，再接固定远程入口和控制面 Worker/UI。详见 [独立 validator](pr8-independent-validator.md)。

更新日期：2026-10-29。用户已确认 ADMISSION_SMOKE_ALL_PASSED：合法扩容/重启 server dry-run 成功，实际写入、字段越界、跨 namespace、子资源及非白名单资源 PATCH 均拒绝，测试 Deployment 前后完全不变。正式 Policy/Binding 与 namespace 范围的受限 PATCH 授权保持生效；临时锁 Binding 已移除，Policy 保留且未绑定。独立 validator 的集群内服务、投影短期 Token、mTLS 续期工具和部署清单已本地实现，见 [独立 validator 部署](pr8-independent-validator.md)；尚未签发其凭据、安装新服务或接通控制面。服务器沙箱已通过本机、LAN 与子 Runner 崩溃恢复测试，服务 enabled/active；PR8 整体仍未完成。

## 1. 目标和边界

独立 validator 重读 Kubernetes 实时事实，校验目标 UID/resourceVersion 和固定请求，提交主资源 merge PATCH，显式指定 dryRun=All、fieldValidation=Strict，核对返回差异与目标未持久化本次变更的证据。按用户 2026-10-29 确认，目标范围为整个 k8sagentsystem namespace 中符合动作白名单的资源，不按对象名称限制。当前注册表只实现 Deployment 扩容与固定 restartedAt 注解重启，因此本批覆盖该 namespace 内全部 Deployment；pr8-test-web 仅是验收样例。以后扩展白名单资源/动作时，同步更新注册表、准入与 RBAC，不能仅放开任意资源/字段替代动作实现。

凭据仅交给 validator，不进入无网络沙箱镜像或容器。现有诊断 MCP 保持只读。集群验收完成后还需接通控制面 adapter 和真实任务/UI，PR8 停在 DRY_RUN_PASSED，不提供实际执行入口。

RBAC 对 dry-run 和普通写入使用相同的授权规则，因此必须增加准入保护。策略按 validator 精确身份匹配，拒绝实际写入，并限制资源、namespace、目标、子资源与字段。主资源 PATCH 在准入中按 UPDATE 处理；不能把准入 operation 配成 PATCH。身份没有修改 RBAC、准入策略或冒充其他用户的权限。

官方依据：[ValidatingAdmissionPolicy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)、[API concepts / dry-run](https://kubernetes.io/docs/reference/using-api/api-concepts/#dry-run)。原生策略自 Kubernetes 1.30 稳定；实施时以实际集群版本的 API schema 和服务端校验为准，不使用后续版本才支持的特性。策略需同时有 Policy 与 Binding，拒绝模式使用 Deny；API discovery 成功不能替代真实生效验收。

## 2. 第一轮只读预检

在已有管理 kubeconfig 的服务器终端执行。命令不读取 Secret 内容，不输出 token、证书私钥或完整 kubeconfig；auth can-i 只检查权限，不执行对应的创建操作。

```bash
kubectl config current-context
kubectl version -o yaml
kubectl api-resources --api-group=admissionregistration.k8s.io

kubectl auth can-i create validatingadmissionpolicies.admissionregistration.k8s.io
kubectl auth can-i create validatingadmissionpolicybindings.admissionregistration.k8s.io
kubectl auth can-i create serviceaccounts -n k8sagentsystem
kubectl auth can-i create roles.rbac.authorization.k8s.io -n k8sagentsystem
kubectl auth can-i create rolebindings.rbac.authorization.k8s.io -n k8sagentsystem
kubectl auth can-i impersonate serviceaccounts/pr8-dry-run-validator -n k8sagentsystem

kubectl get namespace k8sagentsystem --show-labels
kubectl -n k8sagentsystem get deployment pr8-test-web -o wide
kubectl -n k8sagentsystem get pods -l app=pr8-test-web -o wide
kubectl -n k8sagentsystem get pdb,hpa,resourcequota,limitrange
kubectl -n k8sagentsystem get serviceaccounts
```

预期确认服务端仍为 1.30.1 或明确新版本；发现 v1 的 ValidatingAdmissionPolicy/Binding；管理身份具备安装权限；测试 Deployment 可用、关联 PDB/HPA/Quota 状态明确；namespace 的 ops-agent.io/enrolled 标签可核实。无 HPA/Quota/LimitRange 并非命令失败。任何 no、Forbidden 或异常均需保留输出并分析，不立即扩权。

## 3. 已确认的预检结果

2026-10-29 用户输出确认：

- 当前管理上下文 kubernetes-admin@kubernetes；客户端 v1.30.14，服务端 v1.30.1。
- admissionregistration.k8s.io/v1 暴露 ValidatingAdmissionPolicy 与 Binding。
- 管理身份可创建 Policy、Binding、ServiceAccount、Role、RoleBinding，并可 impersonate 计划中的 ServiceAccount。集群级策略的 not namespace scoped 警告是作用域提示，结果 yes。
- namespace k8sagentsystem 为 Active，ops-agent.io/enrolled=true。
- pr8-test-web 为 2/2，两个 Pod Running、重启数 0；PDB minAvailable=1、disruptionsAllowed=1。
- 本轮输出未列出 HPA、ResourceQuota、LimitRange；现有 ServiceAccount 只有 default（SECRETS=0）。

## 4. 第一批安装：身份与临时全拒绝锁

清单为 `deploy/pr8-cluster/00-identity.yaml` 与 `deploy/pr8-cluster/10-bootstrap-lock.yaml`。前者只创建专用身份并关闭自动挂载凭据，不创建 token Secret 或授权。后者使用精确用户名匹配，不依赖可修改的 namespace/对象标签，对此身份在所有 namespace、主资源和子资源上的变更请求临时全部拒绝，包括 dry-run；不匹配管理员与业务身份。认证/授权等 Kubernetes 明确豁免准入的虚拟资源仍由其自身机制处理，不能声称该策略覆盖所有 API。

现阶段不发放客户端凭据。关闭 automount 不是禁用 TokenRequest 或吊销身份；后续权限仍须通过 RBAC 与准入共同控制。

将两个文件同步到服务器仓库同路径后，在管理上下文执行：

```bash
kubectl apply --server-side --field-manager=pr8-cluster-bootstrap -f deploy/pr8-cluster/00-identity.yaml
kubectl apply --server-side --field-manager=pr8-cluster-bootstrap -f deploy/pr8-cluster/10-bootstrap-lock.yaml

kubectl -n k8sagentsystem get serviceaccount pr8-dry-run-validator -o yaml
kubectl get validatingadmissionpolicy pr8-validator-bootstrap-lock -o yaml
kubectl get validatingadmissionpolicybinding pr8-validator-bootstrap-lock -o yaml

kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i --list -n k8sagentsystem
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i patch deployments/pr8-test-web -n k8sagentsystem
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i get secrets -n k8sagentsystem
```

最后两项应为 no；can-i --list 用于发现该身份通过既有组绑定获得的非预期权限，不能因为本批没有新增 Role 就假设它原来没有任何权限。ServiceAccount 的 system:serviceaccounts、system:serviceaccounts:k8sagentsystem 与 system:authenticated 组也需要纳入后续授权审计。出现 yes、表达式警告、权限错误或既有字段冲突时先检查，不使用 force-conflicts 覆盖。

Policy 应包含精确身份 matchCondition、failurePolicy=Fail、validation=false；Binding 应引用该 Policy 并使用 Deny。status/typeChecking 为异步结果，可稍后重查；API 接受、无类型警告与 can-i=no 均不单独证明准入真实拦截，后续会通过限定授权下的真实请求验证。临时锁在最终规则安装前保持绑定。

### 第一批真实安装反馈

用户已确认三个资源均 serverside-applied。ServiceAccount automountServiceAccountToken=false；临时 Policy generation=1、status.observedGeneration=1、typeChecking={}；Binding 使用 Deny。身份权限列表仅列出 SelfSubjectReview/AccessReview/RulesReview 的 create 及发现、健康等非资源 URL 的 get，目标 PATCH 与 Secret get 均 no。以上确认安装和初步权限状态；尚未证明实际变更请求被准入拦截。

## 5. 第二批安装：正式策略和只读权限

临时锁保持绑定，本轮仍不授予 PATCH，也不发放凭据。新增清单：

| 清单 | 作用 |
| --- | --- |
| `20-dry-run-scope.yaml` | 精确身份的跨 namespace、主/子资源外层保护，只允许 dry-run UPDATE apps/v1 Deployment 主资源，覆盖 k8sagentsystem 内所有对象名称 |
| `25-deployment-fields.yaml` | 要求 enrolled、同 UID/resourceVersion、非删除中、未暂停 RollingUpdate；仅允许受限扩容，或固定注解重启，禁止混合动作和额外持久业务字段变化 |
| `30-read-only-rbac.yaml` | namespace 内所有 Deployment/Pod/ReplicaSet/HPA/PDB/Quota/LimitRange 的 get/list；另用精确 resourceNames 的 ClusterRole 读取 k8sagentsystem namespace 标签 |

字段策略依据 Kubernetes 1.30.1 [DeploymentSpec](https://github.com/kubernetes/api/blob/v0.30.1/apps/v1/types.go) 与 [ObjectMeta](https://github.com/kubernetes/apimachinery/blob/v0.30.1/pkg/apis/meta/v1/types.go) 字段枚举。除 replicas、template 外的六个 DeploymentSpec 字段保持相等；Pod spec 全量比较；模板 metadata 仅 restartedAt 注解可变化；Deployment 根 metadata 的 generation、managedFields 允许由 API 服务端管理，其他字段受保护。服务端升级或扩大对象范围前必须重审 schema；此策略不是任意 Kubernetes 版本通用字段过滤器。

准入比较的是 merge 后对象，不能证明原始 PATCH 只含允许字段，也不能证明哈希绑定、调用当前计划或实时 HPA/PDB 等关联条件。受控 validator 仍需核对规范原始请求、绑定、实时事实、服务端返回差异与前后读取，不能将准入替代这些职责。namespace 范围扩大不改变每个任务绑定精确对象 UID/resourceVersion 的要求，也不改变白名单动作自身的参数规则。

本地验证：使用 Kubernetes v1.30.1 依赖的 cel-go v0.17.8 编译实际清单表达式，namespace 范围调整后在动态输入环境运行 37 个正反例全部通过，覆盖正常扩容/重启、不同 Deployment 名称均允许、边界、副本缩减、实际写入、越 namespace、相似 namespace 名称、子资源、额外字段和混合动作。该检查使用模拟对象并按 schema 将整数传入 CEL，不是 Kubernetes 的强类型 schema 检查或真实准入验收；仍必须检查下述服务端状态并完成真实请求测试。本批只读 RBAC 另经本地清单结构检查。

先同步新增三个文件，再在服务器管理上下文执行（只指定本批文件，不对整个目录 apply）：

```bash
kubectl apply --server-side --field-manager=pr8-cluster-bootstrap -f deploy/pr8-cluster/20-dry-run-scope.yaml
kubectl apply --server-side --field-manager=pr8-cluster-bootstrap -f deploy/pr8-cluster/25-deployment-fields.yaml
kubectl apply --server-side --field-manager=pr8-cluster-bootstrap -f deploy/pr8-cluster/30-read-only-rbac.yaml

kubectl get validatingadmissionpolicy pr8-validator-dry-run-scope pr8-validator-deployment-fields \
  -o jsonpath='{range .items[*]}{.metadata.name}{" generation="}{.metadata.generation}{"\n"}{.status}{"\n\n"}{end}'
kubectl get validatingadmissionpolicybinding pr8-validator-bootstrap-lock pr8-validator-dry-run-scope pr8-validator-deployment-fields \
  -o 'custom-columns=NAME:.metadata.name,POLICY:.spec.policyName,ACTIONS:.spec.validationActions'

kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  get deployment pr8-test-web -n k8sagentsystem -o wide
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  get deployments -n k8sagentsystem -o wide
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  get namespace k8sagentsystem --show-labels
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i --list -n k8sagentsystem
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i patch deployments/pr8-test-web -n k8sagentsystem
kubectl --as=system:serviceaccount:k8sagentsystem:pr8-dry-run-validator \
  auth can-i get secrets -n k8sagentsystem
```

应能读取目标与 namespace；最后两项仍应 no。两条正式 Policy 的 observedGeneration 应追上 metadata.generation，typeChecking 无 expressionWarnings，三条 Binding 均为 Deny；若控制器尚未给出状态，稍后重查。出现安装失败、类型警告或额外写权限时保留临时锁、不授予变更权限，先修复。后续限定授权与真实准入请求验收独立进行。

### 第二批真实安装反馈与修复

用户确认两条正式 Policy/Binding 与只读 Role/Binding、ClusterRole/Binding 均已安装。dry-run-scope generation=1、observedGeneration=1、typeChecking={}；Deployment 列表可读取；权限列表为预期 get/list，namespace get 限定 k8sagentsystem；Deployment PATCH 与 Secret get 仍均 no。

deployment-fields generation=1 的控制器类型检查出现警告：validations[2] 与 validations[4] 中 `namespace` 字段未定义。原因是 Kubernetes 1.30 的 OpenAPI→CEL 字段映射会把 CEL 保留字 namespace 转义为 __namespace__，不是 Kubernetes 对象缺少 namespace。已将 Deployment 根 metadata 与 Pod 模板 metadata 的访问改为 metadata.__namespace__；request.namespace 属于单独声明的 AdmissionRequest 变量，不做同样替换。依据为 [Kubernetes apiserver v0.30.1 escaping.go](https://github.com/kubernetes/apiserver/blob/v0.30.1/pkg/cel/escaping.go) 和 [schema 字段映射](https://github.com/kubernetes/apiserver/blob/v0.30.1/pkg/cel/common/schemas.go)。

先前动态测试没有覆盖 OpenAPI 字段映射，不能视为此兼容性问题的验证。修复不删除字段限制或扩大授权；同步新版 25-deployment-fields.yaml 后重新检查 generation、observedGeneration 与 expressionWarnings。临时锁继续绑定，不授权 PATCH；只有新 generation 完成检查且无警告后才进入下一步真实准入验收。

已补可复现本地回归工具 `tests/cluster_cel/verify.py`：下载官方 v1.30.1 OpenAPI schema，使用 apiserver v0.30.1 的 SchemaDeclType/UnstructuredToVal 与 CEL 类型提供器，先断言原未转义表达式确实报错，再编译修复后的当前清单并运行 39 个正反例。该工具已实际运行通过，含根 metadata namespace 及模板 metadata namespace 篡改拒绝。request 变量仍为动态类型；它不替代完整准入编译/成本环境、webhook 链或真实集群验收。运行方法与边界见 `tests/cluster_cel/README.md`。

用户随后已同步修复版本：deployment-fields generation=2，连续两次输出均为 status.observedGeneration=2，没有 expressionWarnings，也没有单独返回空的 typeChecking 字段。[v1.30.1 状态控制器](https://github.com/kubernetes/kubernetes/blob/v1.30.1/pkg/controller/validatingadmissionpolicystatus/controller.go) 在执行本代检查后更新 observedGeneration；本次可记录为控制器已处理第 2 代且未报告警告，不要求必须显示 typeChecking={}。是否实际拦截仍需真实请求验证。

## 6. 第三批：限定 PATCH 授权与临时锁真实拒绝测试

新增 `40-patch-rbac.yaml` 为 k8sagentsystem 内全部 Deployment 主资源授予 patch，没有 resourceNames 条件，也没有 scale/status 子资源、update/create/delete 或 Secret 权限。对应 Role/RoleBinding 均命名 pr8-validator-patch。它必须在现有三条保护 Policy/Binding 仍在时安装。

新增标准库脚本 `bootstrap-smoke.py`，使用已有管理员 kubectl 上下文和 impersonation，不创建 token、不导出 kubeconfig。脚本先把已安装的 10/20/25 清单与本地渲染内容比较，只忽略 API 默认添加的空 selector；检查每条 Policy 的 observedGeneration 与 generation 一致且没有警告。检查通过后才 apply 40，核实 namespace 内 Deployment patch=yes、其他 namespace/子资源/额外操作均 no。

脚本接着读取可丢弃样例 pr8-test-web 的 UID/resourceVersion，以 merge PATCH 提交固定的 replicas+1 请求，始终携带 --dry-run=server。它只接受明确含临时锁名称和 PR8_BOOTSTRAP_LOCK 的准入拒绝，并要求前后对象完全一致，最后再次核对保护清单。成功保留 PATCH 绑定及临时锁，打印 BOOTSTRAP_LOCK_SMOKE_ALL_PASSED；它不移除临时锁，不证明正式字段规则已经放行正确动作。

授权尝试后发生异常时，只撤回本脚本的 pr8-validator-patch RoleBinding，并检查 Deployment patch=no；保留只读权限与全部保护策略。若无法确认撤回，明确报 PATCH_AUTH_REVOKE_UNCONFIRMED，需要核查该绑定；不能将其当作已完成清理。子资源授权检查使用 can-i --subresource=scale/status/exec/token，避免把 resource/name 当作子资源。

将 `40-patch-rbac.yaml` 与 `bootstrap-smoke.py` 同步到服务器同目录，已有 10/20/25 文件也必须与集群当前版本一致。由脚本安装 40，不提前手工 apply，也不对整个目录 apply：

```bash
cd /root/WuYong/k8sAgentSystem
python3 deploy/pr8-cluster/bootstrap-smoke.py
```

预期 installed_guards_and_generations、namespace_patch_and_negative_rbac、server_dry_run_denied_by_bootstrap_lock、target_unchanged 均 PASS，最终 BOOTSTRAP_LOCK_SMOKE_ALL_PASSED。若清单差异或状态检查阻止继续，应先核对文件，不为了通过探针删除临时锁。

首次 Linux 运行在授权前的清单渲染解析阶段报 JSONDecodeError: Extra data：该 kubectl 对多文档 YAML 输出连续 JSON 对象，而脚本原先只接受单个对象或 List。已修改为完整解析 JSON 对象流，兼容 List，同时拒绝截断 JSON、非对象条目及多余非 JSON 内容；仍要求每份清单包含两个保护对象，并逐个核对线上 spec/status。本次异常发生在 apply 40 之前，该次运行未新增 PATCH 授权，未提交 Deployment 探针，也未移除临时锁。

修复后本地 22 项回归通过，新增两种输出格式下全部六个保护对象均被核查，以及无效/空输出拒绝用例；原有始终 dry-run、子资源授权语义、陈旧/有警告策略拒绝、意外放行/错误拒绝/对象漂移撤权用例仍通过。仅需重新同步 bootstrap-smoke.py 后重跑同一命令，真实临时锁准入验收尚待成功输出。

### 第三批真实验收通过

2026-10-29 用户反馈完整 BOOTSTRAP_LOCK_SMOKE_ALL_PASSED：保护清单与当前代状态核查、namespace 内 PATCH 授权及负向 RBAC 检查、临时锁对 server dry-run 的明确拒绝、前后目标不变均 PASS。PATCH RoleBinding 已保留，临时锁仍绑定，未签发凭据。该结果证明临时锁实际生效；正式策略放行正确动作及拒绝真实写入尚待下一批验收。

## 6A. 第四批：解除临时锁并验收正式规则

新增标准库脚本 `admission-smoke.py`，复用同目录新版 `bootstrap-smoke.py` 的上下文、精确清单/代状态检查和 RBAC 检查。先核实已有保护、授权、namespace enrolled 与可用的 pr8-test-web（2..44 副本），重新以 server dry-run 确认临时锁拒绝；再仅删除临时锁的 Binding，保留其 Policy 及两条正式 Policy/Binding。解除后检查正式清单未变化，并最多等待 20 秒让原临时锁的准入缓存失效；仅明确的临时锁拒绝可重试。

验收请求包括：

- 合法扩容 +1、固定 restartedAt 注解重启：均 server dry-run，通过后与精确 merge 预期对象比较，仅忽略根 generation/managedFields。
- 副本增量 +6、缩容、无动作 dry-run、扩容与重启混合、额外 Deployment 字段、根 metadata 注解、镜像变化、额外重启注解：要求对应正式字段策略的明确拒绝。
- 真实 PATCH 禁止测试：仅把 replicas 设置为原值，固定 UID/resourceVersion，不改变副本或 Pod 模板；必须明确包含正式 scope 策略名和 PR8_DRY_RUN_REQUIRED，单纯被无动作规则拒绝不算通过。若保护错误而意外允许，服务端管理 metadata 仍可能变化，脚本按失败处理，不声称绝对零副作用。
- default/social-network 的 Deployment PATCH、scale/status 子资源 PATCH、ConfigMap PATCH：始终 server dry-run，要求明确的 cannot patch resource 授权拒绝，不临时扩大权限来测试。借助本地 JSON 文件作为 kubectl patch -f 输入，避免先执行目标 GET 导致测试只证明 get 被拒绝；[kubectl v0.30.14 实现](https://github.com/kubernetes/kubectl/blob/v0.30.14/pkg/cmd/patch/patch.go) 的该路径直接调用 helper.Patch。

每项前后均读取原测试 Deployment 并与基线完整比较，含 UID/resourceVersion；并发变更也按失败处理。不会自动回滚或覆盖并发业务变更。当前真实请求验收只使用 pr8-test-web；整个 namespace 的名称范围由精确线上策略/授权检查与本地不同名称 CEL 用例支持，不冒充已对第二个实际 Deployment 执行验收。

解锁尝试后任何异常（含常规 Ctrl-C）都先撤回 pr8-validator-patch RoleBinding 并确认 patch=no，再重新 apply 临时锁清单、核对全部保护；两项恢复独立尝试。无法确认时输出 PROTECTION_RECOVERY_UNCONFIRMED，不视为已恢复。SIGKILL、断电无法保证脚本 finally 执行；正式策略在解锁前后都保留。成功时正式策略保持绑定、PATCH 保持 namespace 范围，临时锁 Binding 已移除，Policy 保留但无 Binding，不签发凭据。

同步 **两个**脚本 bootstrap-smoke.py 与 admission-smoke.py 到服务器同目录，不用重新执行已通过的 bootstrap 验收，然后运行：

```bash
cd /root/WuYong/k8sAgentSystem
python3 deploy/pr8-cluster/admission-smoke.py
```

预期 scale_server_dry_run、restart_server_dry_run、actual_write_rejected、各越界请求、final_target_unchanged 均 PASS，最终 ADMISSION_SMOKE_ALL_PASSED。本地 bootstrap/admission 共 42 项回归通过，覆盖正式保护独立核查、解锁缓存重试、严格响应差异、实际 no-op 请求约束、错误拒绝来源、对象漂移、解锁结果不明及撤权/恢复失败；不代替真实集群结果。若解锁后失败且已确认恢复，修复原因后先重新运行 bootstrap-smoke.py 恢复受控 PATCH 授权、验证临时锁，再重跑 admission-smoke.py；若成功，勿重复运行依赖临时锁仍绑定的安装探针。validator 服务与控制面接入仍待实施。

### 第四批首次真实运行：已恢复保护，修复可选请求字段

2026-10-29 用户反馈：临时锁重新确认、解除及正式清单检查通过，但第一个合法 scale server dry-run 被 scope 策略以 no such key: subResource 拒绝。脚本已输出 PATCH_AUTH_REVOKED_AFTER_FAILURE 与 BOOTSTRAP_LOCK_RESTORED_AFTER_FAILURE，且恢复后的保护清单检查 PASS；本轮未获得正式动作通过证据，PATCH 变更授权已撤回、临时锁重新绑定。

原因是 [Kubernetes admission/v1 v0.30.1 AdmissionRequest](https://github.com/kubernetes/api/blob/v0.30.1/admission/v1/types.go) 的 subResource 为可省略字段，主资源请求的空值可能不在 CEL request map 中；之前本地用例总是显式传空字符串，遗漏了真实序列化边界。20-dry-run-scope.yaml 已将主资源条件改为 !has(request.subResource) || request.subResource == ''；真实 scale/status 仍拒绝，并为 dryRun、namespace 与 resource.group 加存在性检查。缺失 dryRun 或 namespace 仍拒绝，缺失核心 API group 不会导致取键异常或获得白名单权限。

CEL 基准请求现默认省略 subResource，正常扩容/重启均覆盖此形态；共 46 个正反例通过。新增空/缺失/null 等边界，负向边界明确要求无 CEL 求值错误，不能靠异常拒绝冒充规则正确。bootstrap/admission 的 42 项脚本回归仍通过。

本次仅需同步新版 20-dry-run-scope.yaml，然后 apply 该文件，核实 observedGeneration 追上新 generation 且没有 expressionWarnings。临时锁保持绑定，不改 RBAC 或字段策略；待状态通过后先重跑 bootstrap-smoke.py 恢复受控 PATCH 授权并确认锁，再运行 admission-smoke.py。不能跳过 bootstrap 而直接重跑正式验收，因为前次失败已撤权；两步真实结果仍待确认。

### 第四批再次真实运行：字段 namespace 兼容修复

用户确认重跑 bootstrap 完整通过；随后 admission 首个合法扩容请求已通过 scope 规则，但被 deployment-fields 的根 metadata 比较拒绝。当前错误被原探针截断在 2000 字符，服务端最终原因未显示，不能仅凭此前缀断言全部根因。输出再次确认 PATCH_AUTH_REVOKED_AFTER_FAILURE、保护核查 PASS 与 BOOTSTRAP_LOCK_RESTORED_AFTER_FAILURE；当前 PATCH 已撤回、临时锁恢复绑定。

核对本地缓存的官方 apiserver v0.30.1 [运行时 filter.go](https://github.com/kubernetes/apiserver/blob/v0.30.1/pkg/admission/plugin/cel/filter.go) 与 [编译声明 compile.go](https://github.com/kubernetes/apiserver/blob/v0.30.1/pkg/admission/plugin/cel/compile.go)，发现此前修复只兼容 schema 类型检查：运行时 object/oldObject 声明为 dynamic，输入是 DefaultUnstructuredConverter 生成的原始 map；metadata 实际键为 namespace，不是 __namespace__。本地已复现原表达式在此路径产生 no such key: __namespace__。之前 OpenAPI UnstructuredToVal 包装器会处理转义，掩盖了真实运行时的不兼容；这属于测试环境建模缺口。

25-deployment-fields.yaml 已改为 dyn(object.metadata)['namespace'] 与 oldObject 同键比较，模板 metadata 通过 'namespace' in dyn(...) 检查存在性后读取原始键；保留根及模板 namespace 相等要求，同时通过 schema 检查与 raw-map 求值，不删除字段保护。admission-smoke.py 同步改进错误输出：最多 16000 字符，超长时保留头尾，确保末尾求值原因不会再次被长表达式遮掉。

回归工具现对 48 个正反例分别执行 schema 检查后的原始 map 求值与 dynamic 声明原始 map 求值，共 96 次通过；增加模板 namespace 不变放行、序列化 null 时间戳，原有根/模板 namespace 篡改拒绝继续覆盖。bootstrap/admission 共 44 项脚本回归通过。仍不是完整 Kubernetes 运行时/成本环境或真实准入结果；本次修改修复已本地证实的问题，服务端是否还有其他差异须靠重跑确认。

同步新版 25-deployment-fields.yaml 与 admission-smoke.py；只 apply 25 文件，确认新 generation 已 observed 且无 expressionWarnings，再先运行 bootstrap-smoke.py 恢复受控 PATCH 授权并确认临时锁，成功后运行 admission-smoke.py。若仍失败，保留新版脚本的完整错误，勿手工解除锁或放宽字段限制。

### 第四批真实验收通过：当前交付状态

2026-10-29 用户提供完整 ADMISSION_SMOKE_ALL_PASSED 输出，已实际确认：

- 安装清单、当前代状态及 namespace 内受限 PATCH/负向 RBAC 在验收前后均核查通过。
- 合法扩容 +1 与固定注解重启 server dry-run 通过，响应与预期 merge 后对象一致。
- 增量超限、缩容、无动作、混合动作、额外 Deployment 字段、根 metadata 变化、Pod 镜像变化及额外重启注解被正式字段规则拒绝。
- 同身份非 dry-run 的固定 no-op PATCH 明确被 PR8_DRY_RUN_REQUIRED 拒绝；default/social-network、scale/status 子资源及 ConfigMap PATCH 明确被授权拒绝。
- 每项及最终目标检查通过，本次没有持久化测试 Deployment 的副本、Pod 模板或其他对象变化。
- 临时锁 Binding 已移除；正式两条 Policy/Binding 继续生效，PATCH RoleBinding 保留，范围为 k8sagentsystem 内全部 Deployment 名称。未创建或交付凭据。

本轮请求仍使用管理上下文的 impersonation，证明指定身份的授权与准入路径；不代表独立服务的真实凭据认证、凭据续期、报告绑定或控制面链路已通过。实际请求只使用 pr8-test-web，第二个 Deployment 名称的真实请求仍未执行；名称无约束由当前线上清单精确比对及本地不同名称用例支持。

正常运行状态下不要重跑依赖临时锁的 bootstrap/admission 安装探针，也不要对整个 deploy/pr8-cluster 目录 apply，否则会重新绑定 10-bootstrap-lock.yaml 而阻断正式验证。后续只按具体变更应用指定文件；需要重新执行安装验收时先明确进入维护流程。撤销顺序仍为先撤回 PATCH 授权，再调整保护策略。

下一阶段为独立 validator 与控制面接入：

1. 实现服务端实时事实读取、固定原始 PATCH/UID/resourceVersion/计划摘要绑定验证、dryRun=All 与 fieldValidation=Strict 请求、响应允许差异及前后读取证据；只接受固定动作协议，不开放任意 kubectl/Shell/API 路径。
2. 确定服务部署位置及专用凭据签发、续期与失效流程；服务使用现有 pr8-dry-run-validator 身份，不交付管理员 kubeconfig，不向沙箱加入凭据。当前阶段尚无凭据文件可供控制面或服务使用。
3. 提供独立服务部署与验收脚本，通过真实服务身份的扩容/重启、篡改/越界、幂等/故障与目标未变化测试，再接通控制面远程 adapter、Worker 超时/租约和报告/UI 联调。

此批准入验收时 server 目录仅有 pr8_sandbox；随后已本地实现 pr8_validator 与集群部署/凭据工具，详见 [独立 validator 部署](pr8-independent-validator.md)，尚未安装。app.validation.Worker 的默认 sandbox/dry_run 仍为 UnavailableAdapter；集群规则验收通过不会自动使页面中的草案验证接通。PR8 最终停在 DRY_RUN_PASSED，审批与实际执行仍属于后续 PR。

## 7. 后续部署顺序（安装历史与后续任务）

1. 安装上述独立身份和临时全拒绝锁；检查该身份没有通过现有绑定继承非预期写权限。
2. 在临时锁仍绑定时，安装正式 dry-run、资源范围及字段保护 Policy/Binding；使用 failurePolicy=Fail 与 Deny，检查表达式类型警告。
3. 最后添加必要的最小只读权限（含指定 namespace 接入标签读取）与对 k8sagentsystem 内 Deployment 主资源的受限 patch 权限，不使用对象名称 resourceNames 限制；其他 namespace 不授权。先在临时锁仍存在时，用只带 server dry-run 的请求验证锁的实际拦截，再移除临时 Binding，验收正式保护；失败立即撤回变更授权。不授予 secrets、exec、任意创建、删除、集群管理或 scale/status 子资源变更能力。
4. 在可丢弃测试目标执行扩容/重启 dry-run，确认不同 Deployment 名称也适用；验证同身份实际写入、越 namespace、非白名单资源/字段被拒绝；前后对象证明本次变更未持久化。拒绝测试若意外被放行，立即撤回变更授权，不继续验收。
5. 部署独立 validator 服务与凭据管理，接入控制面并完成报告/UI 联调。凭据的交付方式和生命周期在部署时确定，不把管理员 kubeconfig 直接交给服务。

真实非 dry-run 拒绝探针必须使用可丢弃对象；不能拿既有业务验证错误策略。撤销时先撤回变更 RoleBinding，再移除策略，避免出现没有准入保护的写身份。当前第三、四批已真实验收通过，正式策略与受限 PATCH 授权生效，临时锁 Binding 已移除；下一阶段为独立 validator 凭据/服务与控制面端到端联调。
