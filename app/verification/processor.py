"""One bounded sample or one fenced compensation per delivery, inside mTLS executor."""
import asyncio
from datetime import timedelta
import time
from sqlalchemy import select
from app.approvals.models import ApprovalRequest, ApprovalState
from app.approvals.service import evaluate as approval_validity
from app.execution.service import record
from app.execution.executor import response_evidence
from app.models.enums import WorkOrderStatus
from app.operations.registry import digest
from app.validation.service import utc
from app.verification.collector import HealthCollector
from app.verification.config import ServiceHealth, execution_service
from app.verification.models import VerificationRun
from app.verification.rules import HealthPolicy, Observation, evaluate
from app.verification.recovery import compensation_decision
from app.verification.service import locked, complete
from app.work_orders.service import WorkOrderService
from app.execution.models import ExecutionEvent
from server.pr8_validator.validation import verify_guards
from server.pr8_validator.recovery import validate_inverse


class VerificationProcessor:
    def __init__(self,sessions,api,policy,settings,*,guards=None,collector=None):
        self.sessions,self.api,self.policy,self.settings=sessions,api,policy,settings
        self.guards=guards
        self.collector=collector or HealthCollector(api)

    async def current(self,session,execution_id,token):
        order,execution,task=await locked(session,execution_id)
        now=await WorkOrderService(session)._database_now()
        if (not task or task.status in {"COMPLETE","ESCALATED"} or task.lease_token!=token
            or not task.lease_expires_at or utc(task.lease_expires_at)<=now):
            return None
        if order.status!=WorkOrderStatus.VERIFYING:
            if order.status==WorkOrderStatus.CANCEL_REQUESTED:
                await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"verification_canceled")
            return None
        return order,execution,task,now

    async def verify(self,execution_id,token):
        async with self.sessions.begin() as session:
            current=await self.current(session,execution_id,token)
            if not current:return
            order,execution,task,now=current
            unknown=task.status=="SUBMITTING"
            compensating=task.status=="COMPENSATING"
            service=ServiceHealth.model_validate(task.binding["service"])
            policy=HealthPolicy.model_validate(task.binding["policy"])
            recovery=dict(task.recovery)
            path=execution.binding["request"]["path"]
            rollback=task.status=="ROLLBACK_OBSERVING"
        if unknown:
            try:
                target=await asyncio.to_thread(self.api.get,path,deadline=time.monotonic()+8)
                observation={"uid":target["metadata"]["uid"],"spec_hash":digest(target["spec"]),
                             "resource_version":target["metadata"]["resourceVersion"]}
            except Exception:
                observation={"read_unavailable":True}
            async with self.sessions.begin() as session:
                current=await self.current(session,execution_id,token)
                if current:
                    order,execution,task,now=current
                    if task.status=="SUBMITTING":
                        await record(session,order,execution,"COMPENSATION_RECONCILED",observation=observation)
                        await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"compensation_effect_unknown")
            return
        if compensating:
            await self.compensate(execution_id,token)
            return
        sample=None
        try:
            async with asyncio.timeout(40):
                sample=await self.collector.collect(path,service)
        except Exception:
            pass
        async with self.sessions.begin() as session:
            current=await self.current(session,execution_id,token)
            if not current:return
            order,execution,task,now=current
            if task.status not in {"OBSERVING","ROLLBACK_OBSERVING"}:return
            rollback=task.status=="ROLLBACK_OBSERVING"
            if rollback:
                policy=policy.model_copy(update={"target_generation":task.recovery["after"]["generation"],
                                                 "target_replicas":task.recovery["after"]["replicas"],"resource_conditions":()})
            events=(await session.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id==execution_id,
                ExecutionEvent.action=="VERIFICATION_SAMPLE").order_by(ExecutionEvent.sequence.desc()).limit(800))).all()
            samples=[Observation.model_validate(e.payload["observation"]) for e in events
                     if e.payload.get("phase")==task.status and e.payload.get("observation")]
            if sample:
                samples.append(sample)
            await record(session,order,execution,"VERIFICATION_SAMPLE",phase=task.status,
                         observation=sample.model_dump(mode="json") if sample else None,
                         error=None if sample else "collection_unavailable")
            started=utc(task.started_at)
            expected=(task.recovery if rollback else task.binding["application"])["after"]["spec_hash"]
            verdict=evaluate(policy,samples,started_at=started,now=now,applied_spec_hash=expected)
            # An outage on this sampling attempt cannot reuse older healthy evidence.
            if sample is None:
                verdict=type(verdict)(outcome="insufficient",reasons=("collection_unavailable",),sample_count=len(samples))
            task.result=verdict.model_dump(mode="json")
            if "target_changed" in verdict.reasons:
                await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"target_changed")
                return
            if verdict.outcome=="healthy":
                await complete(session,order,execution,task,
                    WorkOrderStatus.ROLLED_BACK if rollback else WorkOrderStatus.RESOLVED,
                    "rollback_health_confirmed" if rollback else "health_confirmed",health="healthy")
                return
            if now>=utc(task.deadline):
                if rollback:
                    await complete(session,order,execution,task,WorkOrderStatus.ROLLED_BACK,
                        "rollback_applied_business_requires_manual_followup",health=verdict.outcome)
                    return
                grant=execution.binding["approval_binding"]["compensation"]
                if verdict.outcome=="unhealthy" and grant.get("kind") in {"restore_pre_execution_replicas", "restore_pre_execution_resources"}:
                    task.status="COMPENSATING"
                    await record(session,order,execution,"COMPENSATION_QUEUED",health=verdict.model_dump(mode="json"))
                else:
                    await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,"health_"+verdict.outcome,health=verdict.outcome)
                    return
            task.next_sample_at=now+timedelta(seconds=service.interval_seconds)
            task.lease_token=task.lease_expires_at=None

    async def authorized(self,session,order,execution,task,now):
        approval=await session.get(ApprovalRequest,execution.approval_id)
        state=await session.get(ApprovalState,execution.approval_id)
        if (execution.status!="APPLIED" or not execution.active or not self.settings.permits(execution.binding["approval_binding"])
            or order.control_revision!=task.binding["control_revision"] or not approval or not state
            or digest(approval.binding)!=digest(execution.binding["approval_binding"])):
            return False
        validity=await approval_validity(session,order,approval,state,execution=execution,recovery=True)
        return validity["binding_valid"] and validity["effective_state"]=="APPROVED"

    async def compensate(self,execution_id,token):
        try:
            async with self.sessions.begin() as session:
                current=await self.current(session,execution_id,token)
                if not current:return
                order,execution,task,now=current
                if task.status!="COMPENSATING":return
                if not await self.authorized(session,order,execution,task,now):
                    raise ValueError("compensation_authorization_invalid")
                original_policy=self.policy()
                service=execution_service(execution)
                if service is None or service.model_dump(mode="json")!=task.binding["service"]:
                    raise ValueError("health_policy_changed")
            if self.guards is None:
                raise ValueError("compensation_requires_admission_guards")
            await asyncio.to_thread(verify_guards,self.api,self.guards,time.monotonic()+15,bootstrap="pr10-executor-bootstrap-lock")
            before,patch=await asyncio.to_thread(validate_inverse,self.api,execution,task,original_policy,deadline=time.monotonic()+25)
            result=compensation_decision(operation=task.binding["policy"]["operation"],execution_status=execution.status,
                grant=execution.binding["approval_binding"]["compensation"],now=now,attempts=task.compensation_attempts,
                target_uid=execution.target_uid,current_uid=before["metadata"]["uid"],
                applied_spec_hash=task.binding["application"]["after"]["spec_hash"],current_spec_hash=digest(before["spec"]),
                scope_permitted=True,reverse_dry_run_passed=True)
            if result!="eligible_for_executor_recheck":raise ValueError(result)
            async with self.sessions.begin() as session:
                current=await self.current(session,execution_id,token)
                if not current:return
                order,execution,task,now=current
                if task.status!="COMPENSATING" or task.compensation_attempts!=0 or not await self.authorized(session,order,execution,task,now):
                    raise ValueError("compensation_authorization_changed")
                task.compensation_attempts=1
                task.status="SUBMITTING"
                task.recovery={"request":patch,"before_spec_hash":digest(before["spec"])}
                await record(session,order,execution,"COMPENSATION_SUBMITTING",request_hash=digest(patch))
            # Intent is durable. No recovery path ever repeats this PATCH.
            async with self.sessions.begin() as session:
                current=await self.current(session,execution_id,token)
                if not current:return
                order,execution,task,now=current
                if (task.status!="SUBMITTING" or not await self.authorized(session,order,execution,task,now)
                    or self.policy().policy_digest!=original_policy.policy_digest):
                    raise ValueError("compensation_write_gate_closed")
                from app.operations.templates import patch_api
                inverse_request={**execution.binding["request"], "body":patch,"query":{"fieldValidation":"Strict"}}
                response=await asyncio.to_thread(patch_api,self.api,inverse_request,deadline=time.monotonic()+8)
                evidence=response_evidence(before,response,inverse_request)
                if not evidence["after"].get("generation"):
                    raise ValueError("compensation_generation_missing")
                task.recovery={**task.recovery,**evidence}
                task.status="ROLLBACK_OBSERVING"
                task.started_at=now
                task.deadline=now+timedelta(seconds=ServiceHealth.model_validate(task.binding["service"]).timeout_seconds)
                task.next_sample_at=now
                task.lease_token=task.lease_expires_at=None
                await record(session,order,execution,"COMPENSATION_APPLIED",evidence=evidence)
        except Exception:
            async with self.sessions.begin() as session:
                current=await self.current(session,execution_id,token)
                if current:
                    order,execution,task,now=current
                    await complete(session,order,execution,task,WorkOrderStatus.ESCALATED,
                        "compensation_effect_unknown" if task.status=="SUBMITTING" else "compensation_precheck_failed")
