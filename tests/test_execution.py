"""Execution lifecycle using real policy/approval checks and an explicit fake API."""
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from uuid import UUID, uuid4
import httpx
import pytest
from sqlalchemy import select
from app.agent_gateway.contracts import canonical_hash
from app.api.executions import Start
from app.approvals import service as approvals
from app.db.models import WorkOrder, CommandPlan, FaultContext, RootCauseEvent, ValidationRequest
from app.execution.config import ExecutionSettings
from app.execution.executor import ControlledExecutor
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.worker import ExecutionWorker
from app.models.enums import WorkOrderStatus, AutomationMode, ContextCompleteness
from app.operations.policy import operation_binding, load_policy
from app.policy.service import stored_plan_hash
from app.policy.schemas import CommandPlanDraft
from app.validation import service as validation
from app.validation.worker import ValidationWorker
from app.work_orders.service import WorkOrderService
from server.pr8_validator.kube import Rejected
from server.pr8_validator.validation import merge_patch
from server.pr10_executor.service import parse_request
from test_validation import validation_db
from test_pr7_security import security, authenticate
from test_approvals import ReviewedAdapter, Observer, request_approval, decision_body, application
from test_policy_validator import candidate
from test_cluster_validator import API


@pytest.fixture
async def execution_ready(validation_db,security,monkeypatch,request,tmp_path):
    ns, cluster = "k8sagentsystem", "test-cluster"
    config=replace(security,cluster=cluster,namespaces=(ns,))
    monkeypatch.setattr(approvals.SecuritySettings,"from_environment",classmethod(lambda cls:config))
    for key,value in {"CONTEXT_CLUSTER_ID":cluster,"CONTEXT_ALLOWED_NAMESPACES":ns,"VALIDATION_CLUSTER_ID":cluster,
        "VALIDATION_ALLOWED_NAMESPACES":ns,"EXECUTION_TEST_ENABLED":"true","EXECUTION_CLUSTER_ID":cluster,
        "EXECUTION_ALLOWED_NAMESPACES":ns,"EXECUTION_ALLOWED_TARGETS":"api"}.items():monkeypatch.setenv(key,value)
    monkeypatch.delenv("OPERATION_POLICY_FILE",raising=False)
    monkeypatch.delenv("APPROVAL_POLICY_FILE",raising=False)
    options=getattr(request,"param",False)
    restart=options.get("restart",False) if isinstance(options,dict) else options
    compensation=options.get("compensation",False) if isinstance(options,dict) else False
    if compensation:
        policy_file=tmp_path/'approval-policy.json'
        policy_file.write_text(json.dumps({"allow_restore_replicas":True, "allow_restore_resources":True}))
        monkeypatch.setenv("APPROVAL_POLICY_FILE",str(policy_file))
    if isinstance(options,dict) and options.get("operation_policy"):
        operation_file=tmp_path/'operation-policy.json'
        operation_file.write_text(json.dumps(options["operation_policy"]))
        monkeypatch.setenv("OPERATION_POLICY_FILE",str(operation_file))
    draft=CommandPlanDraft.model_validate_json(json.dumps(candidate(restart=restart).model_dump(mode="json")).replace("social-network",ns))
    now=datetime.now(UTC)
    target={"kind":"Deployment","name":"api","namespace":ns,"uid":"uid-1","resource_version":"123",
            "spec":{"replicas":2,"strategy":{"type":"RollingUpdate"},"paused":False}}
    if isinstance(options,dict) and options.get("target"):
        target=deepcopy(options["target"])
        draft=CommandPlanDraft.model_validate(options["draft"])
    from app.operations.templates import expected_diff
    facts={"collected_at":now.isoformat(),"enrolled":True,"hpa_enabled":False,"pdb_disruptions_allowed":1}
    async with validation_db.begin() as s:
        from app.security.models import LoginThrottle
        if not await s.get(LoginThrottle,"local"):
            s.add(LoginThrottle(id="local",failures=0))
        order=WorkOrder(id=uuid4(),status=WorkOrderStatus.PLAN_READY,automation_mode=AutomationMode.MANUAL_ONLY,
            control_mode="manual",control_revision=1,attempt_count=0,analysis_generation=1)
        s.add(order);await s.flush()
        context=FaultContext(work_order_id=order.id,version=1,completeness=ContextCompleteness.COMPLETE,
            collector_version="test",lease_generation=1,cluster=cluster,namespace=ns,workload_kind="Deployment",
            workload_name="api",workload_uid="uid-1",workload_resource_version="123",context_hash="c"*64,
            payload={"target":target,"policy_facts":facts},evidence=[{"id":"ev-1","status":"ok","source":"test",
            "operation":"target","duration_ms":1,"bytes":100}],errors=[],collected_at=now)
        plan=CommandPlan(id=uuid4(),work_order_id=order.id,version=2,run_id=uuid4(),candidate_index=0,
            analysis_generation=1,accepted=True,intent="change",payload={"candidate":draft.model_dump(mode="json"),
            "normalized":draft.command_spec.model_dump(mode="json"),"risk_level":draft.risk_level,
            "binding":{"work_order_id":str(order.id),"cluster":cluster,"analysis_generation":1,"attempt_count":0,"context_version":1,"context_hash":"c"*64},
            "snapshot":{"target":target,"policy_facts":facts},"expected_diff":expected_diff(draft.command_spec,target),
            "policy_version":"pr8-static-1","capability_version":"pr6-offline-v1","operation_binding":operation_binding(draft.command_spec,load_policy())})
        plan.plan_hash=stored_plan_hash(plan)
        s.add_all([context,plan,RootCauseEvent(work_order_id=order.id,source="test",external_event_id=uuid4().hex,schema_version="1.0",
            payload_hash="d"*64,payload={"scope":{"cluster":cluster,"namespace":ns}})])
        await s.flush()
        row=await validation.submit(s,order,plan.id,request_key=uuid4(),version=2,plan_hash=plan.plan_hash,revision=1,actor=config.user_id,reason="test execution")
        ready=(config,order.id,row.id,plan.plan_hash)
    worker=ValidationWorker(validation_db,sandbox=ReviewedAdapter(),dry_run=ReviewedAdapter())
    await worker.run_once()
    async with validation_db.begin() as s:
        await validation.start(s,await s.get(WorkOrder,ready[1]),await s.get(ValidationRequest,ready[2]),key=uuid4(),revision=1,reason="dry run")
    await worker.run_once()
    app=application(validation_db,ready,observer=Observer())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,ready,**({"compensation":compensation if isinstance(compensation,str) else "restore_pre_execution_replicas"} if compensation else {}))
        response=await client.post(prefix+f"/approvals/{item['id']}/approve",json=decision_body(item,2))
        assert response.status_code==200,response.text
        payload={"request_id":str(uuid4()),"control_revision":3,"approval_binding_hash":item["binding_hash"],"reason":"execute isolated target"}
        url=prefix+f"/approvals/{item['id']}/execute"
        yield client,prefix,url,payload,ready


