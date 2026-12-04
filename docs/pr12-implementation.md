# PR12 实现与联合验收准备

日期：2026-11-05（会话日期）。状态：**PR12a/b/c/d 代码已实现，本地回归、隔离 PostgreSQL 和准入表达式检查通过；真实集群部署、健康基线和整链路故障验收尚待执行**。

按用户最新决定，先完成 PR12a（按服务分批）、PR12b（资源建议）、PR12c（容器资源受控修改）和 PR12d（已验证 Revision 镜像回退）的代码，再建立健康基线并统一进行系统故障验收。PR12 是原路线图最后一个开发阶段，代码交付与真实系统验收分别记录。RabbitMQ、跨事件关联为条件需求，目前没有触发实施；PR11 已知例外继续保留。PR11 已单独本地提交 `41c8ae2`，PR12 保持未提交。

## 用户提供的后续测试条件与只读核对

2026-11-05 用户允许使用 `k8sagentsystem` 下 test-web 测试工作负载；资源调整范围由实现方合理设定；希望以本机直接访问测试应用作为健康依据。该配置可作为测试起点，以下条件需在实际试点前补齐，不将现状直接计为故障或验收通过。

- 本次只读 MCP 核对：`pr8-test-web` UID `8e49c447-1040-48f0-a4fa-de26cbbedf1d`，Revision 1，是一个 Deployment、两个就绪副本，不是两个 Deployment。另有 `pr10-test-web` 四副本可用，建议作为第二个分批对象；具体启用前绑定各自 UID、服务健康策略和精确执行范围。
- PR8 的容器 `web`，requests CPU25m/内存32Mi，limits CPU250m/内存128Mi，另有ephemeral-storage128Mi；ResourceQuota、LimitRange、HPA 列表查询均成功且为空。初始资源调整可考虑 requests 50m/64Mi，测试上限暂定 requests 250m/128Mi、limits 500m/256Mi，实际写前检查节点余量、准入与最新配额，始终保持 request≤limit，不修改临时存储或其他字段。
- Service `pr8-test-web` 为 ClusterIP，80→命名端口http。当前本机无法直接访问，不足以证明应用自身故障。需要先固定本机可达的受控测试入口并确认后端，再建立健康基线。
- 版本回退先保存并验证健康模板/镜像，再在新Deployment Revision中注入可逆的模板故障，沿用同一外部入口回退并观察。仅修改Service、网络策略或外部路由不产生可供Deployment回退恢复的模板Revision。成功标准包括本机HTTP访问预期内容、目标身份和滚动完成、持续健康窗口及错误率/延迟，不能仅凭端口可连接判成功。

本次只读检查没有修改上述集群对象或网络入口。PR11 单独本地归档，PR12 保持未提交。

## 服务分批

- 新表 `rollouts`、`rollout_members` 保存范围、成员顺序、目标名称/UID、批大小、并发上限、操作身份及原因。最多50张工单，每批1–10项，并发不大于批大小。成员须已获有效人工批准、尚未执行、目标服务不同且在现有显式执行范围内。同一工单归属固定。
- 创建请求幂等；绑定、成员和既有执行关联受数据库保护。手动执行、自动控制的审批后调度共用 `execution.service.start` 门控。工单→分批行锁序列化名额预留，执行记录与关联同事务提交。暂停/恢复先按固定顺序锁全部成员工单，再锁分批，避免倒序锁。
- 前一批全部满足执行 APPLIED、工单 RESOLVED、验证 COMPLETE、业务健康 healthy、互斥释放，才推进下一批。API成功、单独释放互斥、Pod Ready 都不够。并发名额覆盖执行、观察及补偿全过程。
- UNKNOWN、拒绝、取消、补偿、人工升级阻止新启动；阻断从持久成员账本推导，重启不会遗忘。没有跳过失败、删除成员或绕开门控的接口。失败按原人工处置流程处理；新目标/新事故使用新工单，不改写旧成员逃逸。
- 暂停阻止新启动，已经创建的执行继续既有复核、提交、对账、验证和补偿。恢复检查控制版本，不能跳过失败成员。创建/暂停/恢复同事务追加每个成员的审计。
- 每次启动继续检查精确审批、范围、目标及现有 HPA/PDB、多副本和外部变更保护。持续健康最低300秒。后续批次审批过期须重新取得有效批准，分批不会延长授权。
- 未加入分批的工单沿用单项执行。自动调度在每次最多50个候选内跳过暂停/阻断项，检查其他工单；这不是全队列公平性保证。

