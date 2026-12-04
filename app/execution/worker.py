"""Persistent queue and conservative recovery. A lost write is never re-enqueued."""
import argparse
import asyncio
from datetime import timedelta
from uuid import uuid4, uuid5, NAMESPACE_URL
from sqlalchemy import select, or_, and_
from app.db.models import WorkOrder
from app.execution.models import ExecutionRun
from app.execution.service import locked, eligible, record, finish
from app.models.enums import WorkOrderStatus
from app.validation.service import utc
from app.work_orders.service import WorkOrderService


class ExecutionWorker:
    def __init__(self, sessions, adapter=None, *, settings=None):
        from app.execution.config import ExecutionSettings
        self.sessions, self.adapter = sessions, adapter
        self.settings = settings or ExecutionSettings.from_environment()

    async def run_once(self):
        if await self.schedule_once():
            return True
        async with self.sessions() as session:
            ids = (await session.scalars(select(ExecutionRun.id).join(WorkOrder,WorkOrder.id == ExecutionRun.work_order_id).where(or_(
                ExecutionRun.status.in_(["QUEUED","PRECHECK","SUBMITTING","UNKNOWN"]),
                and_(ExecutionRun.status == "APPLIED",WorkOrder.status == WorkOrderStatus.CANCEL_REQUESTED)))
                .order_by(ExecutionRun.created_at).limit(50))).all()
        for execution_id in ids:
            token = None
            async with self.sessions.begin() as session:
                order, run = await locked(session, execution_id)
                now = await WorkOrderService(session)._database_now()
                if run.status == "APPLIED" and order.status == WorkOrderStatus.CANCEL_REQUESTED:
                    await finish(session,order,run,"ESCALATED",error="canceled_after_application")
                    return True
                if run.status not in {"QUEUED","PRECHECK","SUBMITTING","UNKNOWN"}:
                    continue
                if run.lease_expires_at and utc(run.lease_expires_at) > now:
                    continue
                if run.status in {"SUBMITTING","UNKNOWN"}:
                    if run.generation >= 3:
                        await finish(session,order,run,"ESCALATED",error="executor_reconciliation_unavailable")
                        return True
                    run.status = "UNKNOWN"
                    await record(session, order, run, "RECONCILING", reason="submission_result_missing")
                    # A missing durable API response cannot be reconstructed from replicas alone.
                    # Remote executor GET reconciliation provides observations, never another PATCH.
                    token = run.lease_token = uuid4()
                elif run.generation >= 3:
                    await finish(session,order,run,"REJECTED",error="executor_delivery_unavailable")
                    return True
                elif order.status == WorkOrderStatus.CANCEL_REQUESTED:
                    await finish(session, order, run, "CANCELED", error="canceled_before_submission")
                    return True
                elif not await eligible(session, order, run, settings=self.settings):
                    await finish(session, order, run, "REJECTED", error="execution_authorization_changed")
                    return True
                elif self.adapter is None:
                    await finish(session,order,run,"REJECTED",error="executor_not_configured")
                    return True
                else:
                    run.status = "PRECHECK"
                    token = run.lease_token = uuid4()
                    await record(session, order, run, "PRECHECK", generation=run.generation + 1)
                run.generation += 1
                run.lease_expires_at = now + timedelta(seconds=self.settings.lease_seconds)
            if self.adapter:
                try:
                    await self.adapter.execute(execution_id, token)
                except Exception:
                    # Keep the persisted phase. The next lease recovery decides whether writing is safe.
                    pass
            return True
        return False

    async def schedule_once(self):
        """Only approval_required automatic control can dispatch after a human approval."""
        if not self.settings.enabled:
            return False
        from app.approvals.models import ApprovalRequest, ApprovalState
        from app.approvals.service import SYSTEM, evaluate
        from app.api.executions import Start
        from app.execution.service import start
        from sqlalchemy.exc import IntegrityError
        from app.work_orders.service import WorkOrderStateError
        async with self.sessions() as session:
            candidates = (await session.scalars(select(WorkOrder.id)
                .join(ApprovalState, ApprovalState.work_order_id == WorkOrder.id)
                .where(WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL, WorkOrder.control_mode == "automatic",
                    WorkOrder.automation_mode == "approval_required", ApprovalState.state == "APPROVED",
                    ApprovalState.closed_at.is_(None)).order_by(WorkOrder.updated_at, WorkOrder.id).limit(50))).all()
        # A paused campaign must not starve unrelated eligible services in this scheduling pass.
        for order_id in candidates:
            try:
                async with self.sessions.begin() as session:
                    order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id,
                        WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL, WorkOrder.control_mode == "automatic",
                        WorkOrder.automation_mode == "approval_required").with_for_update(skip_locked=True))
                    if order is None:
                        continue
                    state = await session.scalar(select(ApprovalState).where(ApprovalState.work_order_id == order.id,
                        ApprovalState.closed_at.is_(None)))
                    approval = await session.get(ApprovalRequest, state.approval_id) if state else None
                    if not approval or not self.settings.permits(approval.binding):
                        continue
                    result = await evaluate(session, order, approval, state)
                    if not result["binding_valid"] or result["effective_state"] != "APPROVED":
                        continue
                    payload = Start(request_id=uuid5(NAMESPACE_URL,"pr10-execution:"+str(approval.id)),
                        control_revision=order.control_revision,approval_binding_hash=approval.binding_hash,
                        reason="Automatic continuation after exact human approval")
                    await start(session,order,approval,state,payload,SYSTEM,settings=self.settings,automatic=True)
                    return True
            except (IntegrityError, WorkOrderStateError):
                continue
        return False


async def main(once):
    from app.core.config import Settings
    from app.db.session import create_session_factory
    from app.security.database import validate_runtime_if_required
    from app.execution.config import ExecutionSettings
    from app.execution.remote import HTTPSExecutor
    config = ExecutionSettings.from_environment()
    if config.enabled and not config.url:
        raise ValueError("Enabled execution Worker requires EXECUTION_URL and EXECUTION_CERT_DIR")
    engine, sessions = create_session_factory(Settings.from_environment().database_url)
    await validate_runtime_if_required(engine)
    worker = ExecutionWorker(sessions, HTTPSExecutor(config) if config.url else None, settings=config)
    try:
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