class WriteAPI(API):
    def __init__(self,*,lost=False,conflict=False):
        super().__init__()
        self.target["metadata"].update(name="api",uid="uid-1")
        self.lost,self.conflict=lost,conflict
        self.writes=0
    def request(self,method,path,*,deadline,query,body):
        assert query=={"fieldValidation":"Strict"}
        self.writes+=1
        if self.conflict:raise Rejected("target_conflict")
        self.target=merge_patch(self.target,body)
        self.target["metadata"]["resourceVersion"]="124"
        if self.lost:raise Rejected("api_transport_unavailable",unavailable=True)
        return deepcopy(self.target)


async def queued(ready):
    client,prefix,url,payload,_=ready
    response=await client.post(url,json=payload)
    assert response.status_code==201,response.text
    return UUID(response.json()["id"])


async def expired(sessions,run_id):
    async with sessions.begin() as s:
        run=await s.get(ExecutionRun,run_id)
        run.lease_expires_at=await WorkOrderService(s)._database_now()-timedelta(seconds=1)


@pytest.mark.parametrize("execution_ready",[False,True],indirect=True)
async def test_execution_applies_once_and_stops_at_verifying(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    client,prefix,url,payload,_=execution_ready
    assert (await client.post(url,json=payload)).json()["id"]==str(run_id)
    assert (await client.post(url,json={**payload,"request_id":str(uuid4())})).status_code==409
    api=WriteAPI()
    executor=ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())
    worker=ExecutionWorker(validation_db,executor)
    assert await worker.run_once()
    assert not await worker.run_once()
    async with validation_db() as s:
        run=await s.get(ExecutionRun,run_id)
        assert run.status=="APPLIED" and run.active
        assert (await s.get(WorkOrder,run.work_order_id)).status==WorkOrderStatus.VERIFYING
        assert [e.action for e in (await s.scalars(select(ExecutionEvent).order_by(ExecutionEvent.sequence))).all()]==["QUEUED","PRECHECK","SUBMITTING","APPLIED"]
    assert api.writes==1
    await executor.execute(run_id,uuid4())
    assert api.writes==1
    data=(await client.get(prefix+"/executions")).json()
    assert not data["start_candidates"] and data["items"][0]["status"]=="APPLIED"


async def test_response_loss_recovers_without_repeating_patch(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    api=WriteAPI(lost=True)
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment()))
    await worker.run_once()
    async with validation_db() as s:assert (await s.get(ExecutionRun,run_id)).status=="UNKNOWN"
    await expired(validation_db,run_id)
    await worker.run_once()
    assert api.writes==1
    async with validation_db() as s:
        run=await s.get(ExecutionRun,run_id)
        assert run.status=="ESCALATED" and run.active
        assert (await s.get(WorkOrder,run.work_order_id)).status==WorkOrderStatus.ESCALATED