这是服务之间分批，不实现同一服务按流量比例发布、独立 canary Deployment 或滚动策略修改。

## 资源建议

上下文额外保留容器 CPU/内存 requests、limits，并在现有采集期限和输出预算内采集固定的 CPU rate、内存 working set 范围查询。最多20个已识别目标 Pod，每种指标100条序列、每条121点，最多1小时，步长至少60秒；超预算丢弃历史并返回证据不足。

建议只读取持久上下文，不接受模型或用户上传指标。要求 Deployment UID、完整目标 Pod 归属、带时区且至少30分钟的窗口、末端距当前不超过120秒；每个目标 Pod/容器至少20点、首尾覆盖、采样连续、来源唯一、数值有限非负。旧上下文、过期或缺失指标、无法解析资源配置时明确返回证据不足。

算法 `pr12-resource-advice-v1`：CPU request 为样本第95百分位×1.25，向上取整至10m；内存 request 为峰值×1.25，向上取整至Mi，最低16Mi。CPU limit 至少为建议 request 的2倍；内存 limit 至少为峰值1.5倍且不小于 request。所有字段不低于已有配置；CPU正用量超过128核、内存超过1Ti时不建议。这是人工审阅启发式，不代表容量保证。

输出当前值/建议值、方法版本、窗口、样本数、Pod、上下文ID/版本/哈希。证据不完整的容器不给数值。建议接口本身不生成可执行 CommandPlan 或 Patch；PR12c 的写入须另行生成受限计划并经过原有校验和审批。页面提示人工核对业务峰值、OOM/节流、配额及 LimitRange。

## API 与页面

工单执行页新增“服务分批与资源建议”。沿用认证、CSRF、工单范围；分批要求所有成员当前仍可见，任一越界返回404。viewer可读，可信operator可建立、暂停、恢复；开发身份不得控制分批。

| 接口 | 内容 |
| --- | --- |
| `GET /api/v1/work-orders/{id}/rollout` | 批次、成员健康和阻断状态 |
| `POST /api/v1/work-orders/{id}/rollout` | request_id、order_ids、batch_size、max_concurrent、reason |
| `POST /api/v1/work-orders/{id}/rollout/control` | revision、action（pause/resume）、reason |
| `GET /api/v1/work-orders/{id}/resource-advice` | 根据最新上下文读取建议，无集群访问或数据库写入 |
| `GET /api/v1/work-orders/{id}/verified-revisions` | 从本系统健康验证账本读取当前目标 UID 的已验证镜像版本 |

## 部署边界

迁移 head 为 `20261105_0015`。先备份，由既有迁移身份执行 `alembic upgrade head`，再由schema owner对控制面和执行器角色应用 `deploy/pr12-runtime-grants.sql`（psql变量 `schema_name`、`runtime_role`），保留以前各阶段grants。启动检查要求新表、4个保护触发器和受限列权限齐全。存在分批历史时拒绝降级，须显式数据迁移。

本次仅在随机隔离测试schema执行迁移和权限验证，没有迁移业务schema、部署服务、改变集群或执行开关。未启用生产写入或 `auto_execute_limited`，未提交/推送。

## 验证记录

各批次独立计数，不合并为全量结果：

- 默认非PostgreSQL批次：543 passed、2 skipped、188 deselected，193.32秒。此后增量另列。
- 审批/执行/验证工作流与远程执行专项：31 passed，54.04秒。
- 分批/资源建议/API/上下文增量批次：42 passed，7.95秒。
- 最终分批/API/资源建议增量（含自动调度暂停、容器历史采集、跨成员范围保护）：27 passed，7.74秒。
- 真实PostgreSQL批次：30 passed，250.13秒，包括分批并发竞争、绑定和成员不可变、迁移/metadata check、既有执行专项及PR7权限。用既有迁移连接创建随机schema，清理测试schema和临时角色，不修改业务表。
- 最终PostgreSQL增量：2 passed，13.63秒，复验分批竞争及保护，并补充带既有工单/计划数据的PR11→PR12升级与metadata check。
- 前端生产构建、Python编译、`git diff --check` 通过。哈希稳定测试固定模拟传输耗时，生产精确证据哈希规则保持原样。
- browser-act 本地组件夹具检查：运行中、暂停、异常阻断、证据不足已观察，暂停按钮请求在夹具中确认；不是实际服务/集群验收。截图：`dist/pr12-ui-running.png`、`dist/pr12-ui-paused.png`、`dist/pr12-ui-blocked.png`、`dist/pr12-ui-insufficient.png`、`dist/pr12-ui-create.png`。

