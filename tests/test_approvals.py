"""Exact approvals with trusted local identity and explicit validation test doubles."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4
import asyncio
import httpx
import pytest
from sqlalchemy import select, update

from app.approvals.models import ApprovalRequest, ApprovalState, ApprovalEvent
from app.approvals.schemas import Submit, Decision
from app.approvals import service
from app.approvals.reconciler import ApprovalReconciler
from app.approvals.observer import ObservationUnavailable
from app.db.models import CommandPlan, WorkOrder, RootCauseEvent, ValidationRequest, ValidationReport
from app.models.enums import WorkOrderStatus
from app.policy.service import stored_plan_hash
from app.validation.service import submit as validate, start
from app.validation.worker import ValidationWorker
from app.validation.remote import IDENTITIES, SANDBOX_IMAGE
from app.main import create_app
from app.core.config import Settings
from test_validation import validation_db, prepared, PassingAdapter
from test_pr7_security import security, authenticate


class ReviewedAdapter(PassingAdapter):
    async def validate(self,request):
        result = await super().validate(request)
        result.capability_version, result.tool_version = IDENTITIES[request.stage][1:]
        if request.stage == "sandbox":
            result.image_digest = SANDBOX_IMAGE
            result.evidence["cleanup_confirmed"] = True
        return result


class Observer:
    def __init__(self, *, uid="uid-1", version="123", unavailable=False, seconds=0):
        self.uid,self.version,self.unavailable,self.seconds = uid,version,unavailable,seconds
        self.calls = 0

    async def observe(self,binding):
        self.calls += 1
        if self.unavailable:
            raise ObservationUnavailable()
        return {"uid":self.uid,"resource_version":self.version,
            "started_at":(datetime.now(UTC)-timedelta(seconds=self.seconds)).isoformat()}


@pytest.fixture
async def approval_ready(validation_db, prepared, security, monkeypatch):
    config = replace(security,cluster="test-cluster",namespaces=("social-network",))
    monkeypatch.setattr(service.SecuritySettings,"from_environment",classmethod(lambda cls: config))
    monkeypatch.delenv("APPROVAL_POLICY_FILE",raising=False)
    async with validation_db.begin() as session:
        from app.security.models import LoginThrottle
        if not await session.get(LoginThrottle,"local"):
            session.add(LoginThrottle(id="local",failures=0))
        original = await session.get(CommandPlan,prepared[1])
        plan = CommandPlan(id=uuid4(),work_order_id=original.work_order_id,version=2,run_id=uuid4(),candidate_index=0,
            analysis_generation=original.analysis_generation,accepted=True,intent="change",
            payload={**original.payload,"risk_level":"medium"})
        plan.plan_hash = stored_plan_hash(plan)
        plan_hash = plan.plan_hash
        session.add(plan)
        plan_id = plan.id
        session.add(RootCauseEvent(work_order_id=prepared[0],source="test",external_event_id=uuid4().hex,
            schema_version="1.0",payload_hash="d"*64,payload={"scope":{"cluster":"test-cluster","namespace":"social-network"}}))
    async with validation_db.begin() as session:
        order = await session.get(WorkOrder,prepared[0])
        row = await validate(session,order,plan_id,request_key=uuid4(),version=2,plan_hash=plan_hash,
            revision=1,actor="local-owner",reason="test exact approvals")
        validation_id = row.id
    worker = ValidationWorker(validation_db,sandbox=ReviewedAdapter(),dry_run=ReviewedAdapter())
    await worker.run_once()
    async with validation_db.begin() as session:
        await start(session,await session.get(WorkOrder,prepared[0]),await session.get(ValidationRequest,validation_id),
            key=uuid4(),revision=1,reason="test dry-run")
    await worker.run_once()
    return config,prepared[0],validation_id,plan_hash


def application(sessions, ready, *, config=None, observer=None):
    app = create_app(Settings(environment="test"),security=config or ready[0])
    app.state.session_factory = sessions
    app.state.approval_observer = observer or Observer()
    return app


async def request_approval(client,ready,**changes):
    prefix = f"/api/v1/work-orders/{ready[1]}"
    data = (await client.get(prefix+"/approvals")).json()
    candidate = data["request_candidates"][0]
    body = {k:candidate[k] for k in ("plan_version","plan_hash","sandbox_report_id","dry_run_report_id")}
    body.update(request_id=str(uuid4()),control_revision=data["control_revision"],reason="review exact plan",**changes)
    response = await client.post(prefix+f"/validations/{ready[2]}/approvals",json=body)
    assert response.status_code == 201,response.text
    return prefix,response.json(),body


def decision_body(item,revision,**changes):
    b=item["binding"]["validation_binding"]
    return {"request_id":str(uuid4()),"control_revision":revision,"reason":"reviewed exact authorization",
        "approval_binding_hash":item["binding_hash"],"plan_version":b["plan_version"],"plan_hash":b["plan_hash"],**changes}


async def test_approve_revoke_replay_and_no_execution(validation_db,approval_ready):
    app=application(validation_db,approval_ready)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,submission=await request_approval(client,approval_ready)
        replay=await client.post(prefix+f"/validations/{approval_ready[2]}/approvals",json=submission)
        assert replay.status_code == 201 and replay.json()["id"]==item["id"]
        worker=ValidationWorker(validation_db)
        assert not await worker.run_once()  # pending approval must not expire PASSED validation
        body=decision_body(item,2)
        url=prefix+f"/approvals/{item['id']}/approve"
        approved=await client.post(url,json=body)
        assert approved.status_code==200,approved.text
        assert approved.json()["effective_state"]=="APPROVED" and not approved.json()["execution_enabled"]
        assert app.state.approval_observer.calls==1
        assert (await client.post(url,json=body)).json()["effective_state"]=="APPROVED"
        assert app.state.approval_observer.calls==1
        assert (await client.post(url,json={**body,"reason":"changed"})).status_code==409
        revoke=await client.post(prefix+f"/approvals/{item['id']}/revoke",json=decision_body(item,3))
        assert revoke.status_code==200 and revoke.json()["effective_state"]=="REVOKED",revoke.text
        assert (await client.post(url,json=body)).json()["effective_state"]=="REVOKED"
        await client.get(prefix+"/approvals")
    async with validation_db() as session:
        assert (await session.get(WorkOrder,approval_ready[1])).status==WorkOrderStatus.PLAN_READY
        assert (await session.get(ValidationRequest,approval_ready[2])).status=="WITHDRAWN"
        assert len((await session.scalars(select(ApprovalEvent))).all())==3


@pytest.mark.parametrize("action",["reject","withdraw"])
async def test_negative_decision_requires_new_validation(validation_db,approval_ready,action):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(validation_db,approval_ready)),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
        response=await client.post(prefix+f"/approvals/{item['id']}/{action}",json=decision_body(item,2))
        assert response.status_code==200,response.text
        assert response.json()["effective_state"]=={"reject":"REJECTED","withdraw":"WITHDRAWN"}[action]
        assert not await ApprovalReconciler(validation_db).run_once()


@pytest.mark.parametrize("observer,code",[(Observer(version="124"),"target_drift"),(Observer(uid="new"),"target_drift"),
    (Observer(unavailable=True),"target_observation_unavailable"),(Observer(seconds=31),"target_observation_expired")])
async def test_observation_gates_approval(validation_db,approval_ready,observer,code):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application(validation_db,approval_ready,observer=observer)),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
        response=await client.post(prefix+f"/approvals/{item['id']}/approve",json=decision_body(item,2))
        assert response.status_code==(503 if observer.unavailable else 409),response.text
        assert response.json()["detail"]==code
        data=(await client.get(prefix+"/approvals")).json()["items"][0]
        assert data["effective_state"]==("INVALIDATED" if code=="target_drift" else "PENDING")


@pytest.mark.parametrize("change",["cancel","control","withdraw_validation","expiry","policy","identity"])
async def test_lifecycle_invalidation(validation_db,approval_ready,change,monkeypatch,tmp_path):
    app=application(validation_db,approval_ready)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
        if change=="identity":
            response=await client.post(prefix+f"/approvals/{item['id']}/approve",json=decision_body(item,2))
            assert response.status_code==200,response.text
            config=replace(approval_ready[0],roles=("viewer","operator"))
            monkeypatch.setattr(service.SecuritySettings,"from_environment",classmethod(lambda cls:config))
        elif change=="cancel":
            assert (await client.post(prefix+"/cancel",json={"reason":"cancel"})).status_code==200
        elif change=="control":
            response=await client.post(prefix+"/control",json={"reason":"takeover","automation_mode":"approval_required","control_mode":"manual","control_revision":2})
            assert response.status_code==200,response.text
        elif change=="withdraw_validation":
            response=await client.post(prefix+f"/validations/{approval_ready[2]}/withdraw",json={"request_id":str(uuid4()),"control_revision":2,"reason":"refresh"})
            assert response.status_code==200,response.text
        elif change=="expiry":
            async def future_now(self):
                return datetime.now(UTC)+timedelta(minutes=16)
            monkeypatch.setattr(service.WorkOrderService,"_database_now",future_now)
        elif change=="policy":
            policy=tmp_path/"policy.json"
            policy.write_text('{"policy_version":"changed"}',encoding="utf-8")
            monkeypatch.setenv("APPROVAL_POLICY_FILE",str(policy))
        await ApprovalReconciler(validation_db).run_once()
    async with validation_db() as session:
        state=await session.get(ApprovalState,__import__('uuid').UUID(item["id"]))
        assert state.state not in service.OPEN
        assert state.closed_at is not None
        order=await session.get(WorkOrder,approval_ready[1])
        assert order.status==(WorkOrderStatus.CANCELED if change=="cancel" else WorkOrderStatus.PLAN_READY)


@pytest.mark.parametrize("roles,expected",[(('operator',),403),(('admin',),403),(('approver',),200)])
async def test_roles_csrf_scope_and_restart(validation_db,approval_ready,roles,expected):
    app=application(validation_db,approval_ready)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
    config=replace(approval_ready[0],roles=roles)
    app=application(validation_db,approval_ready,config=config)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        assert (await client.get(prefix+"/approvals")).status_code==401
        await authenticate(client)
        assert (await client.get(prefix+"/approvals")).status_code==(200 if "approver" in roles else 403)
        body=decision_body(item,2)
        assert (await client.post(prefix+f"/approvals/{item['id']}/approve",json=body,headers={"X-CSRF-Token":"wrong"})).status_code==403
        response=await client.post(prefix+f"/approvals/{item['id']}/approve",json=body)
        assert response.status_code==expected,response.text


async def test_automatic_request_is_once_and_does_not_execute(validation_db,approval_ready):
    async with validation_db.begin() as session:
        order=await session.get(WorkOrder,approval_ready[1])
        order.automation_mode="approval_required"
        order.control_mode="automatic"
    reconciler=ApprovalReconciler(validation_db)
    assert await reconciler.run_once()
    assert not await reconciler.run_once()
    async with validation_db() as session:
        assert len((await session.scalars(select(ApprovalRequest))).all())==1
        assert (await session.get(WorkOrder,approval_ready[1])).status==WorkOrderStatus.PENDING_APPROVAL


async def test_unreviewed_reports_and_compensation_are_rejected(validation_db,approval_ready):
    app=application(validation_db,approval_ready)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix=f"/api/v1/work-orders/{approval_ready[1]}"
        c=(await client.get(prefix+"/approvals")).json()["request_candidates"][0]
        body={k:c[k] for k in ("plan_version","plan_hash","sandbox_report_id","dry_run_report_id")}
        body.update(request_id=str(uuid4()),control_revision=1,reason="reject expanded authorization")
        url=prefix+f"/validations/{approval_ready[2]}/approvals"
        for changes in ({"sandbox_report_id":str(uuid4())},{"compensation":"restore_pre_execution_replicas"},
                        {"plan_hash":"0"*64},{"expires_at":datetime.now().isoformat()}, {"reason":" "}, {"control_revision":True}):
            assert (await client.post(url,json={**body,**changes})).status_code in {409,422}