@pytest.mark.parametrize("case",["cancel","revoke","switch_off","drift","hpa","conflict"])
async def test_execution_refuses_changed_conditions(validation_db,execution_ready,monkeypatch,case):
    run_id=await queued(execution_ready)
    client,prefix,_,_,ready=execution_ready
    api=WriteAPI(conflict=case=="conflict")
    if case=="cancel":assert (await client.post(prefix+"/cancel",json={"reason":"cancel queued execution"})).status_code==200
    if case=="revoke":
        approval=(await client.get(prefix+"/approvals")).json()["items"][0]
        response=await client.post(prefix+f"/approvals/{approval['id']}/revoke",json=decision_body(approval,3))
        assert response.status_code==200,response.text
    if case=="switch_off":monkeypatch.setenv("EXECUTION_TEST_ENABLED","false")
    if case=="drift":api.target["metadata"]["resourceVersion"]="125"
    if case=="hpa":api.lists["hpa"]=[{"spec":{"scaleTargetRef":{"apiVersion":"apps/v1","kind":"Deployment","name":"api"}}}]
    await ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())).run_once()
    assert api.writes==(1 if case=="conflict" else 0)
    async with validation_db() as s:assert (await s.get(ExecutionRun,run_id)).status in {"REJECTED","CANCELED"}


async def test_old_fence_cannot_submit_after_takeover(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    class Paused:
        async def execute(self,id,token):self.token=token
    paused=Paused()
    worker=ExecutionWorker(validation_db,paused)
    await worker.run_once();old=paused.token
    await expired(validation_db,run_id)
    await worker.run_once()
    api=WriteAPI()
    executor=ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())
    assert await executor.execute(run_id,old)=="stale_fence"
    assert api.writes==0
    await executor.execute(run_id,paused.token)
    assert api.writes==1


def test_execution_wire_rejects_commands_and_missing_fences():
    for value in ({"execution_id":str(uuid4()),"command":"kubectl delete pods"},
                  {"execution_id":str(uuid4()),"lease_token":str(uuid4()),"binding":{}},
                  {"execution_id":"invalid","lease_token":str(uuid4())}):
        with pytest.raises(ValueError):parse_request(json.dumps(value).encode())


async def test_crash_after_api_success_is_not_retried(validation_db,execution_ready,monkeypatch):
    run_id=await queued(execution_ready)
    import app.execution.executor as module
    original=module.finish
    async def fail_commit(*args,**kwargs):raise RuntimeError("simulated result persistence failure")
    monkeypatch.setattr(module,"finish",fail_commit)
    api=WriteAPI()
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment()))
    await worker.run_once()
    async with validation_db() as s:assert (await s.get(ExecutionRun,run_id)).status=="SUBMITTING"
    monkeypatch.setattr(module,"finish",original)
    await expired(validation_db,run_id)
    await worker.run_once()
    assert api.writes==1
    async with validation_db() as s:assert (await s.get(ExecutionRun,run_id)).status=="ESCALATED"


async def test_automatic_execution_requires_approved_policy_mode(validation_db,execution_ready):
    client,prefix,_,_,ready=execution_ready
    async with validation_db.begin() as s:
        order=await s.get(WorkOrder,ready[1])
        # Test setup establishes a permitted automatic mode before its dispatch step.
        # Public control changes invalidate approval; they cannot be used to elevate an old grant.
        order.control_mode="automatic"
        order.automation_mode=AutomationMode.AUTO_VALIDATE
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,WriteAPI(),load_policy,ExecutionSettings.from_environment()))
    assert not await worker.run_once()
    async with validation_db.begin() as s:
        order=await s.get(WorkOrder,ready[1]);order.automation_mode=AutomationMode.APPROVAL_REQUIRED
    assert await worker.run_once()  # durable enqueue only
    assert await worker.run_once()  # executor applies
    async with validation_db() as s:
        assert (await s.get(WorkOrder,ready[1])).status==WorkOrderStatus.VERIFYING


async def test_cancel_after_apply_keeps_effect_and_escalates(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    api=WriteAPI()
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment()))
    await worker.run_once()
    client,prefix,*_=execution_ready
    response=await client.post(prefix+'/cancel',json={'reason':'stop after application'})
    assert response.status_code==200,response.text
    await worker.run_once()
    async with validation_db() as s:
        run=await s.get(ExecutionRun,run_id)
        assert run.status=="ESCALATED" and run.active
        assert (await s.get(WorkOrder,run.work_order_id)).status==WorkOrderStatus.ESCALATED
    assert api.target['spec']['replicas']==3 and api.writes==1
