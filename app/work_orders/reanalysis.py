from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.contracts import AnalysisRequest
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.api import FaultScope
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.service import WorkOrderNotFoundError, WorkOrderService, WorkOrderStateError


async def request_reanalysis(
    session: AsyncSession,
    work_order_id: UUID,
    *,
    actor_id: str | None = None,
    reason: str | None = None,
    context_version: int | None = None,
) -> WorkOrder:
    """Bind an existing immutable context to a new analysis generation and Outbox row.

    The old result stays in history but loses its "current" status: the new Outbox row
    is the only candidate until it is dispatched and imported.
    """
    async with session.begin():
        order = await session.scalar(
            select(WorkOrder).where(WorkOrder.id == work_order_id).with_for_update()
        )
        if order is None:
            raise WorkOrderNotFoundError(str(work_order_id))
        if order.status is not WorkOrderStatus.DIAGNOSED:
            raise WorkOrderStateError(
                f"Re-analysis is only allowed in status DIAGNOSED, not {order.status}."
            )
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
        order.analysis_generation += 1
        generation = order.analysis_generation
        run_id = uuid4()
        try:
            request = AnalysisRequest(
                work_order_id=order.id,
                run_id=run_id,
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
        service._transition_in_transaction(
            order,
            WorkOrderStatus.CONTEXT_READY,
            event_type=AuditEventType.ANALYSIS_REANALYSIS_REQUESTED,
            actor_type="human",
            actor_id=actor_id,
            details=details,
        )
        await session.flush()
    return order
