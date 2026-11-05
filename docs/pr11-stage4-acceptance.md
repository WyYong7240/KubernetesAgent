> 2026-11-05 当前项目状态：**PR11 验收完成，已知例外保留**。按用户决定暂不处理受控试点问题；真实模型诊断链路已跑通，但模型只生成只读调查候选，修复闭环0/1，不改记为实测通过。日志截断/证据不足、负向浏览器和恢复专项剩余覆盖详见 [验收收尾与例外清单](pr11-acceptance-closeout-20261105.md)。本轮只同步文档，README不改，生产写入/有限自动执行未启用。下方旧日期内容为历史记录，以本条收尾状态为准。

# PR11 第四阶段真实失败场景验收

本记录由实际持久账本与收尾报告生成。README 不修改，前三阶段账本保留。
阶段四完整通过要求每个场景的 live 测试和清理均成功，替身测试不计入。

使用原隔离命名空间/目标，每个场景新建受限 schema 与角色，显式审批有限恢复资格。
缺数据、低流量、过期数据由受控探针故障产生：实际请求停止、变慢、HTTP 404 或指标端点 503；
不伪造 Prometheus 数值，不缩短 300 秒连续健康窗口或 600 秒期限，不修改数据库时钟/截止时间。
所有正常和逆向请求经过实际 mTLS executor、Kubernetes API、永久准入与受限身份。

响应丢失场景由临时挂载的验收入口丢弃一次真实成功的逆向 PATCH 响应；这是受控故障注入，
不宣称制造了真实网络故障。PDB 阻止逆向预检；额外准入仅对精确 executor/目标的实际缩容写入
返回拒绝而允许 dry-run，验证持久意图之后的写失败。临时入口及策略在收尾中撤回。
取消覆盖观察期、补偿排队、补偿后观察，以及实际 PATCH 成功但响应仍被保留期间。
重启场景使用独立 Worker 子进程及真实 executor Pod rollout，核对重启后的请求计数。

进程中断首测发现：旧的健康观察期限加投递宽限先于过期租约恢复生效，导致
SUBMITTING 意图被通用超时转人工，未经过预期的只读核对。已修复调度器：以不可变
COMPENSATION_SUBMITTING 事件时间限定恢复投递窗口；该阶段 processor 只执行 GET。
窗口耗尽或缺少意图时仍按补偿结果未知转人工，不重发 PATCH。新增正常核对、过期意图和
远端持续不可用三种回归，验证/工作流共35 passed；实机重跑结论按下表计数。
修复版镜像与构建位置见 [构建回执](../dist/pr11-stage4-recovery-image.json)。前四项通过结果
来自修复前镜像；后续受影响路径使用修复版 Worker/镜像，逐项原始记录保留版本与历史失败。

业务信号来自 nginx 的客户端合成流量，候选手工编写，不证明真实业务故障或模型诊断质量。
人工收尾恢复目标4副本与上一会话配置，和自动补偿分开记账；每批恢复 Deny 并停止 executor。

2026-11-04 缺数据首轮因操作端 SSH 隧道中断而停止，不计通过。已独立核对恢复
Deny/执行器0/目标4及基线配置，见 [中断恢复回执](../dist/pr11-stage4-missing-a7639a61-recovery.json)。
操作工具增加保活、发送前重连及私有恢复快照；不重放结果不确定的命令。
断线重连只读实测通过，剩余场景用新隔离会话继续，最终结论以下表为准。

当前计入通过：**17/17**。阶段四已完成；PR11 整体验收仍包含第五阶段。

| 场景 | 结果 | 结论 | 证据 |
| --- | --- | --- | --- |
| cancel_observing | 通过 | verification_canceled | [pr11-stage4-cancel_observing-12bd0362.json](../dist/pr11-stage4-cancel_observing-12bd0362.json) |
| target_drift | 通过 | target_changed | [pr11-stage4-target_drift-361be6e9.json](../dist/pr11-stage4-target_drift-361be6e9.json) |
| compensation | 通过 | rollback_health_confirmed | [pr11-stage4-compensation-b33a9757.json](../dist/pr11-stage4-compensation-b33a9757.json) |
| compensation_blocked | 通过 | compensation_precheck_failed | [pr11-stage4-compensation_blocked-09aba6e7.json](../dist/pr11-stage4-compensation_blocked-09aba6e7.json) |
| inverse_rejected | 通过 | compensation_effect_unknown | [pr11-stage4-inverse_rejected-29a65aaa.json](../dist/pr11-stage4-inverse_rejected-29a65aaa.json) |
| inverse_response_lost | 通过 | compensation_effect_unknown | [pr11-stage4-inverse_response_lost-bfbd1a2f.json](../dist/pr11-stage4-inverse_response_lost-bfbd1a2f.json) |
| inverse_crash | 通过 | compensation_effect_unknown | [pr11-stage4-inverse_crash-3b9ad087.json](../dist/pr11-stage4-inverse_crash-3b9ad087.json) |
| missing | 通过 | health_insufficient | [pr11-stage4-missing-f28ecf31.json](../dist/pr11-stage4-missing-f28ecf31.json) |
| low_traffic | 通过 | health_insufficient | [pr11-stage4-low_traffic-5fc07099.json](../dist/pr11-stage4-low_traffic-5fc07099.json) |
| stale | 通过 | health_insufficient | [pr11-stage4-stale-971b3566.json](../dist/pr11-stage4-stale-971b3566.json) |
| alert_persists | 通过 | health_unhealthy | [pr11-stage4-alert_persists-a4934772.json](../dist/pr11-stage4-alert_persists-a4934772.json) |
| expired | 通过 | compensation_precheck_failed | [pr11-stage4-expired-436e589a.json](../dist/pr11-stage4-expired-436e589a.json) |
| restart_failure | 通过 | health_unhealthy | [pr11-stage4-restart_failure-eed2c7fb.json](../dist/pr11-stage4-restart_failure-eed2c7fb.json) |
| cancel_compensating | 通过 | verification_canceled | [pr11-stage4-cancel_compensating-615cf06d.json](../dist/pr11-stage4-cancel_compensating-615cf06d.json) |
| cancel_rollback | 通过 | verification_canceled | [pr11-stage4-cancel_rollback-2da91c89.json](../dist/pr11-stage4-cancel_rollback-2da91c89.json) |
| cancel_inflight | 通过 | verification_canceled | [pr11-stage4-cancel_inflight-3888cb4d.json](../dist/pr11-stage4-cancel_inflight-3888cb4d.json) |
| worker_restart | 通过 | health_confirmed | [pr11-stage4-worker_restart-0782fef8.json](../dist/pr11-stage4-worker_restart-0782fef8.json) |

最终独立集群检查见 [收尾状态](../dist/pr11-stage4-final-state.json)，源码记录见 [来源清单](../dist/pr11-stage4-source-manifest.json)。

本次持续跟踪完成剩余六项；Worker 首次因本地 LAN HTTP origin 配置被安全校验拒绝，修正为与本地测试 API 一致的回环来源后，新会话通过。没有关闭安全校验。并发取消首测的领取时序误判亦已修正并复验。所有失败尝试仍保留，不计为通过。

Worker 重启场景完成实际进程停止/启动与执行器 rollout，旧令牌投递不改账本，最终健康确认并释放目标互斥；补偿次数0。一次补偿场景的探针故障由操作侧独立恢复，不将副本恢复解释为修复真实业务故障。

本矩阵没有调用模型，因而没有模型准确率或模型费用结论；不替代真实事件诊断试点、负向界面/人工解除互斥及控制面与 Agent/Checkpoint 一致备份恢复演练。未提交或推送，README 未改。
