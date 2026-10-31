"""Bounded, crash-recoverable validation worker; no shell or Kubernetes credentials."""
from __future__ import annotations

import asyncio
import argparse
import json
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import select, or_, and_, case

from app.context.redaction import redact_context_value
from app.db.models import CommandPlan, ValidationRequest, ValidationReport, WorkOrder
from app.models.enums import AuditEventType, WorkOrderStatus
from app.validation.contracts import ValidationInput, StageResult, UnavailableAdapter, require_pass_evidence
from app.validation.service import (automatic, active_request, audit, check_binding, submit, utc)
from app.work_orders.service import WorkOrderService, WorkOrderStateError


class ValidationWorker:
    def __init__(self, sessions, *, sandbox=None, dry_run=None, timeout_seconds=30, lease_seconds=60):
        if not 0 < timeout_seconds < lease_seconds <= 300:
            raise ValueError("Validation requires 0 < timeout < lease <= 300 seconds")
        self.sessions = sessions
        self.adapters = {"sandbox": sandbox or UnavailableAdapter(), "dry_run": dry_run or UnavailableAdapter()}
        self.timeout, self.lease = timeout_seconds, lease_seconds

    async def schedule_once(self):
        async with self.sessions.begin() as session:
            previously_selected = select(ValidationRequest.id).join(CommandPlan,
                CommandPlan.id == ValidationRequest.plan_id).where(
                ValidationRequest.work_order_id == WorkOrder.id,
                CommandPlan.analysis_generation == WorkOrder.analysis_generation).exists()
            orders = (await session.scalars(select(WorkOrder).where(
                WorkOrder.status == WorkOrderStatus.PLAN_READY, WorkOrder.control_mode == "automatic",
                WorkOrder.automation_mode.in_(["auto_validate", "approval_required"]), ~previously_selected).order_by(WorkOrder.created_at)
                .with_for_update(skip_locked=True).limit(50))).all()
            for order in orders:
                if await active_request(session, order.id):
                    continue
                plans = (await session.scalars(select(CommandPlan).where(CommandPlan.work_order_id == order.id,
                    CommandPlan.analysis_generation == order.analysis_generation,
                    CommandPlan.accepted.is_(True), CommandPlan.intent == "change"))).all()
                if len(plans) != 1:
                    continue  # Independent alternatives require a human choice.
                plan = plans[0]
                # A withdrawn/expired binding requires explicit resubmission/new analysis.
                if await session.scalar(select(ValidationRequest.id).where(ValidationRequest.plan_id == plan.id)):
                    continue
                try:
                    await submit(session, order, plan.id, request_key=uuid4(), version=plan.version,
                        plan_hash=plan.plan_hash, revision=order.control_revision, actor="auto_validate",
                        reason="Automatic validation policy", human=False)
                except WorkOrderStateError:
                    continue
                return True
        return False

    async def claim(self):
        async with self.sessions.begin() as session:
            now = await WorkOrderService(session)._database_now()
            auto = and_(WorkOrder.control_mode == "automatic", WorkOrder.automation_mode.in_(["auto_validate", "approval_required"]))
            candidates = (await session.execute(select(ValidationRequest.id, ValidationRequest.work_order_id)
                .join(WorkOrder, WorkOrder.id == ValidationRequest.work_order_id).where(
                or_(and_(ValidationRequest.status == "QUEUED", or_(ValidationRequest.human_requested.is_(True), auto)),
                    and_(ValidationRequest.status == "WAITING_DRY_RUN", auto),
                    and_(ValidationRequest.status == "RUNNING", ValidationRequest.lease_expires_at <= now),
                    ValidationRequest.status == "PASSED",
                    and_(ValidationRequest.status.in_(["QUEUED", "RUNNING", "WAITING_DRY_RUN", "BLOCKED", "FAILED"]), ValidationRequest.expires_at <= now)))
                .order_by(case((ValidationRequest.status == "PASSED", 1), else_=0), ValidationRequest.created_at).limit(50))).all()
            for job_id, order_id in candidates:
                # All API / worker paths lock order before request to avoid lock inversion.
                order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id)
                    .with_for_update(skip_locked=True))
                if order is None:
                    continue
                row = await session.scalar(select(ValidationRequest).where(ValidationRequest.id == job_id).with_for_update())
                if row.status in {"WITHDRAWN", "EXPIRED"}:
                    continue
                if row.status == "RUNNING" and utc(row.lease_expires_at) > now:
                    continue
                # A completed dry-run remains valid until its bound expiry.
                binding_valid = await check_binding(session, order, row, now)
                if not binding_valid:
                    from app.approvals.service import close
                    await close(session, order, reason="binding_expired_or_changed", action="EXPIRED")
                    row.status, row.error_code = "EXPIRED", "binding_expired_or_changed"
                    row.lease_token, row.lease_expires_at = None, None
                    if order.status in {WorkOrderStatus.SANDBOX_PASSED, WorkOrderStatus.DRY_RUN_PASSED}:
                        WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PLAN_READY,
                            event_type=AuditEventType.STATUS_CHANGED, actor_type="validation",
                            details={"action": "validation_expired", "validation_id": str(row.id)})
                    audit(session, row, "validation_expired")
                    continue
                if row.status == "WAITING_DRY_RUN":
                    if not automatic(order):
                        continue
                    row.human_requested = False
                    row.control_revision = order.control_revision
                elif row.status not in {"QUEUED", "RUNNING"}:
                    continue
                if row.status != "RUNNING":
                    if not row.human_requested and not automatic(order):
                        continue
                    if row.human_requested and row.control_revision != order.control_revision:
                        row.status, row.error_code = "BLOCKED", "control_revision_changed"
                        audit(session, row, "validation_blocked", error_code=row.error_code)
                        continue
                # A running stage is already authorized, including recovery after takeover.
                row.control_revision = order.control_revision
                row.status, row.lease_token = "RUNNING", uuid4()
                row.lease_expires_at = now + timedelta(seconds=self.lease)
                row.attempts += 1
                audit(session, row, "validation_claimed", attempt=row.attempts)
                return ValidationInput(validation_id=row.id, attempt=row.attempts, stage=row.stage,
                    binding=row.binding), row.lease_token, order.id
        return None

    async def finish(self, request, token, order_id, result):
        require_pass_evidence(result)
        if (result.validation_id, result.attempt, result.stage, result.binding_hash) != (
            request.validation_id, request.attempt, request.stage, request.binding["binding_hash"]):
            raise ValueError("Adapter result binding mismatch")
        async with self.sessions.begin() as session:
            order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id).with_for_update())
            row = await session.scalar(select(ValidationRequest).where(ValidationRequest.id == request.validation_id).with_for_update())
            now = await WorkOrderService(session)._database_now()
            if (row.status != "RUNNING" or row.lease_token != token or row.attempts != request.attempt
                or utc(row.lease_expires_at) <= now):
                return False
            if not await check_binding(session, order, row, now):
                row.status, row.error_code = "EXPIRED", "binding_expired_or_changed"
                row.lease_token, row.lease_expires_at = None, None
                if order.status == WorkOrderStatus.SANDBOX_PASSED:
                    WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PLAN_READY,
                        event_type=AuditEventType.STATUS_CHANGED, actor_type="validation",
                        details={"action": "validation_expired", "validation_id": str(row.id)})
                audit(session, row, "validation_expired")
                return False
            payload = redact_context_value(result.model_dump(mode="json"))
            payload["binding_hash"] = row.binding["binding_hash"]
            payload["limitations"] = ["Dry-run does not reserve capacity or prove scheduling/rollout health.",
                "Validation alone grants neither approval nor actual repair execution."]
            session.add(ValidationReport(validation_id=row.id, attempt=row.attempts, stage=row.stage,
                outcome=result.outcome, payload=payload))
            row.lease_token, row.lease_expires_at, row.error_code = None, None, result.error_code
            if result.outcome != "passed":
                row.status = "BLOCKED" if result.outcome == "unavailable" else "FAILED"
            else:
                target = WorkOrderStatus.SANDBOX_PASSED if row.stage == "sandbox" else WorkOrderStatus.DRY_RUN_PASSED
                WorkOrderService(session)._transition_in_transaction(order, target,
                    event_type=AuditEventType.STATUS_CHANGED, actor_type="validation",
                    details={"action": "validation_stage_passed", "validation_id": str(row.id), "stage": row.stage})
                if row.stage == "sandbox":
                    row.stage, row.status = "dry_run", "WAITING_DRY_RUN"
                    row.human_requested = False
                else:
                    row.status = "PASSED"
            audit(session, row, "validation_result", outcome=result.outcome, attempt=row.attempts)
            return True

    async def run_once(self):
        await self.schedule_once()
        claim = await self.claim()
        if claim is None:
            return False
        request, token, order_id = claim
        try:
            result = StageResult.model_validate(await asyncio.wait_for(
                self.adapters[request.stage].validate(request.model_copy(deep=True)), timeout=self.timeout))
            if (result.validation_id, result.attempt, result.stage, result.binding_hash) != (
                request.validation_id, request.attempt, request.stage, request.binding["binding_hash"]):
                raise ValueError("Adapter returned another binding")
            require_pass_evidence(result)
            if len(json.dumps(result.model_dump(mode="json"), allow_nan=False).encode()) > 65536:
                raise ValueError("Report exceeds size limit")
        except Exception as error:
            result = StageResult(validation_id=request.validation_id, attempt=request.attempt, stage=request.stage,
                binding_hash=request.binding["binding_hash"], outcome="failed", capability_version="adapter-error",
                error_code="adapter_timeout" if isinstance(error, TimeoutError) else "adapter_invalid_or_failed")
        await self.finish(request, token, order_id, result)
        return True


async def main(once):
    from app.core.config import Settings
    from app.db.session import create_session_factory
    from app.security.database import validate_runtime_if_required
    settings = Settings.from_environment()
    from app.validation.config import ValidationSettings
    validation_settings = ValidationSettings.from_environment()
    from app.operations.policy import load_policy
    load_policy()
    if not settings.database_url:
        raise ValueError("DATABASE_URL is required")
    engine, sessions = create_session_factory(settings.database_url)
    await validate_runtime_if_required(engine)
    try:
        worker = validation_settings.worker(sessions)
        while True:
            await worker.run_once()
            if once:
                break
            await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    asyncio.run(main(parser.parse_args().once))
