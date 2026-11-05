> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

# PR11 第五阶段验收

2026-11-04。第五阶段进行中，PR11 整体验收未完成。README 未修改。

## 已实际执行

SSH 可用，开始时 executor=0、bootstrap lock=Deny、目标4/4。以下操作没有启动执行器或向目标发出 PATCH。

1. PostgreSQL `pg_export_snapshot()` 下读取全库表摘要，并让容器内 PostgreSQL 16 `pg_dump --snapshot` 使用同一快照。归档留在服务器容器私有0700目录，不进代码库；恢复只创建新的 `pr11_restore_*` 数据库，未覆盖原库。逐表行数、内容摘要和用户触发器匹配。
2. 对原正常会话、补偿结果未知会话和告警持续会话在恢复库中的 API/executor 账号逐一运行 `validate_runtime_database`，六项受限身份检查通过，历史执行事件可读。不启动任何恢复队列，不重新 PATCH。
3. 在恢复库的 ESCALATED 账本上通过真实 API 登录与真实 MCP Kubernetes GET 观察目标。错误 RV 返回409；匹配 UID/RV 的人工解除互斥返回200；相同请求重复200且只记一条 MANUAL_RELEASE。工单仍为 ESCALATED。原库互斥和事件未修改。此项是恢复库 API 验收，不等于浏览器界面验收。
4. 首次发现原库 Checkpoint 表为空，未将空表备份作为完整恢复通过。随后仅在隔离恢复库中用 recorded 模型和真实 AnalysisRunner 构造模拟 Session/Run/消息/非空 Checkpoint，再将此库整库快照恢复到第二个新库。恢复后调用实际 LangGraph engine 读取已结束 Checkpoint，使用一旦调用模型即失败的模型边界；成功返回相同诊断，模型调用0。

## 证据

- [首轮整库恢复](../dist/pr11-stage5-restore-3f899e825ae0.json)
- [受限账号与真实观察/人工处置](../dist/pr11-stage5-recovery-check-pr11_restore_3f899e825ae0.json)
- [明确标记为模拟数据的 Checkpoint fixture](../dist/pr11-stage5-checkpoint-fixture.json)
- [含非空 Checkpoint 的第二轮恢复](../dist/pr11-stage5-restore-060db4d23fab.json)
- [恢复后 Checkpoint 重放](../dist/pr11-stage5-checkpoint-replay.json)

Checkpoint fixture 前两次失败保留在隔离库 AnalysisRun 中：Windows Proactor 与 psycopg 不兼容；切换 Selector 后，迁移身份被 runtime Checkpoint 身份校验拒绝。最终 fixture 使用显式 owner setup 创建隔离测试数据，未修改部署端身份校验或生产配置。该 owner fixture 的重放不证明受限 Checkpoint 身份运行已验收。

## 尚未完成

- 非生产真实事件或明确标记的受控故障→真实模型诊断→候选→沙箱/dry-run→审批→执行→连续健康确认。现有模型配置存在，但本轮没有调用真实模型，未产生模型质量或费用结论。正在确认事件来源。
- 负向状态及人工解除互斥的浏览器界面实测；目前通过的是恢复库 API 路径。
- 非空 Checkpoint 的受限专用运行身份复验，以及恢复后的 Alembic metadata check。

第四阶段仍为17/17通过。第五阶段以上分项完成不能替代全部通过；生产写入和有限自动执行未启用。

## 2026-11-04 20:48 受控故障试点结果

用户确认使用隔离服务受控故障。实际修改4个已有容器的可写 nginx 配置，使 `/index.html` 返回503、`/` 探针仍成功；探针访问真实 `/index.html`，配置仅存于容器临时层。Deployment 模板与镜像未植入故障。滚动重建可以撤销故障，但本轮没有把预期修复动作告诉模型。

**真实模型诊断链路已跑通；修复闭环未通过，单个受控事件为0/1。**

- 基础设施首测 `e064e7bd`：实际错误率0.6631、原告警1，事件/上下文入库，但隔离 Agent 的服务内部令牌不一致，提交401，没有实际模型调用。修正测试运行配置，并增加 SUBMITTED 检查，失败会话保留。
- 有效模型运行 `1517e203`：实际错误率0.7254、原告警1；canonical事件→ContextWorker→持久Outbox→真实Agent API202→真实 `deepseek-flash` LangGraph/Checkpoint→结果导入及独立候选校验完成。诊断明确指出 nginx SIGHUP/重载与路径特定异常的关联，但现有采集日志在重载附近截断，缺少完整故障后日志/运行配置/路径路由证据。模型选择继续只读排查，生成5条被策略接受的查询候选，没有 restart 候选。没有替换候选或绕过审批，没有进入沙箱、审批及写执行，executor PATCH审计为空。
- 人工滚动重启撤销故障，与模型修复分开记录。两个会话均完成收尾。独立检查时间为 **12:47:56 UTC / 北京时间20:47:56**：executor0、锁Deny、目标4/4、无活动executor Pod、配置已恢复。

本轮不提供模型 token/费用数值：实际 usage 与账单未采集。单次模型输出不能推断通用准确率；查询候选符合保守诊断边界，但不能计为自愈成功。下一步应补充真实故障后证据并验证正常多轮调查能力，不能以手写重启候选补齐通过。

证据：[运行汇总](../dist/pr11-stage5-controlled-summary.json)、[真实模型结果](../dist/pr11-stage5-controlled_incident-1517e203.json)、[首测失败](../dist/pr11-stage5-controlled_incident-e064e7bd.json)、[最终状态](../dist/pr11-stage5-controlled-final-state.json)、[源码冻结记录](../dist/pr11-stage5-controlled-source-manifest.json)。可复现入口 `tools/pr11_run_stage5.py --user <operator>` 交互读取密码；不会在参数或文件持久化密码。
