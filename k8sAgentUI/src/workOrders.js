export const statuses = {
  RECEIVED: ["已接收", "neutral"],
  WAITING_MANUAL: ["待人工触发", "amber"],
  QUEUED: ["等待领取", "blue"],
  PROCESSING: ["上下文处理中", "blue"],
  CONTEXT_READY: ["上下文已就绪", "teal"],
  DIAGNOSING: ["分析中", "blue"],
  DIAGNOSED: ["诊断已完成", "teal"],
  PLAN_READY: ["计划已就绪", "teal"],
  SANDBOX_PASSED: ["沙箱已通过", "teal"],
  DRY_RUN_PASSED: ["校验已通过", "teal"],
  PENDING_APPROVAL: ["待审批", "amber"],
  EXECUTING: ["执行中", "blue"],
  VERIFYING: ["验证中", "blue"],
  CANCEL_REQUESTED: ["取消请求中", "amber"],
  CANCELED: ["已取消", "neutral"],
  FAILED: ["处理失败", "red"],
  ESCALATED: ["待人工接管", "amber"],
  RESOLVED: ["已修复", "teal"],
  ROLLED_BACK: ["已回滚", "neutral"],
};
export const modes = {
  manual_only: "人工逐阶段",
  auto_triage: "自动至草案",
  auto_validate: "自动验证",
  approval_required: "审批后执行",
  auto_execute_limited: "有限自动执行",
};
export const actions = {
  trigger: "开始采集上下文",
  analyze: "开始分析并生成草案",
  "refresh-context": "重新采集上下文",
  retry: "重新处理",
  reanalyze: "重新分析",
  cancel: "取消工单",
};
export const auditLabels = {
  "plan.validated": "计划策略校验",
  "plan.ready": "修复计划就绪",
  "work_order.created": "创建工单",
  "root_cause_event.received": "接收根因事件",
  "work_order.status_changed": "更新工单状态",
  "work_order.manual_triggered": "人工触发处理",
  "work_order.retry_requested": "人工重新处理",
  "work_order.cancellation_requested": "请求取消工单",
  "worker.claimed": "Worker 领取工单",
  "worker.lease_renewed": "Worker 续期",
  "worker.lease_recovered": "回收过期任务",
  "worker.retry_scheduled": "安排自动重试",
  "worker.failed": "Worker 处理失败",
  "worker.demo_completed": "演示任务完成",
  "context.collected": "采集故障上下文",
  "analysis.submitted": "提交分析任务",
  "analysis.completed": "导入分析结果",
  "analysis.failed": "分析失败",
  "analysis.canceled": "分析已取消",
  "analysis.reanalysis_requested": "请求重新分析",
};
export const statusLabel = (value) =>
  statuses[value]?.[0] || value || "未知状态";
export const statusTone = (value) => statuses[value]?.[1] || "neutral";
export function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(date);
}
export const shortId = (id) => id?.slice(0, 8).toUpperCase() || "—";
