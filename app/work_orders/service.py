from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import re
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.audit.service import append_audit_event
from app.db.models import AgentAnalysisRequest, RootCauseEvent, WorkOrder
from app.models.api import RootCauseEventCreate
from app.models.enums import AnalysisRequestStatus, AuditEventType, AutomationMode, WorkOrderStatus
from app.work_orders.transitions import InvalidStateTransition, ensure_transition
from app.security.identity import order_scope_condition

SENSITIVE_KEY = re.compile(r"(?:api[-_]?key|authorization|password|secret|token)", re.IGNORECASE)


class WorkOrderNotFoundError(LookupError):
    pass


class WorkOrderStateError(ValueError):
    pass


def redact_sensitive_values(value: Any, key: str | None = None) -> Any:
    """Persist incident evidence safely without retaining common credential fields."""
    if key and SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(item_key): redact_sensitive_values(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [redact_sensitive_values(item) for item in value]
    return value


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class WorkOrderService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def ingest_event(
        self, event: RootCauseEventCreate, *, queue_name: str = "context"
    ) -> tuple[RootCauseEvent, WorkOrder, bool]:
        payload = redact_sensitive_values(event.model_dump(mode="json"))
        initial_target = (
            WorkOrderStatus.WAITING_MANUAL
            if event.automation_mode is AutomationMode.MANUAL_ONLY
            else WorkOrderStatus.QUEUED
        )

        try:
            async with self.session.begin():
                existing = await self.session.scalar(
                    select(RootCauseEvent)
                    .options(selectinload(RootCauseEvent.work_order))
                    .where(
                        RootCauseEvent.source == event.source,
                        RootCauseEvent.external_event_id == event.external_event_id,
                    )
                )
                if existing is not None:
                    return existing, existing.work_order, True

                from app.work_orders.interaction import resolve_mode
                mode, mode_source = await resolve_mode(self.session, event)
                initial_target = WorkOrderStatus.WAITING_MANUAL if mode is AutomationMode.MANUAL_ONLY else WorkOrderStatus.QUEUED
                payload["automation_mode"] = mode.value
                work_order = WorkOrder(
                    control_mode="manual" if mode is AutomationMode.MANUAL_ONLY else "automatic",
                    mode_source=mode_source,
                    status=WorkOrderStatus.RECEIVED,
                    automation_mode=mode,
                    queue_name=queue_name,
                    next_run_at=await self._database_now() if initial_target is WorkOrderStatus.QUEUED else None,
                )
                self.session.add(work_order)
                await self.session.flush()
                append_audit_event(
                    self.session,
                    work_order_id=work_order.id,
                    event_type=AuditEventType.WORK_ORDER_CREATED,
                    actor_type="system",
                    to_status=WorkOrderStatus.RECEIVED,
                )

                root_cause_event = RootCauseEvent(
                    work_order_id=work_order.id,
                    source=event.source,
                    external_event_id=event.external_event_id,
                    schema_version=event.schema_version,
                    correlation_key=event.correlation_key,
                    payload=payload,
                    payload_hash=canonical_payload_hash(payload),
                )
                self.session.add(root_cause_event)
                append_audit_event(
                    self.session,
                    work_order_id=work_order.id,
                    event_type=AuditEventType.ROOT_CAUSE_EVENT_RECEIVED,
                    actor_type="ingress",
                    details={"source": event.source, "external_event_id": event.external_event_id},
                )
                self._transition_in_transaction(
                    work_order,
                    initial_target,
                    event_type=AuditEventType.STATUS_CHANGED,
                    actor_type="system",
                )
                await self.session.flush()
            return root_cause_event, work_order, False
        except IntegrityError:
            # A competing request may have inserted the unique event after the initial lookup.
            async with self.session.begin():
                existing = await self.session.scalar(
                    select(RootCauseEvent)
                    .options(selectinload(RootCauseEvent.work_order))
                    .where(
                        RootCauseEvent.source == event.source,
                        RootCauseEvent.external_event_id == event.external_event_id,
                    )
                )
            if existing is None:
                raise
            return existing, existing.work_order, True

    async def get_work_order(self, work_order_id: UUID) -> WorkOrder:
        if self.session.in_transaction():
            return await self._load_work_order(work_order_id)
        async with self.session.begin():
            return await self._load_work_order(work_order_id)

    async def _load_work_order(self, work_order_id: UUID) -> WorkOrder:
        statement: Select[tuple[WorkOrder]] = (
            select(WorkOrder)
            .options(
                selectinload(WorkOrder.root_cause_events),
                selectinload(WorkOrder.audit_events),
                selectinload(WorkOrder.fault_contexts),
                selectinload(WorkOrder.analysis_requests),
                selectinload(WorkOrder.command_plans),
            )
            .where(WorkOrder.id == work_order_id, order_scope_condition())
        )
        work_order = await self.session.scalar(statement)
        if work_order is None:
            raise WorkOrderNotFoundError(str(work_order_id))
        return work_order

    async def list_work_orders(self, limit: int = 50) -> list[WorkOrder]:
        statement = (
            select(WorkOrder)
            .where(order_scope_condition())
            .order_by(WorkOrder.created_at.desc(), WorkOrder.id.desc())
            .limit(limit)
        )
        if self.session.in_transaction():
            return list((await self.session.scalars(statement)).all())
        async with self.session.begin():
            return list((await self.session.scalars(statement)).all())

    async def search_work_orders(
        self, *, page: int, page_size: int, status: WorkOrderStatus | None = None, source: str | None = None
    ) -> tuple[list[WorkOrder], int]:
        filters = [order_scope_condition()]
        if status is not None:
            filters.append(WorkOrder.status == status)
        if source:
            filters.append(WorkOrder.root_cause_events.any(RootCauseEvent.source == source.strip().lower()))
        # A single statement supplies the count and page from the same database snapshot,
        # including the total when the requested page is empty.
        page_ids = (
            select(WorkOrder.id, WorkOrder.created_at)
            .where(*filters)
            .order_by(WorkOrder.created_at.desc(), WorkOrder.id.desc())
            .offset((page - 1) * page_size).limit(page_size).subquery()
        )
        count = select(func.count(WorkOrder.id).label("total")).where(*filters).subquery()
        statement = (
            select(WorkOrder, count.c.total).select_from(count)
            .outerjoin(page_ids, true()).outerjoin(WorkOrder, WorkOrder.id == page_ids.c.id)
            .options(selectinload(WorkOrder.root_cause_events))
            .order_by(page_ids.c.created_at.desc(), page_ids.c.id.desc())
        )
        async with self.session.begin():
            rows = (await self.session.execute(statement)).all()
        return [row[0] for row in rows if row[0] is not None], rows[0][1]

    async def trigger_manual(self, work_order_id: UUID, actor_id: str | None, reason: str | None = None) -> WorkOrder:
        return await self._change_state(
            work_order_id,
            WorkOrderStatus.QUEUED,
            event_type=AuditEventType.MANUAL_TRIGGERED,
            actor_type="human",
            actor_id=actor_id,
            reason=reason,
            update_next_run=True,
            allowed_sources={WorkOrderStatus.WAITING_MANUAL},
        )

    async def retry(self, work_order_id: UUID, actor_id: str | None, reason: str | None = None) -> WorkOrder:
        return await self._change_state(
            work_order_id,
            WorkOrderStatus.QUEUED,
            event_type=AuditEventType.RETRY_REQUESTED,
            actor_type="human",
            actor_id=actor_id,
            reason=reason,
            update_next_run=True,
            increment_attempt=True,
            allowed_sources={WorkOrderStatus.FAILED, WorkOrderStatus.ESCALATED},
        )

    async def cancel(self, work_order_id: UUID, actor_id: str | None, reason: str | None = None) -> WorkOrder:
        async with self.session.begin():
            work_order = await self._get_work_order_for_update(work_order_id)
            target = (
                WorkOrderStatus.CANCEL_REQUESTED
                if work_order.status in {WorkOrderStatus.EXECUTING, WorkOrderStatus.VERIFYING}
                else WorkOrderStatus.CANCELED
            )
            try:
                self._transition_in_transaction(
                    work_order,
                    target,
                    event_type=AuditEventType.CANCELLATION_REQUESTED,
                    actor_type="human",
                    actor_id=actor_id,
                    details={"reason": reason} if reason else None,
                )
            except InvalidStateTransition as error:
                raise WorkOrderStateError(str(error)) from error
            if target is WorkOrderStatus.CANCELED:
                from app.validation.service import invalidate
                await invalidate(self.session, work_order.id, code="work_order_canceled")
                self.clear_context_lease(work_order)
                work_order.next_run_at = None
                # A handover intent that was never dispatched must not reach the Agent service,
                # and an accepted run must be canceled best-effort by the dispatcher.
                await self._invalidate_pending_requests(
                    work_order.id,
                    code="work_order_canceled",
                    statuses=(AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED),
                )
            await self.session.flush()
        return work_order

    async def _change_state(
        self,
        work_order_id: UUID,
        target: WorkOrderStatus,
        *,
        event_type: AuditEventType,
        actor_type: str,
        actor_id: str | None,
        reason: str | None = None,
        update_next_run: bool = False,
        increment_attempt: bool = False,
        allowed_sources: set[WorkOrderStatus] | None = None,
    ) -> WorkOrder:
        async with self.session.begin():
            work_order = await self._get_work_order_for_update(work_order_id)
            if allowed_sources is not None and work_order.status not in allowed_sources:
                raise WorkOrderStateError(f"Operation is not allowed in status {work_order.status}.")
            try:
                self._transition_in_transaction(
                    work_order,
                    target,
                    event_type=event_type,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    details={"reason": reason} if reason else None,
                )
            except InvalidStateTransition as error:
                raise WorkOrderStateError(str(error)) from error
            if update_next_run:
                work_order.next_run_at = await self._database_now()
                self.clear_context_lease(work_order)
            if increment_attempt:
                from app.validation.service import invalidate
                await invalidate(self.session, work_order.id, code="superseded_by_retry")
                work_order.attempt_count += 1
                work_order.auto_retry_count = 0
                work_order.analysis_generation += 1
                work_order.last_error_code = None
                # Old handover bindings belong to the previous round and must not be dispatched.
                await self._invalidate_pending_requests(
                    work_order.id,
                    code="superseded_by_retry",
                    superseded=True,
                    statuses=(AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED),
                )
            await self.session.flush()
        return work_order

    async def _invalidate_pending_requests(
        self,
        work_order_id: UUID,
        *,
        code: str,
        superseded: bool = False,
        statuses: tuple[AnalysisRequestStatus, ...] = (AnalysisRequestStatus.PENDING,),
    ) -> None:
        await self.session.execute(
            update(AgentAnalysisRequest)
            .where(
                AgentAnalysisRequest.work_order_id == work_order_id,
                AgentAnalysisRequest.status.in_(statuses),
            )
            .values(
                status=(
                    AnalysisRequestStatus.FAILED if superseded else AnalysisRequestStatus.CANCELED
                ),
                last_error_code=code,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
            )
        )

    async def _get_work_order_for_update(self, work_order_id: UUID) -> WorkOrder:
        work_order = await self.session.scalar(
            select(WorkOrder).where(WorkOrder.id == work_order_id, order_scope_condition()).with_for_update()
        )
        if work_order is None:
            raise WorkOrderNotFoundError(str(work_order_id))
        return work_order

    def _transition_in_transaction(
        self,
        work_order: WorkOrder,
        target: WorkOrderStatus,
        *,
        event_type: AuditEventType,
        actor_type: str,
        actor_id: str | None = None,
        details: dict[str, Any] | None = None,
        context_recovery: bool = False,
    ) -> None:
        source = work_order.status
        ensure_transition(source, target, context_recovery=context_recovery)
        work_order.status = target
        work_order.row_version += 1
        append_audit_event(
            self.session,
            work_order_id=work_order.id,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            from_status=source,
            to_status=target,
            details=details,
        )

    async def _database_now(self) -> datetime:
        if self.session.get_bind().dialect.name == "postgresql":
            return await self.session.scalar(select(func.clock_timestamp()))
        # SQLite is retained only for PR1 service tests, never for Worker leases.
        return datetime.now(UTC)

    @staticmethod
    def clear_context_lease(work_order: WorkOrder) -> None:
        work_order.lease_owner = None
        work_order.lease_expires_at = None
        work_order.lease_handler = None
        work_order.lease_started_at = None
        work_order.processing_deadline_at = None
