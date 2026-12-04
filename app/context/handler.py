from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
from typing import Any, Callable
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.contracts import AnalysisRequest
from app.audit.service import append_audit_event
from app.context.collector import CollectionOutcome, ContextCollectionError, ContextCollector
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.api import FaultScope
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.handlers import ContextClaim, ContextTaskError


@dataclass(frozen=True, slots=True)
class ReadyContext:
    """Prepared context; only the short ``persist`` hook touches the database.

    The persisted Outbox input is the versioned ``AnalysisRequest`` envelope from
    ``app.agent_gateway.contracts`` so PR5 can post it unchanged and the service can
    verify the same hashes the control plane stored.
    """

    outcome: CollectionOutcome
    run_id: UUID
    authorized_scope: FaultScope
    analysis_generation: int
    target_status: WorkOrderStatus = WorkOrderStatus.CONTEXT_READY
    _persisted: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def audit_details(self) -> dict[str, Any]:
        return {
            "context_hash": self._persisted.get("context_hash", self.outcome.context_hash),
            "completeness": self.outcome.completeness.value,
            "evidence_count": len(self.outcome.evidence),
            "error_codes": [error["code"] for error in self.outcome.errors][:10],
            "run_id": str(self.run_id),
            "analysis_generation": self.analysis_generation,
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
            self._persisted["context_hash"] = existing.context_hash
            return

        payload = deepcopy(self.outcome.payload)
        target = payload.get("target") or {}
        if target.get("kind") == "Deployment" and target.get("uid"):
            from app.operations.revisions import verified_revisions
            revisions = await verified_revisions(session, cluster=self.outcome.scope.cluster,
                namespace=self.outcome.scope.namespace, name=self.outcome.scope.name, uid=target["uid"])
            if revisions:
                target["verified_revisions"] = revisions
        from app.context.collector import _canonical_hash
        context_hash = _canonical_hash({**payload, "evidence": self.outcome.evidence})

        # The PR2 gateway contract requires analysis_generation >= 1; column value 0
        # only means "no analysis round has been prepared yet".
        if order.analysis_generation < 1:
            order.analysis_generation = 1
        generation = order.analysis_generation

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
            context_hash=context_hash,
            payload=payload,
            evidence=self.outcome.evidence,
            errors=self.outcome.errors,
            collected_at=self.outcome.collected_at,
        )
        session.add(context)
        await session.flush()
        self._persisted["context_hash"] = context_hash

        pending = await session.scalar(
            select(AgentAnalysisRequest).where(
                AgentAnalysisRequest.work_order_id == order.id,
                AgentAnalysisRequest.analysis_generation == generation,
            )
        )
        if pending is None and order.automation_mode.value != "manual_only" and order.control_mode == "automatic":
            snapshot = {**payload, "evidence": self.outcome.evidence}
            request = AnalysisRequest(
                work_order_id=order.id,
                run_id=self.run_id,
                attempt_count=order.attempt_count,
                analysis_generation=generation,
                context_version=context.version,
                context_hash=context_hash,
                authorized_scope=self.authorized_scope,
                context_snapshot=snapshot,
            )
            session.add(
                AgentAnalysisRequest(
                    work_order_id=order.id,
                    fault_context_id=context.id,
                    run_id=request.run_id,
                    attempt_count=request.attempt_count,
                    analysis_generation=request.analysis_generation,
                    context_version=request.context_version,
                    context_hash=request.context_hash,
                    input_hash=request.input_hash,
                    input_payload=request.model_dump(mode="json"),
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
                "analysis_generation": generation,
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
        return ReadyContext(
            outcome=outcome,
            run_id=self._run_id_factory(),
            authorized_scope=FaultScope(
                cluster=outcome.scope.cluster,
                namespace=outcome.scope.namespace,
                workload={"kind": outcome.scope.kind, "name": outcome.scope.name},
            ),
            # A first collection is round 1 even though the column still reads 0.
            analysis_generation=max(claim.analysis_generation, 1),
        )
