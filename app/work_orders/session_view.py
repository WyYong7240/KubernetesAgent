from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WorkOrder
from app.work_orders.service import WorkOrderService, WorkOrderStateError


class SessionViewGateway(Protocol):
    async def session_view(self, session_id: UUID) -> dict[str, Any]: ...


async def load_work_order_session(
    session: AsyncSession, work_order_id: UUID, gateway: SessionViewGateway, *, before_sequence: int | None = None
) -> dict[str, Any]:
    """Read the work order's bound Agent session through the service interface.

    The control plane never reads ``agent_messages``/``analysis_runs`` directly: it
    asks the Agent service, so a later split deployment needs no schema coupling.
    """
    order: WorkOrder = await WorkOrderService(session).get_work_order(work_order_id)
    requests = sorted(order.analysis_requests, key=lambda item: (item.created_at, item.id))
    bound = next((row for row in reversed(requests) if row.agent_session_id), None)
    session_id = bound.agent_session_id if bound else order.agent_session_id
    if not session_id:
        if not order.fault_contexts or not hasattr(gateway, "ensure_session"):
            raise WorkOrderStateError("Work order has no agent session yet.")
        # GET remains a read-only projection except this idempotent Session ensure.
        from app.security.identity import current_principal
        identity = current_principal.get()
        if identity and not identity.development:
            context = max(order.fault_contexts, key=lambda c: c.version)
            ensured = await gateway.ensure_session(work_order_id, authorized_scope={"cluster": context.cluster, "namespace": context.namespace})
        else:
            ensured = await gateway.ensure_session(work_order_id)
        if ensured.get("work_order_id") != str(order.id) or ensured.get("session_type") != "work_order":
            raise WorkOrderStateError("Agent returned an invalid Session binding.")
        session_id = str(UUID(ensured["session_id"]))
        async with session.begin():
            from sqlalchemy import select
            current = await session.scalar(select(WorkOrder).where(WorkOrder.id == order.id).with_for_update())
            current.agent_session_id = session_id
    view = await gateway.session_view(UUID(session_id), before_sequence=before_sequence) if before_sequence is not None else await gateway.session_view(UUID(session_id))
    if view.get("work_order_id", str(order.id)) != str(order.id) or view.get("session_type", "work_order") != "work_order":
        raise WorkOrderStateError("Agent Session is not bound to this work order.")
    # Policy decisions belong to the control plane and are projected beside the
    # bound Session; no cross-service writes to Agent messages.
    from app.policy.views import plan_responses
    return {
        "work_order_id": order.id,
        "agent_session_id": session_id,
        "run_id": bound.run_id if bound else None,
        "messages": view.get("messages", []),
        "runs": view.get("runs", []),
        "command_plans": plan_responses(order),
    }
