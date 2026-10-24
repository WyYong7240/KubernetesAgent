from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
import os
from pathlib import Path
from typing import Any
from uuid import UUID

from dotenv import dotenv_values
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_gateway.client import GatewayRejected, GatewayUnavailable, HttpAgentGateway
from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisRequest,
    AnalysisResult,
    AnalysisSnapshot,
    AnalysisState,
    AnalysisRunNotFoundError,
    RunBinding,
)
from app.core.config import PROJECT_ROOT
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.service import WorkOrderService


@dataclass(frozen=True, slots=True)
class DispatchSettings:
    agent_service_url: str = "http://127.0.0.1:38900"
    internal_token: str | None = None
    request_timeout_seconds: float = 10
    lease_seconds: float = 15
    poll_seconds: float = 1
    reconcile_interval_seconds: float = 2
    max_dispatch_attempts: int = 5
    retry_base_seconds: float = 1
    retry_max_seconds: float = 60
    analysis_deadline_seconds: float = 600

    def __post_init__(self) -> None:
        for name in (
            "request_timeout_seconds", "lease_seconds", "poll_seconds",
            "reconcile_interval_seconds", "retry_base_seconds", "retry_max_seconds",
            "analysis_deadline_seconds",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not self.agent_service_url.startswith(("http://", "https://")):
            raise ValueError("AGENT_SERVICE_URL must be an http(s) URL")
        if not 1 <= self.max_dispatch_attempts <= 20:
            raise ValueError("max_dispatch_attempts must be between 1 and 20")

    @classmethod
    def from_environment(cls, env_file: Path | None = None) -> "DispatchSettings":
        values = {**dotenv_values(env_file or PROJECT_ROOT / ".env"), **os.environ}
        defaults = cls()

        def number(name: str, default: float, *, integer: bool = False) -> float | int:
            raw = values.get("DISPATCH_" + name.upper())
            if raw is None or raw.strip() == "":
                return default
            try:
                return int(raw) if integer else float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"Invalid DISPATCH_{name.upper()}") from None

        return cls(
            agent_service_url=(values.get("AGENT_SERVICE_URL") or defaults.agent_service_url).strip().rstrip("/"),
            internal_token=(values.get("AGENT_SERVICE_INTERNAL_TOKEN") or "").strip() or None,
            request_timeout_seconds=number("request_timeout_seconds", defaults.request_timeout_seconds),
            lease_seconds=number("lease_seconds", defaults.lease_seconds),
            poll_seconds=number("poll_seconds", defaults.poll_seconds),
            reconcile_interval_seconds=number("reconcile_interval_seconds", defaults.reconcile_interval_seconds),
            max_dispatch_attempts=number("max_dispatch_attempts", defaults.max_dispatch_attempts, integer=True),
            retry_base_seconds=number("retry_base_seconds", defaults.retry_base_seconds),
            retry_max_seconds=number("retry_max_seconds", defaults.retry_max_seconds),
            analysis_deadline_seconds=number("analysis_deadline_seconds", defaults.analysis_deadline_seconds),
        )

    def retry_delay(self, attempts: int) -> float:
        return min(self.retry_max_seconds, self.retry_base_seconds * (2 ** min(attempts, 10)))


@dataclass(frozen=True, slots=True)
class OutboxClaim:
    id: UUID
    run_id: UUID
    work_order_id: UUID
    analysis_generation: int
    context_version: int
    context_hash: str
    input_hash: str
    input_payload: dict[str, Any]
    attempt_count: int
    created_at: datetime
    dispatch_attempts: int


