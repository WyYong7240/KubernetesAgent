"""PR6A stage controls and workflow defaults; no model calls in the control plane."""
from __future__ import annotations

import re
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.audit.service import append_audit_event
from app.db.models import AgentAnalysisRequest, WorkflowPolicy, WorkOrder
from app.models.enums import AnalysisRequestStatus, AuditEventType, AutomationMode, WorkOrderStatus
from app.work_orders.service import WorkOrderService, WorkOrderStateError
from app.work_orders.transitions import TERMINAL_STATUSES


async def policy_view(session: AsyncSession) -> dict:
    row = await session.scalar(select(WorkflowPolicy).order_by(WorkflowPolicy.revision.desc()).limit(1))
    return {"revision": row.revision, "default_mode": row.default_mode, "sources": row.sources} if row else {
        "revision": 0, "default_mode": "manual_only", "sources": {}}


async def resolve_mode(session: AsyncSession, event):
    if "automation_mode" in event.model_fields_set:
        return event.automation_mode, "event"
    policy = await policy_view(session)
    if event.source in policy["sources"]:
        return AutomationMode(policy["sources"][event.source]), "source_policy"
    return AutomationMode(policy["default_mode"]), "system_default"


def turn_kind(message: str) -> str:
    if re.search(r"不要|无需|不需要|不应|不想|不再|暂不|先不|别生成|do not|don't|without", message, re.I):
        return "discussion"
    if re.search(r"(?:生成|制定|输出|给出|更新|再给).{0,20}(?:自愈|修复|候选).{0,10}(?:草案|方案|策略|计划)|(?:generate|create|revise).{0,30}(?:draft|plan)", message, re.I):
        return "diagnose_and_plan"
    return "discussion"


async def set_control(session: AsyncSession, order_id: UUID, *, mode: str, control_mode: str,
                      revision: int, actor: str, reason: str):
    async with session.begin():
        service = WorkOrderService(session)
        order = await service._get_work_order_for_update(order_id)
        if order.control_revision != revision:
            raise WorkOrderStateError("Control revision changed; refresh before retrying.")
        if order.status in (TERMINAL_STATUSES - {WorkOrderStatus.FAILED, WorkOrderStatus.ESCALATED}) or order.status in {WorkOrderStatus.EXECUTING, WorkOrderStatus.VERIFYING, WorkOrderStatus.CANCEL_REQUESTED}:
            raise WorkOrderStateError("This stage does not allow changing control mode.")
        if mode == "manual_only" and control_mode == "automatic":
            raise WorkOrderStateError("Manual-only policy cannot resume automatic processing.")
        previous = {"automation_mode": order.automation_mode.value, "control_mode": order.control_mode}
        from app.approvals.service import close
        approval_closed = await close(session, order, reason="control_changed")
        order.automation_mode = AutomationMode(mode)
        order.control_mode = control_mode
        if not approval_closed:
            order.control_revision += 1
        order.mode_source = "human"
        if control_mode == "automatic" and order.status == WorkOrderStatus.WAITING_MANUAL:
            service._transition_in_transaction(order, WorkOrderStatus.QUEUED,
                event_type=AuditEventType.STATUS_CHANGED, actor_type="human", actor_id=actor)
            order.next_run_at = await service._database_now()
        # Re-enable an undispatched automatic intent on resume. Explicit human
        # intents already authorize their current stage; later stages remain gated.
        append_audit_event(session, work_order_id=order.id, event_type=AuditEventType.STATUS_CHANGED,
            actor_type="human", actor_id=actor, details={"action": "control_changed", "previous": previous,
            "automation_mode": mode, "control_mode": control_mode, "control_revision": order.control_revision, "reason": reason})
        if control_mode == "automatic" and order.status == WorkOrderStatus.CONTEXT_READY:
            from app.work_orders.reanalysis import request_reanalysis
            await request_reanalysis(session, order_id, actor_id=actor, reason=reason, automatic=True, allow_initial=True)
        await session.flush()
    return order


async def refresh_context(session: AsyncSession, order_id: UUID, *, actor: str, reason: str):
    async with session.begin():
        service = WorkOrderService(session)
        order = await service._get_work_order_for_update(order_id)
        if order.status not in {WorkOrderStatus.CONTEXT_READY, WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY}:
            raise WorkOrderStateError("Context refresh is unavailable in the current stage.")
        from app.validation.service import assert_no_validation
        await assert_no_validation(session, order.id)
        busy = await session.scalar(select(AgentAnalysisRequest.id).where(
            AgentAnalysisRequest.work_order_id == order.id,
            AgentAnalysisRequest.status.in_([AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED])))
        if busy is not None:
            raise WorkOrderStateError("Wait for the active turn before refreshing context.")
        order.analysis_generation += 1
        order.auto_retry_count = 0
        order.last_error_code = None
        order.next_run_at = await service._database_now()
        service._transition_in_transaction(order, WorkOrderStatus.QUEUED,
            event_type=AuditEventType.STATUS_CHANGED, actor_type="human", actor_id=actor,
            details={"action": "refresh_context", "reason": reason})
        await session.flush()
    return order
