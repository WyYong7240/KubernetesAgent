from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WorkOrder
from app.work_orders.service import WorkOrderService, WorkOrderStateError


class SessionViewGateway(Protocol):
    async def session_view(self, session_id: UUID) -> dict[str, Any]: ...


async def load_work_order_session(
    session: AsyncSession, work_order_id: UUID, gateway: SessionViewGateway
) -> dict[str, Any]:
    """Read the work order's bound Agent session through the service interface.

    The control plane never reads ``agent_messages``/``analysis_runs`` directly: it
    asks the Agent service, so a later split deployment needs no schema coupling.
    """
    order: WorkOrder = await WorkOrderService(session).get_work_order(work_order_id)
    requests = sorted(order.analysis_requests, key=lambda item: (item.created_at, item.id))
    bound = next((row for row in reversed(requests) if row.agent_session_id), None)
    if bound is None:
        raise WorkOrderStateError("Work order has no agent session yet.")
    view = await gateway.session_view(UUID(bound.agent_session_id))
    return {
        "work_order_id": order.id,
        "agent_session_id": bound.agent_session_id,
        "run_id": bound.run_id,
        "messages": view.get("messages", []),
        "runs": view.get("runs", []),
    }
