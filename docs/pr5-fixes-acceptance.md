# PR3–PR5 验收缺陷修复记录

日期：2026-10-23。

范围：修复本轮验收发现的问题，保持事件、工单、独立 Agent 服务及既有 UI 协议兼容。按用户要求，不处理 RAG 迁移，不修改工作区已有的 `app/policy/` 与 `tests/test_policy_parser.py`，不接入集群写操作。

## 修复内容

| 问题 | 修复与验证 |
| --- | --- |
| 模型执行超过租约后被第二个 Runner 重复领取 | 每隔 lease/3 续租；续租失败或归属丢失时取消本地模型任务，不将续租错误记作模型错误；完成提交同时校验 RUNNING、owner、attempts 和租约有效期。慢任务跨多个租约仍只领取一次；过期领取、同 owner 旧代次均不能提交。 |
| 宿主机/WSL 时钟差导致截止判断与测试不稳定 | PostgreSQL 租约、取消与最终截止判断使用数据库时钟；测试用数据库时间构造到期记录；杀进程恢复测试等待真实租约过期，不依赖固定 450ms 延迟。 |
| Checkpointer 存在，但实际引擎恢复仍从 START 重跑 | 首次执行传入输入；未完成检查点用 `ainvoke(None)` 恢复；END 后直接取已完成状态。核对完整请求绑定；结果重放也重新校验草案。内存和真实 PostgreSQL 均经实际引擎/Runner 入口验证，诊断节点只调用一次。 |
| 模型看不到已采集的根因和日志 | Prompt 版本更新为 `pr5-2`；保留根因事件、脱敏且限长的日志、补充输入与时间趋势采样，目标 Pod 和指标优先；删除冗余原始对象文本，增加共享文本预算，避免简单移除诊断线索。 |
| `rollout restart/undo` 被误认为只读 | 只允许 rollout status/history；有限语法解析展示命令，拒绝 shell 组合、未准入资源、跨 namespace、危险/未知标志以及与结构化参数不一致的展示。仍然仅展示，不执行。 |
| Pod 名称前缀碰撞导致采错日志 | 按目标 selector 的 matchLabels/matchExpressions 匹配 Pod labels；匹配 Pod 在 namespace 列表截断前优先保留。无 labels/selector 时标记 `pod_membership_unverified`，不猜测日志归属；直接 Pod 目标使用明确名称。 |

未增加数据库表、字段或迁移；领取代次复用既有 `AnalysisRun.attempts`。部署更新代码后应重启 Agent Runner/API 与上下文 Worker，新采集和新分析使用修复后的逻辑，历史持久化结果不会自动改写。

## 验证结果

使用项目环境 `D:/Anaconda/envs/k8sAgentSystem/python.exe`，PostgreSQL 测试均在随机私有 schema 中迁移、运行并清理，不改现有业务工单。

- PR1–PR5 全量测试连续两次通过：**212 passed**，耗时分别为 112.64s、109.26s。包含新增草案反例、慢任务续租、旧代次拒绝、租约丢失取消、检查点重启重放、selector 碰撞和证据输入回归。PR6 的未提交测试明确排除。
- 真实上下文采集通过：41 个 Pod、6 组指标、13 项证据，两份目标 Pod 日志，`complete`，无采集错误。
- 修复后的真实 DeepSeek 诊断图通过：约 26.55s，4 条假设、5 条通过新校验的只读草案、13 项证据引用，`simulated=false`。
- 五个独立 OS 进程验收通过：控制面 API、上下文 Worker、Agent API、Agent Runner、Dispatcher/Reconciler。通过真实 HTTP 注入事件，观察 `QUEUED → PROCESSING → CONTEXT_READY → DIAGNOSING → DIAGNOSED`；经控制面 Session HTTP 接口读取到消息和一条 Run；Runner 租约设置为 3 秒，最终 `attempts=1`，结果为真实模型输出，Prompt 为 `pr5-2`。
- 五进程验收结束后已终止所有测试子进程，并清理本次私有 schema；没有执行 kubectl 或调用集群写工具。

测试替身不替代上述真实外部联调；一次真实模型运行也不等同于覆盖所有故障类型的诊断质量评估。

## 复现方式

在项目已安装依赖的 Python 环境中运行：

```powershell
python -c "import os,pytest; from app.core.config import Settings; os.environ['TEST_DATABASE_URL']=Settings.from_environment().database_url; raise SystemExit(pytest.main(['-q','--ignore=tests/test_policy_parser.py']))"
python -m app.context.smoke --namespace social-network --kind Deployment --name compose-post-service
python tests/pr5_process_smoke.py
```

最后一个脚本是显式启用的外部验收，不由 pytest 自动运行，会产生模型调用用量。它读取项目 `.env`，要求配置真实 MCP、Prometheus、PostgreSQL 和 `AGENT_SERVICE_MODEL=openai`；目标为第一个允许 namespace 内的 `Deployment/compose-post-service`。它在临时本地端口启动测试服务，只向新建的 `pr5_smoke_<UUID>` schema 写数据，结束时自动清理。验收使用独立测试实例的开发事件入口，不改变现有服务的认证设置。

## 保留边界

- RAG/知识库迁移按本轮用户要求延期。
- 草案校验是 PR5 的有限只读展示边界，不是 PR6 的完整 CommandPlan/执行策略；PR7 认证、审批与后续写执行仍未纳入本轮。
- 缺少 selector/labels 的工作负载（例如部分 CronJob 视图）会明确降级，不以名称猜测替代可靠归属；后续可通过 ownerReferences 链补充。
- 未增加模型驱动的自动写入、审批、修复或回滚。`DIAGNOSED` 仅表示分析完成。
