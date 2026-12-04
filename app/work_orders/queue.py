from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit.service import append_audit_event
from app.db.models import RootCauseEvent, WorkOrder
from app.models.enums import AuditEventType, WorkOrderStatus
from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import ContextClaim, ContextTaskError, PreparedContext
from app.work_orders.service import WorkOrderService


class LeaseLostError(RuntimeError):
    pass


class ContextQueue:
    """PostgreSQL-only short transactions. No remote work belongs in this class."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, owner: str, handler_key: str,
        queue_name: str = "context", settings: WorkerSettings | None = None,
    ):
        if not owner or len(owner) > 128 or not handler_key or len(handler_key) > 128:
            raise ValueError("owner and handler_key must contain 1–128 characters")
        if not queue_name or len(queue_name) > 64:
            raise ValueError("queue_name must contain 1–64 characters")
        if sessions.kw["bind"].dialect.name != "postgresql":
            raise ValueError("Context Worker leases require PostgreSQL")
        self.sessions = sessions
        self.owner = owner
        self.handler_key = handler_key
        self.queue_name = queue_name
        self.settings = settings or WorkerSettings()

    @staticmethod
    async def _now(session: AsyncSession) -> datetime:
        # clock_timestamp(), unlike now(), advances even after waiting for a row lock.
        return await session.scalar(select(func.clock_timestamp()))

    async def claim(self) -> ContextClaim | None:
        async with self.sessions.begin() as session:
            order = await session.scalar(
                select(WorkOrder).where(
                    WorkOrder.queue_name == self.queue_name,
                    WorkOrder.status == WorkOrderStatus.QUEUED,
                    WorkOrder.next_run_at <= func.clock_timestamp(),
                    WorkOrder.lease_owner.is_(None),
                ).order_by(
                    WorkOrder.priority, WorkOrder.next_run_at, WorkOrder.created_at, WorkOrder.id,
                ).with_for_update(skip_locked=True).limit(1)
            )
            if order is None:
                return None
            now = await self._now(session)
            order.lease_generation += 1
            order.lease_owner = self.owner
            order.lease_handler = self.handler_key
            order.lease_started_at = now
            order.processing_deadline_at = now + timedelta(seconds=self.settings.max_processing_seconds)
            order.lease_expires_at = min(
                now + timedelta(seconds=self.settings.lease_seconds), order.processing_deadline_at,
            )
            order.next_run_at = None
            WorkOrderService(session)._transition_in_transaction(
                order, WorkOrderStatus.PROCESSING, event_type=AuditEventType.WORKER_CLAIMED,
                actor_type="worker", actor_id=self.owner,
                details={"lease_generation": order.lease_generation, "handler": self.handler_key},
            )
            payloads = tuple((await session.scalars(
                select(RootCauseEvent.payload).where(RootCauseEvent.work_order_id == order.id)
                .order_by(RootCauseEvent.received_at, RootCauseEvent.id)
            )).all())
            return ContextClaim(
                order.id, self.owner, order.lease_generation, self.handler_key, self.queue_name,
                order.attempt_count, order.auto_retry_count, now, order.processing_deadline_at, payloads,
                order.analysis_generation,
            )

    def _fence(self, claim: ContextClaim) -> tuple[Any, ...]:
        return (
            WorkOrder.id == claim.work_order_id,
            WorkOrder.status == WorkOrderStatus.PROCESSING,
            WorkOrder.queue_name == self.queue_name,
            WorkOrder.lease_owner == claim.owner,
            WorkOrder.lease_handler == claim.handler_key,
            WorkOrder.lease_generation == claim.generation,
            WorkOrder.lease_expires_at > func.clock_timestamp(),
            WorkOrder.processing_deadline_at > func.clock_timestamp(),
        )

    async def renew(self, claim: ContextClaim) -> datetime:
        async with self.sessions.begin() as session:
            # The condition is re-evaluated after any competing row update/lock wait.
            expires = await session.scalar(
                update(WorkOrder).where(*self._fence(claim)).values(
                    lease_expires_at=func.least(
                        func.clock_timestamp() + timedelta(seconds=self.settings.lease_seconds),
                        WorkOrder.processing_deadline_at,
                    ),
                    row_version=WorkOrder.row_version + 1,
                ).returning(WorkOrder.lease_expires_at)
            )
            if expires is None:
                raise LeaseLostError("Lease is no longer current")
            append_audit_event(
                session, work_order_id=claim.work_order_id, event_type=AuditEventType.LEASE_RENEWED,
                actor_type="worker", actor_id=claim.owner, details={"lease_generation": claim.generation},
            )
            return expires

    async def _lock_active(self, session: AsyncSession, claim: ContextClaim) -> WorkOrder:
        order = await session.scalar(select(WorkOrder).where(*self._fence(claim)).with_for_update())
        # Recheck database time *after* acquiring the lock, even for a waiting SELECT.
        now = await self._now(session)
        if order is None or order.lease_expires_at <= now or order.processing_deadline_at <= now:
            raise LeaseLostError("Lease is expired, canceled or superseded")
        return order

    async def complete(self, claim: ContextClaim, result: PreparedContext) -> None:
        if result.target_status not in {WorkOrderStatus.CONTEXT_READY, WorkOrderStatus.ESCALATED}:
            raise ValueError("Context preparation cannot resolve a fault or advance execution")
        async with self.sessions.begin() as session:
            order = await self._lock_active(session, claim)
            # PR4 supplies a DB-only hook to write the real context + Outbox atomically.
            await result.persist(session, order)
            await session.flush()
            # Roll back even the hook's writes if it used up the remaining lease.
            guarded = await session.scalar(
                update(WorkOrder).where(*self._fence(claim)).values(
                    row_version=WorkOrder.row_version,
                ).returning(WorkOrder.id).execution_options(synchronize_session=False)
            )
            if guarded is None:
                raise LeaseLostError("Lease expired during result persistence")
            WorkOrderService(session)._transition_in_transaction(
                order, result.target_status,
                event_type=(AuditEventType.DEMO_COMPLETED if order.queue_name.startswith("demo:")
                            else AuditEventType.STATUS_CHANGED),
                actor_type="worker", actor_id=claim.owner,
                details={**result.audit_details, "lease_generation": claim.generation},
            )
            WorkOrderService.clear_context_lease(order)
            order.last_error_code = None

    def _fail_or_retry(
        self, session: AsyncSession, order: WorkOrder, *, code: str, retryable: bool,
        now: datetime, recovered: bool = False,
    ) -> None:
        retry = retryable and order.auto_retry_count < self.settings.max_auto_retries
        details = {
            "error_code": code, "lease_generation": order.lease_generation,
            "auto_retry_count": order.auto_retry_count,
            "retry_exhausted": retryable and not retry,
        }
        if retry:
            delay = self.settings.retry_delay(order.auto_retry_count)
            order.auto_retry_count += 1
            order.next_run_at = now + timedelta(seconds=delay)
            details.update(auto_retry_count=order.auto_retry_count, retry_delay_seconds=delay)
        else:
            order.next_run_at = None
        WorkOrderService(session)._transition_in_transaction(
            order, WorkOrderStatus.QUEUED if retry else WorkOrderStatus.FAILED,
            event_type=(AuditEventType.LEASE_RECOVERED if recovered else
                        AuditEventType.AUTO_RETRY_SCHEDULED if retry else AuditEventType.WORKER_FAILED),
            actor_type="worker", actor_id=self.owner, details=details, context_recovery=retry,
        )
        order.last_error_code = code
        WorkOrderService.clear_context_lease(order)

    async def fail(self, claim: ContextClaim, *, code: str, retryable: bool) -> None:
        ContextTaskError(code, retryable=retryable)  # Reject unsafe/unbounded error messages.
        async with self.sessions.begin() as session:
            order = await self._lock_active(session, claim)
            now = await self._now(session)
            guarded = await session.scalar(update(WorkOrder).where(*self._fence(claim)).values(
                row_version=WorkOrder.row_version,
            ).returning(WorkOrder.id).execution_options(synchronize_session=False))
            if guarded is None:
                raise LeaseLostError("Lease expired before failure submission")
            self._fail_or_retry(session, order, code=code, retryable=retryable, now=now)

    async def recover_expired(self, limit: int = 100) -> int:
        async with self.sessions.begin() as session:
            orders = (await session.scalars(
                select(WorkOrder).where(
                    WorkOrder.queue_name == self.queue_name,
                    WorkOrder.status == WorkOrderStatus.PROCESSING,
                    WorkOrder.lease_handler == self.handler_key,
                    or_(WorkOrder.lease_expires_at <= func.clock_timestamp(),
                        WorkOrder.processing_deadline_at <= func.clock_timestamp()),
                ).order_by(WorkOrder.lease_expires_at, WorkOrder.id)
                .with_for_update(skip_locked=True).limit(limit)
            )).all()
            now = await self._now(session)
            for order in orders:
                code = ("processing_timeout" if order.processing_deadline_at <= now else "lease_expired")
                self._fail_or_retry(session, order, code=code, retryable=True, now=now, recovered=True)
            return len(orders)
