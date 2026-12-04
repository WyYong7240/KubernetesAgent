"""Summarize retained real-case evidence; cleanup is required to count a pass."""
import json
from pathlib import Path
from datetime import UTC, datetime
from pr11_run_stage4 import CASES

ROOT=Path(__file__).resolve().parents[1]


def main():
    reports=[]
    for path in sorted((ROOT/'dist').glob('pr11-stage4-*.json'),key=lambda p:p.stat().st_mtime):
        if path.name.endswith(('-database.json','-cleanup.json')) or path.name=='pr11-stage4-summary.json': continue
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('case') not in CASES: continue
        cleanup_path=path.with_name(path.stem+'-cleanup.json')
        cleanup=json.loads(cleanup_path.read_text()) if cleanup_path.exists() else {}
        reports.append({'case':value['case'],'passed':value.get('passed') is True and cleanup.get('returncode')==0,
            'evidence':'dist/'+path.name,'cleanup':'dist/'+cleanup_path.name,
            'reason':(value.get('result') or {}).get('reason'),'elapsed_seconds':value.get('elapsed_seconds'),
            'execution_id':value.get('execution_id'),'schema':value.get('schema')})
    latest={r['case']:r for r in reports}
    passed=[case for case in CASES if latest.get(case,{}).get('passed')]
    missing=[case for case in CASES if case not in passed]
    summary={'updated_at':datetime.now(UTC).isoformat(),'passed_count':len(passed),'planned_count':len(CASES),
             'complete':not missing,'remaining':missing,'results':list(latest.values()),'attempts':reports}
    (ROOT/'dist/pr11-stage4-summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    rows=['| 场景 | 结果 | 结论 | 证据 |','| --- | --- | --- | --- |']
    for case in CASES:
        r=latest.get(case)
        rows.append(f"| {case} | {'通过' if r and r['passed'] else '待完成'} | {r['reason'] if r else '—'} | "+
                    (f"[{Path(r['evidence']).name}](../{r['evidence']})" if r else '—')+' |')
    doc='''# PR11 第四阶段真实失败场景验收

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

'''
    doc+=f"当前计入通过：**{len(passed)}/{len(CASES)}**。阶段四{'已完成' if not missing else '尚未完成'}；PR11 整体验收仍包含第五阶段。\n\n"
    doc+='\n'.join(rows)+'\n'
    (ROOT/'docs/pr11-stage4-acceptance.md').write_text(doc,encoding='utf-8')
    print(json.dumps({'passed_count':len(passed),'planned_count':len(CASES),'remaining':missing}))


if __name__=='__main__':main()
