from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Callable
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import append_audit_event
from app.context.collector import CollectionOutcome, ContextCollectionError, ContextCollector
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.handlers import ContextClaim, ContextTaskError


AGENT_REQUEST_SCHEMA = "agent-analysis-request/1"


def canonical_hash(value: Any) -> str:
    serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ReadyContext:
    """Prepared context; only the short ``persist`` hook touches the database."""

    outcome: CollectionOutcome
    run_id: UUID
    input_payload: dict[str, Any]
    input_hash: str
    target_status: WorkOrderStatus = WorkOrderStatus.CONTEXT_READY

    @property
    def audit_details(self) -> dict[str, Any]:
        return {
            "context_hash": self.outcome.context_hash,
            "completeness": self.outcome.completeness.value,
            "evidence_count": len(self.outcome.evidence),
            "error_codes": [error["code"] for error in self.outcome.errors][:10],
            "run_id": str(self.run_id),
            "handover": "deferred_to_pr5",
        }

    async def persist(self, session: AsyncSession, order: WorkOrder) -> None:
        # Re-use a context written under the same fencing token so a duplicate
        # completion cannot create a second version or a second handover intent.
        existing = await session.scalar(
            select(FaultContext).where(
                FaultContext.work_order_id == order.id,
                FaultContext.lease_generation == order.lease_generation,
            )
        )
        if existing is not None:
            return

        next_version = (
            await session.scalar(
                select(func.coalesce(func.max(FaultContext.version), 0)).where(
                    FaultContext.work_order_id == order.id
                )
            )
        ) + 1
        context = FaultContext(
            work_order_id=order.id,
            version=next_version,
            completeness=self.outcome.completeness,
            collector_version=self.outcome.payload.get("collector_version", "pr4-1"),
            lease_generation=order.lease_generation,
            cluster=self.outcome.scope.cluster,
            namespace=self.outcome.scope.namespace,
            workload_kind=self.outcome.scope.kind,
            workload_name=self.outcome.scope.name,
            workload_uid=self.outcome.payload.get("target", {}).get("uid"),
            workload_resource_version=self.outcome.payload.get("target", {}).get("resource_version"),
            context_hash=self.outcome.context_hash,
            payload=self.outcome.payload,
            evidence=self.outcome.evidence,
            errors=self.outcome.errors,
            collected_at=self.outcome.collected_at,
        )
        session.add(context)
        await session.flush()

        pending = await session.scalar(
            select(AgentAnalysisRequest).where(
                AgentAnalysisRequest.work_order_id == order.id,
                AgentAnalysisRequest.analysis_generation == order.analysis_generation,
            )
        )
        if pending is None:
            session.add(
                AgentAnalysisRequest(
                    work_order_id=order.id,
                    fault_context_id=context.id,
                    run_id=self.run_id,
                    attempt_count=order.attempt_count,
                    analysis_generation=order.analysis_generation,
                    context_version=context.version,
                    context_hash=context.context_hash,
                    input_hash=self.input_hash,
                    input_payload=self.input_payload,
                    status=AnalysisRequestStatus.PENDING,
                    next_attempt_at=None,
                )
            )
        append_audit_event(
            session,
            work_order_id=order.id,
            event_type=AuditEventType.CONTEXT_COLLECTED,
            actor_type="worker",
            actor_id=order.lease_owner,
            from_status=WorkOrderStatus.PROCESSING,
            to_status=WorkOrderStatus.CONTEXT_READY,
            details={
                "context_id": str(context.id),
                "context_version": context.version,
                "context_hash": context.context_hash,
                "completeness": context.completeness.value,
                "evidence_count": len(self.outcome.evidence),
                "error_codes": [error["code"] for error in self.outcome.errors][:10],
                "run_id": str(self.run_id),
                "analysis_generation": order.analysis_generation,
                "dispatch": "deferred_to_pr5",
            },
        )


class FaultContextHandler:
    """PR4 read-only handler: collect evidence, then persist it atomically with the handover intent."""

    key = "fault-context-v1"
    readonly = True
    reentrant = True

    def __init__(
        self,
        collector: ContextCollector,
        *,
        run_id_factory: Callable[[], UUID] = uuid4,
    ):
        self.collector = collector
        self._run_id_factory = run_id_factory

    async def prepare(self, claim: ContextClaim) -> ReadyContext:
        try:
            outcome = await self.collector.collect(claim)
        except ContextCollectionError as error:
            raise ContextTaskError(error.code, retryable=error.retryable) from error
        run_id = self._run_id_factory()
        input_payload = {
            "schema_version": AGENT_REQUEST_SCHEMA,
            "work_order_id": str(claim.work_order_id),
            "run_id": str(run_id),
            "attempt_count": claim.attempt_count,
            "analysis_generation": claim.analysis_generation,
            "context_hash": outcome.context_hash,
            "scope": {
                "cluster": outcome.scope.cluster,
                "namespace": outcome.scope.namespace,
                "workload": {"kind": outcome.scope.kind, "name": outcome.scope.name},
            },
            "task": "diagnose_and_draft",
            "fault_context": outcome.payload,
            "supplemental_version": None,
        }
        return ReadyContext(
            outcome=outcome,
            run_id=run_id,
            input_payload=input_payload,
            input_hash=canonical_hash(input_payload),
        )
