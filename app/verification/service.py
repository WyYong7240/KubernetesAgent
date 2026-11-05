"""Short-transaction queue operations; all detailed evidence uses the PR10 ledger."""
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import select
from app.db.models import WorkOrder
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.service import locked as execution_locked, record, transition
from app.models.enums import WorkOrderStatus
from app.verification.models import VerificationRun
from app.verification.config import ServiceHealth
from app.verification.rules import HealthPolicy
from app.validation.service import utc
from app.work_orders.service import WorkOrderService


async def locked(session, execution_id):
    order, execution = await execution_locked(session, execution_id)
    task = await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==execution_id).with_for_update())
    return order, execution, task


async def complete(session, order, execution, task, status, reason, *, health=None):
    task.result = {"reason":reason,"business_health":health or "unknown"}
    task.status = "COMPLETE" if status in {WorkOrderStatus.RESOLVED,WorkOrderStatus.ROLLED_BACK} else "ESCALATED"
    task.lease_token = task.lease_expires_at = None
    # Automatic release only on proven health; rollback or escalation requires review.
    if status == WorkOrderStatus.RESOLVED:
        execution.active = False
    await record(session,order,execution,"VERIFICATION_FINISHED",verification_id=str(task.id),**task.result)
    transition(session,order,status,reason)


class VerificationQueue:
    def __init__(self,sessions,adapter):
        self.sessions,self.adapter=sessions,adapter

    async def schedule_once(self):
        async with self.sessions.begin() as session:
            execution = await session.scalar(select(ExecutionRun).join(WorkOrder,WorkOrder.id==ExecutionRun.work_order_id)
                .where(ExecutionRun.status=="APPLIED",WorkOrder.status==WorkOrderStatus.VERIFYING,
                       ~select(VerificationRun.id).where(VerificationRun.execution_id==ExecutionRun.id).exists())
                .order_by(ExecutionRun.created_at).limit(1))
            if execution is None:
                return False
            order,execution = await execution_locked(session,execution.id)
            if order.status != WorkOrderStatus.VERIFYING or await session.scalar(select(VerificationRun.id).where(VerificationRun.execution_id==execution.id)):
                return False
            event = await session.scalar(select(ExecutionEvent).where(ExecutionEvent.execution_id==execution.id,
                ExecutionEvent.action=="APPLIED").order_by(ExecutionEvent.sequence.desc()).limit(1))
            evidence = event.payload.get("evidence",{}) if event else {}
            now = await WorkOrderService(session)._database_now()
            if "health" not in evidence or not evidence["after"].get("generation"):
                await record(session,order,execution,"VERIFICATION_UNAVAILABLE",reason="execution_health_contract_missing")
                transition(session,order,WorkOrderStatus.ESCALATED,"execution_health_contract_missing")
                return True
            service = ServiceHealth.model_validate(evidence["health"]["service"])
            from app.policy.schemas import VerificationCondition
            resource_conditions=tuple(VerificationCondition.model_validate(c) for c in execution.binding["approval_binding"]["verification"]
                                      if c["metric"] in {"deployment_available_replicas","pod_ready_ratio"})
            op = execution.binding["approval_binding"]["validation_binding"]["operation_binding"]["operation_id"]
            policy = HealthPolicy(operation=op,target_uid=execution.target_uid,
                target_generation=evidence["after"]["generation"],target_replicas=evidence["after"]["replicas"],
                business_conditions=service.conditions,window_seconds=service.window_seconds,
                resource_conditions=resource_conditions,
                sample_interval_seconds=service.interval_seconds,min_requests=service.min_requests)
            started = utc(event.created_at)
            task = VerificationRun(id=uuid4(),execution_id=execution.id,
                binding={"service":service.model_dump(mode="json"),"policy":policy.model_dump(mode="json"),
                         "application":evidence,"control_revision":order.control_revision},
                started_at=started,next_sample_at=now,deadline=started+timedelta(seconds=service.timeout_seconds),
                status="OBSERVING",generation=0,compensation_attempts=0,recovery={},result={})
            session.add(task)
            await record(session,order,execution,"VERIFICATION_QUEUED",verification_id=str(task.id))
            return True

    async def run_once(self):
        scheduled=await self.schedule_once()
        async with self.sessions() as session:
            ids = (await session.scalars(select(VerificationRun.execution_id).where(
                VerificationRun.status.notin_(["COMPLETE","ESCALATED"]))
                .order_by(VerificationRun.next_sample_at).limit(50))).all()
        for execution_id in ids:
            async with self.sessions.begin() as session:
                order,execution,task = await locked(session,execution_id)
                now = await WorkOrderService(session)._database_now()
                if task.status in {"COMPLETE","ESCALATED"}:
                    continue
                if order.status != WorkOrderStatus.VERIFYING:
                    if order.status == WorkOrderStatus.CANCEL_REQUESTED:
                        await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"verification_canceled")
                    else:
                        task.status="ESCALATED"
                        task.lease_token=task.lease_expires_at=None
                        await record(session,order,execution,"VERIFICATION_STOPPED",reason="work_order_stage_changed")
                    return True
                if utc(task.next_sample_at)>now or (task.lease_expires_at and utc(task.lease_expires_at)>now):
                    continue
                if task.status == "SUBMITTING":
                    # Compensation starts after the observation deadline. Its
                    # crash recovery therefore needs a separate bounded window
                    # anchored to the immutable intent, not that old deadline.
                    # The processor's SUBMITTING path performs GET only.
                    intent = await session.scalar(select(ExecutionEvent).where(
                        ExecutionEvent.execution_id==execution_id,
                        ExecutionEvent.action=="COMPENSATION_SUBMITTING")
                        .order_by(ExecutionEvent.sequence.desc()).limit(1))
                    if intent is None or now > utc(intent.created_at)+timedelta(seconds=180):
                        await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"compensation_effect_unknown")
                        return True
                elif now > utc(task.deadline)+timedelta(seconds=120):
                    await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"verification_delivery_deadline")
                    return True
                token = task.lease_token = uuid4()
                task.generation += 1
                task.lease_expires_at = now+timedelta(seconds=90)
                task.next_sample_at = now+timedelta(seconds=30)
            try:
                await self.adapter.verify(execution_id,token)
            except Exception:
                # Durable lease expires; no write can be retried after SUBMITTING.
                pass
            return True
        return scheduled
