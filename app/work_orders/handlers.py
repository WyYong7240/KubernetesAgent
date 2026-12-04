from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WorkOrder
from app.models.enums import WorkOrderStatus


@dataclass(frozen=True, slots=True)
class ContextClaim:
    work_order_id: UUID
    owner: str
    generation: int
    handler_key: str
    queue_name: str
    attempt_count: int
    auto_retry_count: int
    database_time: datetime
    deadline: datetime
    event_payloads: tuple[dict[str, Any], ...]
    analysis_generation: int = 0


class PreparedContext(Protocol):
    """PR4 implements short DB-only context + Outbox persistence in this hook."""

    target_status: WorkOrderStatus
    audit_details: dict[str, Any]

    async def persist(self, session: AsyncSession, order: WorkOrder) -> None: ...


class ContextHandler(Protocol):
    key: str
    readonly: bool
    reentrant: bool

    async def prepare(self, claim: ContextClaim) -> PreparedContext: ...


class ContextTaskError(Exception):
    """Errors expose a bounded code, never arbitrary external exception messages."""

    def __init__(self, code: str, *, retryable: bool):
        if not code or len(code) > 128 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_." for c in code):
            raise ValueError("Task error codes must use lowercase letters, digits, dots or underscores")
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class DemoResult:
    target_status: WorkOrderStatus = WorkOrderStatus.ESCALATED

    @property
    def audit_details(self) -> dict[str, Any]:
        return {"demo_only": True, "framework_result": "completed", "business_analysis_performed": False}

    async def persist(self, session: AsyncSession, order: WorkOrder) -> None:
        if not order.queue_name.startswith("demo:"):
            raise ValueError("Demo results may only be committed to an isolated demo queue")
        # No FaultContext/Outbox is fabricated. ESCALATED explicitly requires human handling.


class DemoHandler:
    key = "demo-v1"
    readonly = True
    reentrant = True

    def __init__(self, scenario: str = "success", delay_seconds: float = 0):
        if scenario not in {"success", "transient", "permanent", "timeout"}:
            raise ValueError("Unknown demo scenario")
        self.scenario = scenario
        self.delay_seconds = delay_seconds

    async def prepare(self, claim: ContextClaim) -> DemoResult:
        if not claim.queue_name.startswith("demo:"):
            raise ContextTaskError("demo_queue_required", retryable=False)
        if self.scenario == "timeout":
            await asyncio.Event().wait()
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.scenario == "transient" and claim.auto_retry_count == 0:
            raise ContextTaskError("demo_transient", retryable=True)
        if self.scenario == "permanent":
            raise ContextTaskError("demo_permanent", retryable=False)
        return DemoResult()
