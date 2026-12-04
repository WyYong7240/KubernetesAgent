from __future__ import annotations

from uuid import UUID, uuid4
from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.contracts import AnalysisRequest
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.api import FaultScope
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.service import WorkOrderNotFoundError, WorkOrderService, WorkOrderStateError
from app.security.identity import order_scope_condition
from app.work_orders.transitions import DISCUSSION_STATUSES


@asynccontextmanager
async def business_transaction(session):
    if session.in_transaction():
        yield
    else:
        async with session.begin():
            yield


async def request_reanalysis(
    session: AsyncSession,
    work_order_id: UUID,
    *,
    actor_id: str | None = None,
    reason: str | None = None,
    context_version: int | None = None,
    task_type: str = "diagnose_and_plan",
    supplementary_inputs: list[dict] | None = None,
    run_id: UUID | None = None,
    automatic: bool = False,
    allow_initial: bool = False,
) -> WorkOrder:
    """Bind an existing immutable context to a new analysis generation and Outbox row.

    The old result stays in history but loses its "current" status: the new Outbox row
    is the only candidate until it is dispatched and imported.
    """
    async with business_transaction(session):
        order = await session.scalar(
            select(WorkOrder).where(WorkOrder.id == work_order_id, order_scope_condition()).with_for_update()
        )
        if order is None:
            raise WorkOrderNotFoundError(str(work_order_id))
        if run_id is not None:
            existing = await session.scalar(select(AgentAnalysisRequest).where(AgentAnalysisRequest.run_id == run_id))
            if existing is not None:
                expected = supplementary_inputs or []
                if existing.work_order_id != order.id or existing.input_payload.get("task_type") != task_type or next((v.get("content") for v in reversed(existing.input_payload.get("supplementary_inputs", [])) if v.get("role") == "user"), None) != next((v.get("content") for v in reversed(expected) if v.get("role") == "user"), None):
                    raise WorkOrderStateError("Request ID was already used for different input.")
                return order
        allowed = DISCUSSION_STATUSES if task_type == "discussion" else (
            {WorkOrderStatus.CONTEXT_READY, WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY} if allow_initial
            else {WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY})
        if order.status not in allowed:
            raise WorkOrderStateError(
                f"Re-analysis is only allowed in status DIAGNOSED or PLAN_READY, not {order.status}."
            )
        if task_type != "discussion":
            from app.validation.service import assert_no_validation
            await assert_no_validation(session, order.id)
        busy = await session.scalar(select(AgentAnalysisRequest).where(
            AgentAnalysisRequest.work_order_id == order.id,
            AgentAnalysisRequest.status.in_([AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED])))
        if busy is not None:
            if automatic:
                return order
            if order.status == WorkOrderStatus.CONTEXT_READY and busy.status == AnalysisRequestStatus.PENDING and not busy.human_requested:
                busy.status = AnalysisRequestStatus.CANCELED
                busy.last_error_code = "superseded_by_human_start"
            else:
                raise WorkOrderStateError("This session already has a queued or running turn.")
        if task_type == "discussion" and order.status == WorkOrderStatus.CONTEXT_READY:
            raise WorkOrderStateError("Start the initial analysis before discussing its result.")
        conditions = [FaultContext.work_order_id == order.id]
        if context_version is not None:
            conditions.append(FaultContext.version == context_version)
        context = await session.scalar(
            select(FaultContext).where(*conditions).order_by(FaultContext.version.desc()).limit(1)
        )
        if context is None:
            raise WorkOrderStateError("Requested context version does not belong to this work order.")

        service = WorkOrderService(session)
        await service._invalidate_pending_requests(
            order.id,
            code="superseded_by_reanalysis",
            superseded=True,
            statuses=(AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED),
        )
        order.row_version += 1
        if task_type != "discussion":
            order.analysis_generation += 1
        generation = order.analysis_generation
        run_id = run_id or uuid4()
        try:
            request = AnalysisRequest(
                work_order_id=order.id,
                run_id=run_id,
                task_type=task_type,
                supplementary_inputs=supplementary_inputs or [],
                attempt_count=order.attempt_count,
                analysis_generation=generation,
                context_version=context.version,
                context_hash=context.context_hash,
                authorized_scope=FaultScope(
                    cluster=context.cluster,
                    namespace=context.namespace,
                    workload={"kind": context.workload_kind, "name": context.workload_name},
                ),
                context_snapshot={**context.payload, "evidence": context.evidence},
            )
        except ValueError as error:
            raise WorkOrderStateError(
                "Stored context cannot be bound to the gateway contract; re-collect it first."
            ) from error

        session.add(
            AgentAnalysisRequest(
                work_order_id=order.id,
                human_requested=not automatic,
                fault_context_id=context.id,
                run_id=run_id,
                attempt_count=request.attempt_count,
                analysis_generation=generation,
                context_version=context.version,
                context_hash=request.context_hash,
                input_hash=request.input_hash,
                input_payload=request.model_dump(mode="json"),
                status=AnalysisRequestStatus.PENDING,
            )
        )
        details = {
            "run_id": str(run_id),
            "context_version": context.version,
            "analysis_generation": generation,
        }
        if reason:
            details["reason"] = reason
        if order.status != WorkOrderStatus.CONTEXT_READY and task_type != "discussion":
            service._transition_in_transaction(
                order, WorkOrderStatus.CONTEXT_READY,
                event_type=AuditEventType.ANALYSIS_REANALYSIS_REQUESTED,
                actor_type="human", actor_id=actor_id, details=details)
        else:
            from app.audit.service import append_audit_event
            append_audit_event(session, work_order_id=order.id,
                event_type=AuditEventType.ANALYSIS_REANALYSIS_REQUESTED,
                actor_type="human", actor_id=actor_id, details={**details, "task_type": task_type})
        await session.flush()
    return order