运行Python：`D:\Anaconda\envs\k8sAgentSystem\python.exe`。初次误用基础Python，因缺少langgraph而未完成测试收集；已改用项目环境。首批新测试夹具缺少automation_mode已修正；既有哈希稳定测试补充固定传输耗时，使“相同证据”条件确定。

真实集群待验收：多个服务逐批执行、上一批恶化阻断下一批、审批过期与目标漂移、进程重启恢复、真实容器指标到建议、资源修改/补偿以及已验证镜像回退。本轮没有注入故障，没有将模拟结果记为真实集群通过。


## PR12c：容器 CPU / 内存受控修改

新增动作 `deployment.resources`，注册表版本 `pr12-operations-v2`，默认禁用。显示命令只接受固定形式：

```text
kubectl set resources deployment/pr8-test-web -n k8sagentsystem -c web --requests=cpu=50m,memory=64Mi --limits=cpu=250m,memory=128Mi
```

解析后只保留指定容器和四个 CPU/内存字段。请求 CPU10–250m、内存16–128Mi；限制不低于请求，CPU最多500m、内存最多256Mi。部署策略可进一步收窄上限。当前四字段必须完整、可精确恢复且也满足策略边界；缺项、未知单位、无实际差异或超限均拒绝，不猜测原配置。HPA 管理、PDB 不允许、多副本不足、暂停或非 RollingUpdate 均拒绝。

校验与执行采用同一个确定性构建器，生成带目标 UID/resourceVersion 的固定 strategic-merge patch；只按容器名合并四字段，保留其他容器、环境变量、命令、端口、挂载、initContainers 和 ephemeral-storage。远端独立重建并核对整个请求、审批差异及实时事实；提交与响应证据也核对最终完整 spec。没有任意 patch、通用 set 或 shell 执行入口。

Deployment dry-run 不能证明 Pod 可以创建。新增动作另外核对 ResourceQuota 的 hard/used、滚动 maxSurge 和资源增量，检查 Container/Pod LimitRange 的 min/max/maxLimitRequestRatio。未知配额类型、scoped quota、缺失 used/hard、无法计量的 Pod 资源或 restartable init sidecar 一律转人工复核。这里是保守估算，不是配额或节点容量预留；调度、拉镜像及实际业务健康仍由后续观察判定。

计划必须包含恢复原四字段的逆操作。审批方只有在 `allow_restore_resources=true` 时才能明确授权 `restore_pre_execution_resources`，原四字段与一次尝试上限、原审批到期时间一起封存。未授予补偿则只能人工处置失败。补偿前重新检查目标 UID、完整已应用 spec/generation、当前 RV、策略、HPA/PDB、配额/LimitRange、反向 dry-run、权限与取消状态；持久提交意图后最多发出一次写入，响应丢失只读对账，不重放。恢复后再观察健康，保留互斥供人工收尾，阻止分批继续推进。

## PR12d：已验证 Revision 镜像回退

新增动作 `deployment.rollback`，默认禁用、风险下限 high。只接受显式正整数 Revision：

```text
kubectl rollout undo deployment/pr8-test-web -n k8sagentsystem --to-revision=1
```

该显示命令映射到固定镜像字段变更，**不执行 kubectl undo，不恢复整个历史 PodTemplate**。目标镜像从控制面验证账本读取，模型只选择 Revision，不能上传镜像、模板或“已验证”声明。全部目标容器的镜像须固定 `@sha256`，UID 必须相同；除镜像和受控重启时间戳之外的模板指纹必须兼容。资源配置、环境变量、探针等已变化时拒绝借旧健康结论回退。回退不能修复 Service、路由或其他不在镜像字段内的故障。

版本目录派生自既有执行与健康账本：执行 APPLIED、工单成功健康收尾并释放互斥、验证 COMPLETE/business_health=healthy、不可变 VERIFICATION_FINISHED 成功事件与最后一条 OBSERVING 采样一致。采样记录真实 Deployment Revision、镜像和模板兼容指纹，spec 哈希还须匹配应用证据。失败、补偿、单独 Pod Ready、旧记录缺少新证据或可变 tag 不进入目录。同一 Revision 内容冲突则不提供候选；最多检查最近20条验证记录、每条最多20个容器，输出目录最多16KiB。

