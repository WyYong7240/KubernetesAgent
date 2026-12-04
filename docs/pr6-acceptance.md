# PR6：结构化修复候选与控制面策略

日期：2026-10-23。PR5 修复基线为本地提交 `8e8be88`。本轮不迁移 RAG，不接入写执行端点。

## 已交付的流程

```text
事件 → Worker 只读采集（含策略事实）→ Outbox → 独立 Agent 分析/规划
→ v2 plan_candidates → Reconciler 独立策略审查
  ├─ 全部候选通过且有变更候选 → DIAGNOSED → PLAN_READY
  └─ 只有查询、没有候选或存在拒绝 → DIAGNOSED
```

每项候选是独立备选方案，不表示按列表顺序自动执行。候选包含规范参数、展示命令、证据、前置条件、预期差异、风险、验证条件和失败处置。Agent 只填写严格 schema，不绑定执行工具；控制面不接受模型自报的校验成功或执行路由。

`AnalysisResult.schema_version=2.0` 新增 `plan_candidates`，继续接受 v1 结果；旧版 `command_drafts` 仍按 PR5 的只读展示协议处理。LangGraph 使用 Prompt `pr6-1`；旧 checkpoint 缺少候选时可恢复为无计划的分析结果。普通 Chat 的只读工具权限保持原有边界。

## 首期动作和拒绝规则

| 候选 | 本地策略 |
| --- | --- |
| 查询 | get/describe/logs/top、rollout status/history；资源种类和 namespace 白名单，不允许 Secret、跨范围、Shell 或未知标志 |
| Deployment 扩容 | 当前副本至少 1；单次增加 1–5；最终不超过 50；HPA 管理对象拒绝；补偿必须恢复快照副本数 |
| Deployment 滚动重启 | 当前至少 2 副本、未暂停且策略为 RollingUpdate；已知 PDB 允许扰动；明确不可逆，失败升级人工，不伪造回滚命令 |

所有变更必须有匹配的目标名称、UID、resourceVersion、副本前置条件、证据、验证窗口及预期差异。namespace 必须在本地 `CONTEXT_ALLOWED_NAMESPACES`，cluster 必须匹配 `CONTEXT_CLUSTER_ID`；namespace 的 `ops-agent.io/enrolled` 必须为字符串 `"true"`。上下文快照超过 900 秒或时钟异常时拒绝。

变更风险由控制面计算，至少 medium；模型不能降低。验证规则必须包括预期可用副本数，数值必须有限、窗口为 30–3600 秒。拒绝缺失/伪造证据、错误补偿目标、展示命令与参数不一致、缩容、任意主机/路由字段和其他未开放动作。

解析采用有限 kubectl 语法与分词/语义检查，接受资源别名和 `--flag=value`，生成规范字段。拒绝 Shell 控制符、管道、重定向、变量/命令替换、重复/未知标志。不会启动 Shell 或执行展示命令。

## 只读策略事实

Deployment 上下文增加 `policy_facts`：namespace 接入标记、目标 HPA 归属、匹配 PDB 的可扰动数及采集时间。通过现有只读 MCP `resources_get/resources_list` 获取，模型无权提供或修改这些事实。只读身份需要读取选定 namespace 的元数据以及该 namespace 内的 HPA/PDB；读取失败时变更保持拒绝。

真实 MCP 的成功空列表为空文本，非空列表为表格。采集器校验完整列表、namespace、资源类型，并逐对象读取 HPA/PDB 详情；错误、截断、分页未完成、对象解析失败或未知 selector 保持 unknown。匹配 PDB 的 observedGeneration 必须与 generation 一致。成功完整列表中没有匹配 PDB 时，表示无 PDB 阻塞；值 1 是策略表示，不是集群预留的扰动容量。

PR6 是基于有时效的采集快照做静态审查，不保证目标在审查后未变化。PR8 仍需目标 API dry-run，PR10 执行前仍须再次检查 UID/resourceVersion、HPA/PDB 等条件并使用原子前置条件。

## 不可变计划与 API/UI

