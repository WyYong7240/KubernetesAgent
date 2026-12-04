"""Short-transaction approval scheduling/expiry; never executes cluster changes."""
import argparse
import asyncio
from uuid import uuid4
from sqlalchemy import select, or_
from app.approvals.models import ApprovalRequest, ApprovalState
from app.approvals.schemas import Submit
from app.approvals.service import evaluate, close, submit, SYSTEM
from app.approvals.binding import report_pair
from app.db.models import WorkOrder, ValidationRequest
from app.models.enums import WorkOrderStatus
from app.work_orders.service import WorkOrderStateError


class ApprovalReconciler:
    def __init__(self, sessions):
        self.sessions = sessions

    async def run_once(self):
        changed = False
        async with self.sessions.begin() as session:
            orders = (await session.scalars(select(WorkOrder).where(or_(
                WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL,
                (WorkOrder.status == WorkOrderStatus.DRY_RUN_PASSED) & (WorkOrder.control_mode == "automatic")
                & (WorkOrder.automation_mode == "approval_required")))
                .order_by(WorkOrder.updated_at,WorkOrder.id).with_for_update(skip_locked=True).limit(50))).all()
            for order in orders:
                row = await session.scalar(select(ValidationRequest).where(ValidationRequest.work_order_id == order.id,
                    ValidationRequest.status == "PASSED").with_for_update())
                if order.status == WorkOrderStatus.PENDING_APPROVAL:
                    state = await session.scalar(select(ApprovalState).where(ApprovalState.work_order_id == order.id,
                        ApprovalState.closed_at.is_(None)).with_for_update())
                    if state:
                        request = await session.get(ApprovalRequest,state.approval_id)
                        result = await evaluate(session,order,request,state)
                        if not result["binding_valid"]:
                            changed |= await close(session,order,reason=result["invalid_reasons"][0],action=result["effective_state"])
                elif row and not await session.scalar(select(ApprovalRequest.id).where(ApprovalRequest.validation_id == row.id)):
                    try:
                        sandbox,dry = await report_pair(session,row)
                        payload = Submit(request_id=uuid4(),control_revision=order.control_revision,reason="Automatic approval request",
                            plan_version=row.binding["plan_version"],plan_hash=row.binding["plan_hash"],
                            sandbox_report_id=sandbox.id,dry_run_report_id=dry.id)
                        await submit(session,order,row,payload,SYSTEM)
                        changed = True
                    except (WorkOrderStateError,ValueError,KeyError):
                        continue
                # Rotate fairness even for healthy waiting approvals; no business revision change.
                from sqlalchemy import func
                order.updated_at = func.now()
        return changed


async def main(once):
    from app.core.config import Settings
    from app.db.session import create_session_factory
    from app.security.database import validate_runtime_if_required
    from app.approvals.policy import load_policy
    load_policy()
    settings = Settings.from_environment()
    if not settings.database_url:
        raise ValueError("DATABASE_URL required")
    engine,sessions = create_session_factory(settings.database_url)
    await validate_runtime_if_required(engine)
    try:
        reconciler = ApprovalReconciler(sessions)
        while True:
            await reconciler.run_once()
            if once:
                break
            await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",action="store_true")
    asyncio.run(main(parser.parse_args().once))