新上下文从账本补入目录并重新计算 context_hash，同一哈希用于 FaultContext、Outbox、Agent 输入和审计。审批仍绑定上下文、计划、策略和 sandbox/dry-run 证据；执行时重新检查最新目标及非镜像模板指纹。没有历史目录时只显示证据不足，不能猜测历史版本健康。

回退必须人工批准；执行后要求完整滚动完成和至少300秒业务健康。回退失败升级人工，保持互斥，不自动切回刚判定失败的版本。目录来源是本系统实际持续验证；现有 PR8 可变 tag 和旧 PR11 记录不会自动获得认证。后续联合验收先固定可拉取镜像并完成一次健康闭环，才能形成第一条基线。

## PR12c/d 部署材料与启用前提

新增 `deploy/pr12-validator`、`deploy/pr12-executor` 准入包及 Dockerfile，沿用受限服务身份和守卫名称以便与校验器的精确漂移检查一致。executor scope 和 patch RBAC 只列 `pr8-test-web`、`pr10-test-web`；保留启动锁，其他字段和混合动作继续拒绝。不要同时保留内容冲突的旧字段守卫；启动时必须能核对新包的 live spec/observedGeneration。此次仅生成文件，没有应用到集群。

`deploy/pr12-operation-policy.example.json` 和 `deploy/pr12-approval-policy.example.json` 默认关闭新增动作及补偿。`deploy/pr12-executor/health-policy.example.json` 为两个目标分别提供健康策略占位配置；实际指标必须各自对应正确后端、流量和原始告警，不能将 PR10 的探测结果充当 PR8 的健康证据。页面支持策略草稿、字段差异、资源补偿授权和已验证版本目录；动作目录按实际执行配置显示可用性。

发布时需重新构建控制面、sandbox offline 镜像、validator 与 executor。沙箱镜像摘要必须经过构建核对后，同时更新控制面的 `app/validation/remote.py::SANDBOX_IMAGE` 和 runner 固定 image 配置；本轮没有编造新摘要或改变线上 pin。旧镜像的注册表摘要与新代码不一致时会拒绝验证。迁移 head 仍为 `20261105_0015`，c/d 复用原有不可变事件与验证表，没有额外建表。

整体启用顺序：保持执行器0/启动锁Deny → 迁移与受限grants → 构建并绑定一致镜像/策略/守卫 → 只读预检及真实 dry-run → 配置两应用各自健康指标和本机可访问入口 → 健康基线 → 统一故障注入与整链路验收。部署、基线和真实验收另列，不以代码检查替代。

## 本轮 c/d 验证记录

- 默认非 PostgreSQL 全量：572 passed、2 skipped、197 deselected，242.69秒。
- 最终动作/API/策略增量：65 passed，32.55秒，包含配额/LimitRange、成功链路、资源补偿、响应丢失不重放、漂移/HPA/PDB/过期阻断、失败镜像回退升级，以及目录到上下文/Outbox 哈希绑定。
- 随机隔离 PostgreSQL：13 passed，172.95秒，覆盖两种新动作成功、六类资源补偿结果、失败回退、PR12迁移/分批并发、受限执行身份和上下文原有持久化。集群/指标使用明确测试替身，不计真实修复通过。最终目录→上下文绑定另做 PostgreSQL 增量复验，结果见后续记录。
- Kubernetes 1.30 schema-checked/raw admission 两模式 CEL：executor64案例×2 + validator62案例×2，共252次检查通过；覆盖新动作允许和 CPU/内存超限、临时存储、环境变量、端口、容器增删、混合动作、可变tag、越界目标拒绝。命令：`python tests/cluster_cel/verify_pr12.py`，没有访问实时集群。
- 前端生产构建通过。此后只补充小范围 smoke 及文档，不重复运行已通过的全量批次。

首次全量发现旧 host probe 没有补齐新增策略默认字段（7项失败），已修复并专项/全量复验；首次 CEL 发现表达式括号错误，已拆为可核对的变量并通过全部检查。初次 PostgreSQL 指定了不存在的测试节点，未运行测试；修正节点后上述13项通过。以上失败没有修改集群。