class AnalysisDispatcher:
    """Short-lease Outbox dispatcher plus result reconciler for one control plane process."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        owner: str,
        settings: DispatchSettings,
        gateway: HttpAgentGateway | None = None,
    ):
        if not owner or len(owner) > 128:
            raise ValueError("owner must contain 1-128 characters")
        self.sessions = sessions
        self.owner = owner
        self.settings = settings
        self.gateway = gateway or HttpAgentGateway(
            settings.agent_service_url,
            token=settings.internal_token,
            timeout=settings.request_timeout_seconds,
        )

    async def close(self) -> None:
        await self.gateway.close()

    @staticmethod
    async def _now(session: AsyncSession) -> datetime:
        if session.get_bind().dialect.name == "postgresql":
            return await session.scalar(select(func.clock_timestamp()))
        return datetime.now(UTC)

    def _lease_until(self, now: datetime) -> datetime:
        return now + timedelta(seconds=self.settings.lease_seconds)

    async def _claim(self, status: AnalysisRequestStatus) -> OutboxClaim | None:
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest).join(WorkOrder, WorkOrder.id == AgentAnalysisRequest.work_order_id)
                .where(
                    (True if status is not AnalysisRequestStatus.PENDING else or_(
                        AgentAnalysisRequest.human_requested.is_(True),
                        WorkOrder.control_mode == "automatic")),
                    AgentAnalysisRequest.status == status,
                    or_(
                        AgentAnalysisRequest.next_attempt_at.is_(None),
                        AgentAnalysisRequest.next_attempt_at <= now,
                    ),
                    or_(
                        AgentAnalysisRequest.lease_expires_at.is_(None),
                        AgentAnalysisRequest.lease_expires_at <= now,
                    ),
                )
                .order_by(AgentAnalysisRequest.created_at, AgentAnalysisRequest.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if row is None:
                return None
            row.lease_owner = self.owner
            row.lease_expires_at = self._lease_until(now)
            row.last_attempt_at = now
            if status is AnalysisRequestStatus.PENDING:
                row.dispatch_attempts += 1
            return OutboxClaim(
                id=row.id,
                run_id=row.run_id,
                work_order_id=row.work_order_id,
                analysis_generation=row.analysis_generation,
                context_version=row.context_version,
                context_hash=row.context_hash,
                input_hash=row.input_hash,
                input_payload=dict(row.input_payload),
                attempt_count=row.attempt_count,
                created_at=row.created_at,
                dispatch_attempts=row.dispatch_attempts,
            )

    @staticmethod
    def _fence(claim: OutboxClaim, status: AnalysisRequestStatus, owner: str) -> tuple[Any, ...]:
        return (
            AgentAnalysisRequest.id == claim.id,
            AgentAnalysisRequest.status == status,
            AgentAnalysisRequest.lease_owner == owner,
            AgentAnalysisRequest.lease_expires_at > func.clock_timestamp(),
        )

    async def _current_binding(
        self, session: AsyncSession, claim: OutboxClaim, order: WorkOrder
    ) -> bool:
        latest_version = await session.scalar(
            select(func.coalesce(func.max(FaultContext.version), 0)).where(
                FaultContext.work_order_id == order.id
            )
        )
        return (
            order.analysis_generation == claim.analysis_generation
            and latest_version == claim.context_version
            and (order.status in {WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY} if claim.input_payload.get("task_type") == "discussion" else order.status is WorkOrderStatus.CONTEXT_READY)
        )

    async def _finalize_submitted(self, claim: OutboxClaim, session_id: str) -> bool:
        service = WorkOrderService
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest).where(*self._fence(claim, AnalysisRequestStatus.PENDING, self.owner)).with_for_update()
            )
            if row is None:
                return False
            order = await session.scalar(select(WorkOrder).where(WorkOrder.id == claim.work_order_id).with_for_update())
            if order is None:
                row.status = AnalysisRequestStatus.FAILED
                row.last_error_code = "work_order_missing"
                row.lease_owner = None
                row.lease_expires_at = None
                return True
            if order.status is WorkOrderStatus.CANCELED:
                # Keep the accepted run id so the cancel pass can ask the service to stop it.
                row.agent_session_id = session_id
                row.status = AnalysisRequestStatus.CANCELED
                row.last_error_code = "work_order_canceled"
                row.next_attempt_at = None
                row.lease_owner = None
                row.lease_expires_at = None
                return True
            if not await self._current_binding(session, claim, order):
                row.status = AnalysisRequestStatus.FAILED
                row.last_error_code = "stale_binding"
                row.lease_owner = None
                row.lease_expires_at = None
                return True
            row.status = AnalysisRequestStatus.SUBMITTED
            row.agent_session_id = session_id
            row.last_error_code = None
            row.next_attempt_at = now + timedelta(seconds=self.settings.reconcile_interval_seconds)
            row.lease_owner = None
            row.lease_expires_at = None
            order.agent_session_id = session_id
            if claim.input_payload.get("task_type") == "discussion":
                return True
            service(session)._transition_in_transaction(
                order,
                WorkOrderStatus.DIAGNOSING,
                event_type=AuditEventType.ANALYSIS_SUBMITTED,
                actor_type="dispatcher",
                actor_id=self.owner,
                details={
                    "run_id": str(claim.run_id),
                    "agent_session_id": session_id,
                    "analysis_generation": claim.analysis_generation,
                    "context_version": claim.context_version,
                    "dispatch_attempts": claim.dispatch_attempts,
                },
            )
            return True

    async def _fail_submission(self, claim: OutboxClaim, code: str, *, retryable: bool) -> None:
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest).where(*self._fence(claim, AnalysisRequestStatus.PENDING, self.owner)).with_for_update()
            )
            if row is None:
                return
            row.last_error_code = code
            order = await session.scalar(select(WorkOrder).where(WorkOrder.id == claim.work_order_id).with_for_update())
            expired = now > claim.created_at + timedelta(seconds=self.settings.analysis_deadline_seconds)
            exhausted = claim.dispatch_attempts >= self.settings.max_dispatch_attempts
            if retryable and not expired and not exhausted:
                row.next_attempt_at = now + timedelta(seconds=self.settings.retry_delay(claim.dispatch_attempts))
                row.lease_owner = None
                row.lease_expires_at = None
                return
            row.status = AnalysisRequestStatus.FAILED
            row.lease_owner = None
            row.lease_expires_at = None
            if order is not None and order.status is WorkOrderStatus.CONTEXT_READY:
                WorkOrderService(session)._transition_in_transaction(
                    order,
                    WorkOrderStatus.FAILED,
                    event_type=AuditEventType.ANALYSIS_FAILED,
                    actor_type="dispatcher",
                    actor_id=self.owner,
                    details={"run_id": str(claim.run_id), "error_code": code},
                )
                order.last_error_code = code

    async def dispatch_once(self) -> bool:
        claim = await self._claim(AnalysisRequestStatus.PENDING)
        if claim is None:
            return False
        try:
            request = AnalysisRequest.model_validate(claim.input_payload)
            receipt = await self.gateway.submit(request)
            if receipt.binding != RunBinding.from_request(request):
                raise GatewayRejected("binding_mismatch")
        except AnalysisConflictError:
            await self._fail_submission(claim, "run_input_conflict", retryable=False)
            return True
        except AnalysisRunNotFoundError:
            await self._fail_submission(claim, "agent_rejected", retryable=False)
            return True
        except GatewayRejected as error:
            await self._fail_submission(claim, str(error)[:128], retryable=False)
            return True
        except GatewayUnavailable as error:
            await self._fail_submission(claim, str(error)[:128], retryable=True)
            return True
        except Exception as error:  # noqa: BLE001 - never persist driver text
            await self._fail_submission(claim, f"dispatcher_{type(error).__name__.lower()}"[:128], retryable=True)
            return True
        return await self._finalize_submitted(claim, str(receipt.session_id))

    async def _reschedule(self, claim: OutboxClaim, code: str | None = None) -> bool:
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest).where(
                    *self._fence(claim, AnalysisRequestStatus.SUBMITTED, self.owner)
                ).with_for_update()
            )
            if row is None:
                return False
            row.lease_owner = None
            row.lease_expires_at = None
            if code:
                row.last_error_code = code
            expired = now > claim.created_at + timedelta(seconds=self.settings.analysis_deadline_seconds)
            row.next_attempt_at = now + timedelta(seconds=self.settings.reconcile_interval_seconds)
            if expired:
                await self._timeout_row(session, row, claim, now)
            return True

    async def _timeout_row(
        self, session: AsyncSession, row: AgentAnalysisRequest, claim: OutboxClaim, now: datetime
    ) -> None:
        row.status = AnalysisRequestStatus.FAILED
        row.last_error_code = "analysis_timeout"
        row.lease_owner = None
        row.lease_expires_at = None
        order = await session.scalar(select(WorkOrder).where(WorkOrder.id == claim.work_order_id).with_for_update())
        if order is not None and order.status is WorkOrderStatus.DIAGNOSING:
            WorkOrderService(session)._transition_in_transaction(
                order,
                WorkOrderStatus.FAILED,
                event_type=AuditEventType.ANALYSIS_FAILED,
                actor_type="dispatcher",
                actor_id=self.owner,
                details={"run_id": str(claim.run_id), "error_code": "analysis_timeout"},
            )
            order.last_error_code = "analysis_timeout"

    async def reconcile_once(self) -> bool:
        claim = await self._claim(AnalysisRequestStatus.SUBMITTED)
        if claim is None:
            return False
        try:
            snapshot = await self.gateway.get(claim.run_id)
        except AnalysisRunNotFoundError:
            await self._reschedule(claim, "run_missing")
            return True
        except (GatewayUnavailable, GatewayRejected):
            await self._reschedule(claim, "reconcile_failed")
            return True
        except Exception:  # noqa: BLE001
            await self._reschedule(claim, "reconcile_failed")
            return True
        if snapshot.state not in {AnalysisState.SUCCEEDED, AnalysisState.FAILED, AnalysisState.CANCELED}:
            await self._reschedule(claim)
            return True
        return await self._import_result(claim, snapshot)

    async def _import_result(self, claim: OutboxClaim, snapshot: AnalysisSnapshot) -> bool:
        binding = snapshot.binding
        binding_ok = (
            binding.run_id == claim.run_id
            and binding.work_order_id == claim.work_order_id
            and binding.attempt_count == claim.attempt_count
            and binding.input_hash == claim.input_hash
            and binding.context_hash == claim.context_hash
            and binding.analysis_generation == claim.analysis_generation
            and binding.context_version == claim.context_version
        )
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest).where(
                    *self._fence(claim, AnalysisRequestStatus.SUBMITTED, self.owner)
                ).with_for_update()
            )
            if row is None:
                return False
            order = await session.scalar(select(WorkOrder).where(WorkOrder.id == claim.work_order_id).with_for_update())
            if order is None:
                row.status = AnalysisRequestStatus.FAILED
                row.last_error_code = "work_order_missing"
                row.lease_owner = None
                row.lease_expires_at = None
                return True
            row.lease_owner = None
            row.lease_expires_at = None
            binding_ok = binding_ok and str(snapshot.session_id) == row.agent_session_id
            stale = (
                order.analysis_generation != claim.analysis_generation
                or (order.status not in {WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY} if claim.input_payload.get("task_type") == "discussion" else order.status is not WorkOrderStatus.DIAGNOSING)
            )
            if stale or not binding_ok:
                row.status = AnalysisRequestStatus.FAILED
                row.last_error_code = "stale_result" if stale else "binding_mismatch"
                if (
                    order.status is WorkOrderStatus.DIAGNOSING
                    and order.analysis_generation == claim.analysis_generation
                    and not binding_ok
                ):
                    WorkOrderService(session)._transition_in_transaction(
                        order,
                        WorkOrderStatus.FAILED,
                        event_type=AuditEventType.ANALYSIS_FAILED,
                        actor_type="dispatcher",
                        actor_id=self.owner,
                        details={"run_id": str(claim.run_id), "error_code": "binding_mismatch"},
                    )
                    order.last_error_code = "binding_mismatch"
                return True
            if claim.input_payload.get("task_type") == "discussion":
                # A discussion turn never invalidates the current candidate generation
                # or changes the work order's business status.
                row.status = (AnalysisRequestStatus.CONFIRMED if snapshot.state is AnalysisState.SUCCEEDED else AnalysisRequestStatus.FAILED)
                row.result = snapshot.result.model_dump(mode="json") if snapshot.result else None
                row.result_version = snapshot.result.output_version if snapshot.result else None
                row.imported_at = now
                row.last_error_code = snapshot.error_code
                from app.audit.service import append_audit_event
                append_audit_event(session, work_order_id=order.id, event_type=AuditEventType.ANALYSIS_COMPLETED,
                                   actor_type="dispatcher", actor_id=self.owner,
                                   details={"run_id": str(claim.run_id), "task_type": "discussion", "state": snapshot.state.value})
                return True
            if snapshot.state is AnalysisState.SUCCEEDED:
                assert snapshot.result is not None
                row.status = AnalysisRequestStatus.CONFIRMED
                row.result = snapshot.result.model_dump(mode="json")
                row.result_version = snapshot.result.output_version
                row.imported_at = now
                row.last_error_code = None
                WorkOrderService(session)._transition_in_transaction(
                    order,
                    WorkOrderStatus.DIAGNOSED,
                    event_type=AuditEventType.ANALYSIS_COMPLETED,
                    actor_type="dispatcher",
                    actor_id=self.owner,
                    details={
                        "run_id": str(claim.run_id),
                        "agent_session_id": row.agent_session_id,
                        "output_version": snapshot.result.output_version,
                        "evidence_refs": len(snapshot.result.evidence_refs),
                    },
                )
                from app.policy.service import import_plans
                await import_plans(session, order, row, snapshot.result, now=now, actor_id=self.owner)
                return True
            if snapshot.state is AnalysisState.FAILED:
                code = snapshot.error_code or "analysis_failed"
                row.status = AnalysisRequestStatus.FAILED
                row.last_error_code = code
                if order.status is WorkOrderStatus.DIAGNOSING:
                    WorkOrderService(session)._transition_in_transaction(
                        order,
                        WorkOrderStatus.FAILED,
                        event_type=AuditEventType.ANALYSIS_FAILED,
                        actor_type="dispatcher",
                        actor_id=self.owner,
                        details={"run_id": str(claim.run_id), "error_code": code},
                    )
                    order.last_error_code = code
                return True
            # CANCELED
            row.status = AnalysisRequestStatus.CANCELED
            row.last_error_code = snapshot.error_code or "canceled"
            if order.status is WorkOrderStatus.DIAGNOSING:
                WorkOrderService(session)._transition_in_transaction(
                    order,
                    WorkOrderStatus.FAILED,
                    event_type=AuditEventType.ANALYSIS_CANCELED,
                    actor_type="dispatcher",
                    actor_id=self.owner,
                    details={"run_id": str(claim.run_id), "error_code": row.last_error_code},
                )
                order.last_error_code = row.last_error_code
            return True

    async def cancel_once(self) -> bool:
        """Best-effort cancel request for business-canceled runs already accepted by the service."""
        async with self.sessions.begin() as session:
            now = await self._now(session)
            row = await session.scalar(
                select(AgentAnalysisRequest)
                .where(
                    AgentAnalysisRequest.status == AnalysisRequestStatus.CANCELED,
                    AgentAnalysisRequest.cancel_sent_at.is_(None),
                    or_(
                        AgentAnalysisRequest.lease_expires_at.is_(None),
                        AgentAnalysisRequest.lease_expires_at <= now,
                    ),
                )
                .order_by(AgentAnalysisRequest.created_at, AgentAnalysisRequest.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if row is None:
                return False
            row.lease_owner = self.owner
            row.lease_expires_at = self._lease_until(now)
            run_id = row.run_id
            outbox_id = row.id
        try:
            await self.gateway.cancel(run_id)
        except (AnalysisRunNotFoundError, GatewayRejected):
            pass
        except GatewayUnavailable:
            async with self.sessions.begin() as session:
                row = await session.scalar(
                    select(AgentAnalysisRequest).where(AgentAnalysisRequest.id == outbox_id).with_for_update()
                )
                if row is not None:
                    row.lease_owner = None
                    row.lease_expires_at = None
            return True
        async with self.sessions.begin() as session:
            row = await session.scalar(
                select(AgentAnalysisRequest).where(AgentAnalysisRequest.id == outbox_id).with_for_update()
            )
            if row is not None:
                row.cancel_sent_at = await self._now(session)
                row.lease_owner = None
                row.lease_expires_at = None
        return True

    async def run(self, stop: Any) -> None:
        while not stop.is_set():
            processed = False
            try:
                processed = await self.dispatch_once()
                processed = await self.reconcile_once() or processed
                processed = await self.cancel_once() or processed
            except IntegrityError:
                processed = False
            except Exception as error:  # noqa: BLE001 - keep the loops alive
                from logging import getLogger

                getLogger(__name__).warning("Dispatcher iteration failed: type=%s", type(error).__name__)
            if not processed:
                try:
                    await run_wait(stop, self.settings.poll_seconds)
                except TimeoutError:
                    pass


async def run_wait(stop: Any, seconds: float) -> None:
    import asyncio

    await asyncio.wait_for(stop.wait(), timeout=seconds)


def main() -> None:
    import argparse
    import asyncio
    import json
    import logging
    import signal
    from uuid import uuid4

    from app.core.config import Settings
    from app.db.session import create_session_factory

    parser = argparse.ArgumentParser(description="Dispatch Outbox handovers and reconcile analysis results")
    parser.add_argument("--owner", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    async def _run() -> None:
        settings = Settings.from_environment()
        dispatch_settings = DispatchSettings.from_environment()
        if not settings.database_url:
            raise ValueError("DATABASE_URL is required for the dispatcher")
        engine, sessions = create_session_factory(settings.database_url)
        from app.security.database import validate_runtime_if_required
        await validate_runtime_if_required(engine)
        dispatcher = AnalysisDispatcher(
            sessions,
            owner=args.owner or f"dispatcher-{os.getpid()}-{uuid4().hex[:8]}",
            settings=dispatch_settings,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        previous = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
        print(
            json.dumps(
                {
                    "mode": "dispatcher",
                    "agent_service": dispatch_settings.agent_service_url,
                    "max_dispatch_attempts": dispatch_settings.max_dispatch_attempts,
                }
            ),
            flush=True,
        )
        try:
            await dispatcher.run(stop)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            await dispatcher.close()
            await engine.dispose()

    try:
        asyncio.run(_run())
    except (ValueError, RuntimeError) as error:
        parser.exit(2, f"Dispatcher configuration error: {type(error).__name__}\n")


if __name__ == "__main__":
    main()
