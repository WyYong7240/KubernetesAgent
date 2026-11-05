"""PR11 durable workflow with explicit fake cluster/metrics; no live-write claim."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4
import pytest
from sqlalchemy import select
from app.execution.service import record
from app.execution.models import ExecutionRun, ExecutionEvent
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue
from app.verification.processor import VerificationProcessor
from app.verification.collector import HealthCollector
from app.verification.rules import Observation
from app.operations.registry import digest
from app.work_orders.service import WorkOrderService
from app.db.models import WorkOrder
from app.models.enums import WorkOrderStatus
from server.pr8_validator.validation import merge_patch
from test_execution import execution_ready, security, validation_db, queued, WriteAPI, ControlledExecutor, ExecutionWorker, ExecutionSettings, load_policy


class Cluster(WriteAPI):
    def __init__(self):
        super().__init__()
        self.lost_compensation=False

    def request(self,method,path,*,deadline,query,body):
        assert query in ({"fieldValidation":"Strict"},{"dryRun":"All","fieldValidation":"Strict"})
        if body["metadata"]["resourceVersion"]!=self.target["metadata"]["resourceVersion"]:
            raise ValueError("conflict")
        result=merge_patch(self.target,body)
        result["metadata"]["resourceVersion"]=str(int(self.target["metadata"]["resourceVersion"])+1)
        result["metadata"]["generation"]+=1
        if "dryRun" not in query:
            self.writes+=1
            self.target=result
            if self.lost_compensation and self.writes>1:raise ValueError("response_lost")
        return deepcopy(result)


@pytest.fixture
async def workflow(validation_db,execution_ready,monkeypatch,tmp_path):
    api=Cluster()
    clock=[datetime.now(UTC)]
    health={"bad":False,"missing":False}
    service={"cluster":"test-cluster","namespace":"k8sagentsystem","target":"api",
             "prometheus_url":"https://metrics.invalid","metric_window_seconds":30,"queries":{k:k for k in ("error_rate","requests","alert_firing","source_age_seconds")},
             "conditions":[{"metric":"error_rate","operator":"<=","threshold":.01,"window_seconds":30}]}
    path=tmp_path/'health.json'
    path.write_text(json.dumps({"schema_version":1,"services":[service]}))
    monkeypatch.setenv("VERIFICATION_POLICY_FILE",str(path))
    async def sample(self,path,service):
        if health["missing"]:raise ValueError("unavailable")
        target=api.target
        return Observation(collected_at=clock[0],source="explicit-test",target_uid=target["metadata"]["uid"],
            generation=target["metadata"]["generation"],observed_generation=target["metadata"]["generation"],
            spec_hash=digest(target["spec"]),replicas=target["spec"]["replicas"],updated_replicas=target["spec"]["replicas"],
            total_replicas=target["spec"]["replicas"],
            ready_replicas=target["spec"]["replicas"],available_replicas=target["spec"]["replicas"],
            metrics={"error_rate":.1 if health["bad"] else .001},requests=100,alert_firing=False,
            metrics_started_at=clock[0]-timedelta(seconds=30),metrics_ended_at=clock[0])
    monkeypatch.setattr(HealthCollector,"collect",sample)
    run_id=await queued(execution_ready)
    executor=ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())
    await ExecutionWorker(validation_db,executor).run_once()
    async with validation_db() as session:
        assert (await session.get(ExecutionRun,run_id)).status=="APPLIED"
    processor=VerificationProcessor(validation_db,api,load_policy,ExecutionSettings.from_environment(),guards=[])
    monkeypatch.setattr("app.verification.processor.verify_guards",lambda *a,**kw:{})
    worker=VerificationQueue(validation_db,processor)
    await worker.run_once()
    async def now(self):return clock[0]
    monkeypatch.setattr(WorkOrderService,"_database_now",now)
    yield validation_db,execution_ready,run_id,api,clock,health,worker,processor


async def task_state(w):
    sessions,_,run_id,*_=w
    async with sessions() as session:
        task=await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==run_id))
        run=await session.get(ExecutionRun,run_id)
        order=await session.get(WorkOrder,run.work_order_id)
        return task,run,order


async def advance(w,seconds=30):
    w[4][0]+=timedelta(seconds=seconds)
    await w[6].run_once()


@pytest.mark.parametrize("execution_ready",[False,True],indirect=True)
async def test_health_resolves_and_releases_mutex_after_full_window(workflow):
    for _ in range(15):await advance(workflow)
    task,run,order=await task_state(workflow)
    assert order.status==WorkOrderStatus.RESOLVED and not run.active
    assert task.result["business_health"]=="healthy" and workflow[3].writes==1
    assert not await workflow[6].run_once()


@pytest.mark.parametrize("mode",["missing","bad","drift"])
async def test_missing_failed_and_external_change_escalate(workflow,mode):
    if mode=="drift":workflow[3].target["spec"]["replicas"]=4
    else:workflow[5][mode]=True
    for _ in range(22):await advance(workflow)
    task,run,order=await task_state(workflow)
    assert order.status==WorkOrderStatus.ESCALATED and run.active
    assert workflow[3].writes==1


async def test_old_fence_and_restart_continue_without_reexecuting(workflow):
    sessions,_,run_id,api,clock,_,worker,processor=workflow
    async with sessions.begin() as session:
        task=await session.scalar(select(VerificationRun))
        task.lease_token=uuid4();task.lease_expires_at=clock[0]+timedelta(seconds=10)
    await processor.verify(run_id,uuid4())
    assert not await worker.run_once()
    replacement=VerificationQueue(sessions,processor)
    for _ in range(15):
        clock[0]+=timedelta(seconds=30)
        await replacement.run_once()
    assert (await task_state(workflow))[2].status==WorkOrderStatus.RESOLVED and api.writes==1


@pytest.mark.parametrize("execution_ready",[{"compensation":True}],indirect=True)
@pytest.mark.parametrize("recovery",["read", "expired", "unavailable"])
async def test_durable_compensation_intent_has_bounded_read_recovery_after_old_deadline(workflow,recovery):
    sessions,_,run_id,api,clock,_,worker,_=workflow
    async with sessions.begin() as session:
        task=await session.scalar(select(VerificationRun))
        run=await session.get(ExecutionRun,run_id)
        task.status="SUBMITTING"
        task.compensation_attempts=1
        task.deadline=clock[0]-timedelta(seconds=300)
        task.next_sample_at=clock[0]-timedelta(seconds=1)
        task.lease_token=task.lease_expires_at=None
        run.sequence+=1
        session.add(ExecutionEvent(execution_id=run_id,sequence=run.sequence,
            action="COMPENSATION_SUBMITTING",payload={"request_hash":"a"*64},
            created_at=clock[0]-timedelta(seconds=240 if recovery=="expired" else 30)))
    calls=[]
    if recovery=="unavailable":
        class Unavailable:
            async def verify(self,*args):
                calls.append(args)
                raise OSError("explicit unavailable recovery fixture")
        worker=VerificationQueue(sessions,Unavailable())
    assert await worker.run_once()
    if recovery=="unavailable":
        assert (await task_state(workflow))[0].status=="SUBMITTING"
        clock[0]+=timedelta(seconds=100)
        assert await worker.run_once()
        clock[0]+=timedelta(seconds=100)
        assert await worker.run_once()
        assert len(calls)==2
    task,run,order=await task_state(workflow)
    assert task.status=="ESCALATED" and order.status==WorkOrderStatus.ESCALATED
    assert task.result["reason"]=="compensation_effect_unknown"
    assert run.active and task.compensation_attempts==1 and api.writes==1
    async with sessions() as session:
        reconciled=await session.scalar(select(ExecutionEvent.id).where(
            ExecutionEvent.execution_id==run_id,ExecutionEvent.action=="COMPENSATION_RECONCILED"))
        assert bool(reconciled)==(recovery=="read")
    assert not await worker.run_once()


async def test_verification_cancel_preserves_target_lock(workflow):
    sessions,ready,*_=workflow
    client,prefix=ready[:2]
    response=await client.post(prefix+'/cancel',json={"reason":"cancel observation"})
    assert response.status_code==200,response.text
    await advance(workflow)
    assert (await task_state(workflow))[2].status==WorkOrderStatus.ESCALATED
    assert (await task_state(workflow))[1].active


async def test_legacy_application_without_contract_escalates(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    api=WriteAPI()
    await ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())).run_once()
    worker=VerificationQueue(validation_db,None)
    await worker.run_once()
    async with validation_db() as session:
        run=await session.get(ExecutionRun,run_id)
        assert (await session.get(WorkOrder,run.work_order_id)).status==WorkOrderStatus.ESCALATED


@pytest.mark.parametrize("execution_ready",[{"compensation":True}],indirect=True)
@pytest.mark.parametrize("failure",[None,"lost_response","drift","expired","hpa","pdb","quota"])
async def test_compensation_is_linked_bounded_and_observed(workflow,failure):
    sessions,_,run_id,api,clock,health,worker,processor=workflow
    health["bad"]=True
    for _ in range(22):
        await advance(workflow)
        if (await task_state(workflow))[0].status=="COMPENSATING":break
    task,run,order=await task_state(workflow)
    assert task.status=="COMPENSATING",task.result
    if failure=="lost_response":api.lost_compensation=True
    if failure=="drift":api.target["spec"]["replicas"]=4
    if failure=="hpa":api.lists["hpa"]=[{"metadata":{"namespace":"k8sagentsystem"},"spec":{"scaleTargetRef":{"apiVersion":"apps/v1","kind":"Deployment","name":"api"}}}]
    if failure=="pdb":api.lists["pdb"]=[{"metadata":{"namespace":"k8sagentsystem","generation":1},"spec":{"selector":{}},"status":{"observedGeneration":1,"disruptionsAllowed":0}}]
    if failure=="quota":api.lists["quota"]=[{"metadata":{"namespace":"k8sagentsystem"}}]
    if failure=="expired":clock[0]+=timedelta(seconds=900)
    await advance(workflow)
    task,run,order=await task_state(workflow)
    if failure:
        assert order.status==WorkOrderStatus.ESCALATED
        assert api.writes==(2 if failure=="lost_response" else 1)
        await advance(workflow,120)
        assert api.writes==(2 if failure=="lost_response" else 1)
    else:
        assert task.status=="ROLLBACK_OBSERVING",task.result
        assert api.target["spec"]["replicas"]==2 and api.writes==2
        health["bad"]=False
        for _ in range(15):await advance(workflow)
        task,run,order=await task_state(workflow)
        assert order.status==WorkOrderStatus.ROLLED_BACK and run.active
        assert task.result["business_health"]=="healthy"
        assert task.compensation_attempts==1


async def test_manual_release_requires_fresh_observation_and_audit(workflow):
    sessions,ready,run_id,api,clock,health,*_=workflow
    health["missing"]=True
    for _ in range(22):await advance(workflow)
    client,prefix=ready[:2]
    summary=(await client.get(prefix+'/executions')).json()
    assert summary['items'][0]['verification']['status']=='ESCALATED'
    observed=await client.get(prefix+f'/executions/{run_id}/recovery-observation')
    assert observed.status_code==200
    body={"request_id":str(uuid4()),"control_revision":summary['control_revision'],
          "expected_uid":observed.json()['uid'],"expected_resource_version":observed.json()['resource_version'],
          "reason":"Reviewed API audit and target state","evidence_reference":"test-audit://review/1"}
    wrong=await client.post(prefix+f'/executions/{run_id}/release',json={**body,"expected_resource_version":"wrong"})
    assert wrong.status_code==409
    response=await client.post(prefix+f'/executions/{run_id}/release',json=body)
    assert response.status_code==200,response.text
    assert (await client.post(prefix+f'/executions/{run_id}/release',json=body)).status_code==200
    task,run,order=await task_state(workflow)
    assert not run.active and order.status==WorkOrderStatus.ESCALATED
    async with sessions() as session:
        rows=(await session.scalars(select(ExecutionEvent).where(ExecutionEvent.action=='MANUAL_RELEASE'))).all()
        assert len(rows)==1 and rows[0].payload['evidence_reference']=='test-audit://review/1'


async def test_runtime_metrics_include_scoped_verification_queue(workflow):
    client=workflow[1][0]
    response=await client.get('/api/v1/runtime-metrics')
    assert response.status_code==200,response.text
    assert response.json()['gauges']['verification']['OBSERVING']['count']==1


async def test_queue_closes_task_when_order_already_escalated_after_deadline(workflow):
    sessions,_,run_id,_,clock,_,worker,_=workflow
    async with sessions.begin() as session:
        run=await session.get(ExecutionRun,run_id)
        order=await session.get(WorkOrder,run.work_order_id)
        order.status=WorkOrderStatus.ESCALATED
    clock[0]+=timedelta(seconds=1000)
    await worker.run_once()
    assert (await task_state(workflow))[0].status=='ESCALATED'
