from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEvent
from app.models.enums import AuditEventType, WorkOrderStatus


def append_audit_event(
    session: AsyncSession,
    *,
    work_order_id: UUID,
    event_type: AuditEventType,
    actor_type: str,
    actor_id: str | None = None,
    from_status: WorkOrderStatus | None = None,
    to_status: WorkOrderStatus | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    from app.security.identity import current_principal, current_request_id
    identity = current_principal.get()
    details = dict(details or {})
    if current_request_id.get():
        details["request_id"] = current_request_id.get()
    if identity and (actor_type == "human" or actor_type == "ingress"):
        actor_id = identity.id
    event = AuditEvent(
        work_order_id=work_order_id,
        event_type=event_type,
        actor_type=actor_type,
        actor_id=actor_id,
        from_status=from_status,
        to_status=to_status,
        details=details or {},
    )
    session.add(event)
    return event