- 迁移 `20261023_0008` 新增 `command_plans` 和计划审计事件；不重建旧表，不改写历史分析。PostgreSQL trigger 拒绝计划 UPDATE/DELETE；降级存在计划或计划审计时主动报错，需另行规划归档。
- 计划版本在工单行锁下分配；`run_id + candidate_index` 唯一。规范哈希覆盖计划语义、控制面风险、Session/Run、处理轮次、上下文/完整输入哈希、集群及策略/能力版本；字段顺序和展示格式不影响同一规范计划的哈希。
- 诊断导入、计划记录、审计和状态迁移在同一事务中提交。确认丢失不会重复创建计划，错误 Session/工单/处理轮次、取消和迟到结果不能生效。
- `GET /api/v1/work-orders/{id}` 和关联 `/session` 返回 `command_plans`。Session 投影由控制面附加自己的决策，不跨服务写 Agent 消息表。
- 分析结果页展示当前/历史版本、静态通过/拒绝、规范参数、风险、预期差异、快照、验证与失败处置。当前分析标记不是审批有效性或可执行性的证明。
- DIAGNOSED/PLAN_READY 可显式重新分析，产生新 Run/计划版本并保留历史；后续验证/审批状态不开放此入口。重新分析复用既有上下文，不刷新过期快照。

能力注册表 `pr6-offline-v1` 固定开放的计划语义；所有计划 `execution_enabled=false`，写候选的执行路由为 `UNAVAILABLE`。PR8/PR10 接真实通道时必须独立验证能力、身份及安全边界。PLAN_READY 只表示静态就绪。

## 验证记录

- 全量回归（含真实 PostgreSQL）**282 passed**，耗时 155.10 秒；最终 RollingUpdate/PDB selector 补充后，受影响模块复验 **92 passed**（28.84 秒）。

- 真实 PostgreSQL 覆盖空库升级、PR5 上一版本数据保留、ORM/迁移一致性、并发/重复结果导入、新分析版本、只读流程、拒绝原因、取消与绑定隔离、计划不可变。
- 策略测试覆盖注入、危险动作、越界副本、Secret、namespace、缺失 UID/版本、快照过期、HPA/PDB、未知事实、补偿、验证条件和哈希稳定性；采集测试覆盖真实 MCP 格式、截断和过期 PDB。
- 前端 `npm run build` 通过。独立无头 Chrome 的 1440×1000、390×844 展示检查通过，无页面脚本错误和整页横向溢出；该页面验收使用明确的 HTTP 测试数据，不调用模型或集群。
- 真实 MCP/Prometheus：41 Pod、6 组指标、16 项证据，采集 complete；namespace 接入标记为 false，HPA 为 false，无匹配 PDB 阻塞。没有改动集群标签或权限。
- 真实模型五进程 HTTP 闭环：普通分析生成 5 个查询候选，控制面独立审查全部通过，停在 DIAGNOSED；Runner 3 秒租约下 attempts=1，Session 可经控制面读取。
- 合成扩容验收工单使用真实上下文、模型及五进程链路：模型提出副本 4→5 的 scale 候选和 3 个查询候选。扩容仅因 `target_not_enrolled` 被控制面拒绝，3 个查询通过，工单保留 DIAGNOSED。该工单明确标注规划验收，不宣称真实服务发生故障；所有执行标志为 false，隔离 schema 和子进程已清理。
- 合法扩容/重启到 PLAN_READY 的通过路径使用真实 PostgreSQL 与确定性候选验证；未将其宣称为真实模型的获准写入或集群修复验收。

桌面和手机截图：[桌面](images/pr6-plans.png)、[手机](images/pr6-plans-mobile.png)。

## 运行与复验

在项目 Python 环境中先升级迁移，再重启控制面 API、上下文 Worker、Agent API/Runner 和 Dispatcher；运行入口与 PR5 相同：

```powershell
python -m alembic upgrade head
python -m pytest -q  # PostgreSQL 项需 TEST_DATABASE_URL
python -m app.context.smoke --namespace social-network --kind Deployment --name compose-post-service
python tests/pr5_process_smoke.py
python tests/pr5_process_smoke.py --change-candidate
cd k8sAgentUI
npm run build
```

两个 process smoke 均显式调用真实模型并产生用量，在随机私有 schema 中运行；不会执行候选命令。UI 复验为 `node tests/pr6_ui_smoke.cjs`，需要可导入 playwright 和已安装的 Chrome，并先构建前端。

历史上下文没有 `policy_facts` 时，变更会以缺失安全事实被拒绝；升级不会补写或重新审查历史 Run。当前集群若希望在未来通过变更计划静态审查，需由操作者明确接入 namespace 并重新采集上下文；本轮没有自动修改该标记，也不需要提前开放写权限。

后续仍为 PR7 可信身份与权限、PR8 沙箱/真实 dry-run、PR9 人工审批、PR10 受控执行及 PR11 效果验证。RAG 继续延期。
