"""Control-plane tests use explicit adapters; none prove real sandbox/cluster safety."""
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4
import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.db.base import Base
from app.db.models import CommandPlan, FaultContext, WorkOrder, ValidationRequest, ValidationReport
from app.main import create_app
from app.models.enums import WorkOrderStatus, AutomationMode, ContextCompleteness
from app.validation.contracts import StageResult, SANDBOX_CHECKS, DRY_RUN_CHECKS
from app.validation.service import submit, start, withdraw, view
from app.validation.worker import ValidationWorker
from app.work_orders.service import WorkOrderStateError, WorkOrderService
from app.work_orders.reanalysis import request_reanalysis
from app.work_orders.interaction import set_control, refresh_context
from test_policy_validator import candidate
from app.agent_gateway.contracts import canonical_hash
from app.operations.policy import operation_binding, load_policy


@pytest.fixture
async def validation_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def prepared(validation_db, monkeypatch):
    monkeypatch.setenv("CONTEXT_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("AUTH_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "true")
    monkeypatch.setenv("CONTEXT_ALLOWED_NAMESPACES", "social-network")
    monkeypatch.setenv("VALIDATION_ALLOWED_NAMESPACES", "social-network")
    monkeypatch.setenv("VALIDATION_CLUSTER_ID", "test-cluster")
    now = datetime.now(UTC)
    target = {"kind":"Deployment", "name":"api", "namespace":"social-network", "uid":"uid-1",
        "resource_version":"123", "spec":{"replicas":2,"strategy":{"type":"RollingUpdate"},"paused":False}}
    safety = {"collected_at":now.isoformat(), "hpa_enabled":False, "enrolled":True,"pdb_disruptions_allowed":1}
    context_hash = canonical_hash({"target":target,"policy_facts":safety,"evidence":[{"id":"ev-1","status":"ok"}]})
    async with validation_db.begin() as session:
        order = WorkOrder(id=uuid4(), status=WorkOrderStatus.PLAN_READY, automation_mode=AutomationMode.MANUAL_ONLY,
            control_mode="manual", control_revision=1, attempt_count=0, analysis_generation=1)
        session.add(order)
        await session.flush()
        context = FaultContext(work_order_id=order.id, version=1, completeness=ContextCompleteness.COMPLETE,
            collector_version="test", lease_generation=1, cluster="test-cluster", namespace="social-network",
            workload_kind="Deployment", workload_name="api", workload_uid="uid-1", workload_resource_version="123",
            context_hash=context_hash, payload={"target":target,"policy_facts":safety},
            evidence=[{"id":"ev-1","status":"ok"}], errors=[], collected_at=now)
        plan = CommandPlan(id=uuid4(), work_order_id=order.id, version=1, run_id=uuid4(), candidate_index=0,
            analysis_generation=1, accepted=True, intent="change", plan_hash="a"*64,
            payload={"candidate":candidate().model_dump(mode="json"),"normalized":candidate().command_spec.model_dump(mode="json"),
                "binding":{"work_order_id":str(order.id), "cluster":"test-cluster","analysis_generation":1,
                    "attempt_count":0,"context_version":1,"context_hash":context_hash},
                "snapshot":{"target":target,"policy_facts":safety},"expected_diff":{"spec.replicas":{"before":2,"after":3}},
                "policy_version":"pr8-static-1","capability_version":"pr6-offline-v1",
                "operation_binding":operation_binding(candidate().command_spec, load_policy())})
        session.add_all([context, plan])
        await session.flush()
    return order.id, plan.id


async def enqueue(sessions, prepared, *, key=None, revision=1):
    async with sessions.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
        row = await submit(session, order, prepared[1], request_key=key or uuid4(), version=1,
            plan_hash="a"*64, revision=revision, actor="test-operator", reason="validate candidate")
        return row.id


async def stored(sessions, job_id):
    async with sessions() as session:
        return await session.get(ValidationRequest, job_id)


class PassingAdapter:
    async def validate(self, request):
        return StageResult(validation_id=request.validation_id, attempt=request.attempt, stage=request.stage,
            binding_hash=request.binding["binding_hash"], outcome="passed", capability_version="TEST-ONLY",
            tool_version="test-tool", image_digest="sha256:"+"1"*64,
            checks={key:True for key in (SANDBOX_CHECKS if request.stage == "sandbox" else DRY_RUN_CHECKS)})


async def test_unconfigured_blocks_without_business_success(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    assert await ValidationWorker(validation_db).run_once()
    row = await stored(validation_db, job_id)
    assert row.status == "BLOCKED" and row.error_code == "sandbox_not_configured"
    async with validation_db() as session:
        assert (await session.get(WorkOrder, prepared[0])).status == WorkOrderStatus.PLAN_READY
        report = await session.scalar(select(ValidationReport))
        assert report.outcome == "unavailable"
    assert not await ValidationWorker(validation_db).run_once()


async def test_manual_stages_and_idempotent_submission(validation_db, prepared):
    key = uuid4()
    job_id = await enqueue(validation_db, prepared, key=key)
    assert await enqueue(validation_db, prepared, key=key) == job_id
    with pytest.raises(WorkOrderStateError):
        await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db, sandbox=PassingAdapter(), dry_run=PassingAdapter())
    assert await worker.run_once()
    assert (await stored(validation_db, job_id)).status == "WAITING_DRY_RUN"
    assert not await worker.run_once()
    start_key = uuid4()
    for _ in range(2):
        async with validation_db.begin() as session:
            order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
            row = await session.get(ValidationRequest, job_id)
            await start(session, order, row, key=start_key, revision=1, reason="start dry-run")
    assert await worker.run_once()
    assert (await stored(validation_db, job_id)).status == "PASSED"
    async with validation_db() as session:
        assert (await session.get(WorkOrder, prepared[0])).status == WorkOrderStatus.DRY_RUN_PASSED
        records = await view(session, prepared[0])
        assert len(records[0]["reports"]) == 2


async def test_withdraw_fences_late_result_and_blocks_plan_replacement(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db, sandbox=PassingAdapter())
    request, token, order_id = await worker.claim()
    async with validation_db() as session:
        with pytest.raises(WorkOrderStateError, match="Withdraw"):
            await request_reanalysis(session, order_id)
    async with validation_db() as session:
        with pytest.raises(WorkOrderStateError, match="Withdraw"):
            await refresh_context(session, order_id, actor="operator", reason="refresh")
    async with validation_db.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(order_id)
        row = await session.get(ValidationRequest, job_id)
        await withdraw(session, order, row, revision=1, reason="replace plan")
    assert not await worker.finish(request, token, order_id, await PassingAdapter().validate(request))
    assert (await stored(validation_db, job_id)).status == "WITHDRAWN"
    assert await enqueue(validation_db, prepared, revision=2) != job_id


async def test_recovered_lease_rejects_previous_attempt(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db)
    first = await worker.claim()
    async with validation_db.begin() as session:
        now = await WorkOrderService(session)._database_now()
        await session.execute(update(ValidationRequest).where(ValidationRequest.id == job_id)
            .values(lease_expires_at=now-timedelta(seconds=1)))
    second = await worker.claim()
    assert second[0].attempt == 2 and second[1] != first[1]
    assert not await worker.finish(*first, await PassingAdapter().validate(first[0]))
    assert await worker.finish(*second, await PassingAdapter().validate(second[0]))


@pytest.mark.parametrize("fault", ["wrong_binding", "missing_checks", "oversize", "timeout", "exception"])
async def test_invalid_adapter_never_passes(validation_db, prepared, fault):
    job_id = await enqueue(validation_db, prepared)
    class BrokenAdapter:
        async def validate(self, request):
            result = await PassingAdapter().validate(request)
            if fault == "wrong_binding": result.binding_hash = "0"*64
            if fault == "missing_checks": result.checks = {}
            if fault == "oversize": result.evidence = {"output":"x"*70000}
            if fault == "exception": raise RuntimeError("secret exception must not be returned")
            if fault == "timeout": await asyncio.sleep(1)
            return result
    assert await ValidationWorker(validation_db, sandbox=BrokenAdapter(), timeout_seconds=.02, lease_seconds=1).run_once()
    row = await stored(validation_db, job_id)
    assert row.status == "FAILED"
    assert row.error_code == ("adapter_timeout" if fault == "timeout" else "adapter_invalid_or_failed")


async def test_takeover_stops_next_stage_then_resume_automatic(validation_db, prepared):
    async with validation_db.begin() as session:
        order = await session.get(WorkOrder, prepared[0])
        order.control_mode, order.automation_mode = "automatic", AutomationMode.AUTO_VALIDATE
    worker = ValidationWorker(validation_db, sandbox=PassingAdapter(), dry_run=PassingAdapter())
    assert await worker.schedule_once()
    claim = await worker.claim()
    async with validation_db() as session:
        await set_control(session, prepared[0], mode="auto_validate", control_mode="manual", revision=1, actor="operator", reason="take over")
    assert await worker.finish(*claim, await PassingAdapter().validate(claim[0]))
    assert not await worker.run_once()
    async with validation_db() as session:
        await set_control(session, prepared[0], mode="auto_validate", control_mode="automatic", revision=2, actor="operator", reason="resume")
    assert await worker.run_once()
    async with validation_db() as session:
        assert (await session.get(WorkOrder, prepared[0])).status == WorkOrderStatus.DRY_RUN_PASSED


async def test_multi_candidate_does_not_autoselect(validation_db, prepared):
    async with validation_db.begin() as session:
        order = await session.get(WorkOrder, prepared[0])
        order.control_mode, order.automation_mode = "automatic", AutomationMode.AUTO_VALIDATE
        original = await session.get(CommandPlan, prepared[1])
        session.add(CommandPlan(work_order_id=order.id, version=2, run_id=original.run_id, candidate_index=1,
            analysis_generation=1, accepted=True, intent="change", plan_hash="c"*64, payload=original.payload))
    assert not await ValidationWorker(validation_db).schedule_once()


async def test_expired_plan_never_enters_adapter(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    # Time is injected through the database clock, leaving immutable expiry untouched.
    worker = ValidationWorker(validation_db)
    row = await stored(validation_db, job_id)
    from unittest.mock import patch, AsyncMock
    with patch.object(WorkOrderService, "_database_now", AsyncMock(return_value=datetime.now(UTC)+timedelta(hours=1))):
        assert await worker.claim() is None
    assert (await stored(validation_db, job_id)).status == "EXPIRED"


async def test_cancel_invalidates_running_validation(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db)
    claim = await worker.claim()
    async with validation_db() as session:
        await WorkOrderService(session).cancel(prepared[0], "operator", "cancel")
    assert (await stored(validation_db, job_id)).status == "WITHDRAWN"
    assert not await worker.finish(*claim, await PassingAdapter().validate(claim[0]))


async def test_validation_api_submits_lists_and_checks_input(validation_db, prepared):
    app = create_app()
    app.state.session_factory = validation_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        prefix = f"/api/v1/work-orders/{prepared[0]}"
        payload = {"request_id":str(uuid4()), "plan_version":1,"plan_hash":"a"*64,"control_revision":1,"reason":"review"}
        response = await client.post(f"{prefix}/plans/{prepared[1]}/validate", json=payload)
        assert response.status_code == 202, response.text
        assert (await client.post(f"{prefix}/plans/{prepared[1]}/validate", json=payload)).json() == response.json()
        conflict = await client.post(f"{prefix}/plans/{prepared[1]}/validate", json={**payload,"plan_hash":"c"*64})
        assert conflict.status_code == 409
        assert len((await client.get(f"{prefix}/validations")).json()["items"]) == 1
        assert (await client.get(f"/api/v1/work-orders/{uuid4()}/validations")).status_code == 404


async def test_validation_does_not_inherit_diagnostic_namespace_scope(validation_db, prepared, monkeypatch):
    monkeypatch.setenv("VALIDATION_ALLOWED_NAMESPACES", "k8sagentsystem")
    with pytest.raises(WorkOrderStateError, match="outside the configured scope"):
        await enqueue(validation_db, prepared)


async def test_discussion_can_continue_after_sandbox_without_replacing_plan(validation_db, prepared):
    job_id = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db, sandbox=PassingAdapter())
    await worker.run_once()
    async with validation_db() as session:
        await request_reanalysis(session, prepared[0], task_type="discussion", run_id=uuid4(),
            supplementary_inputs=[{"role":"user","content":"Explain the existing report"}])
    async with validation_db() as session:
        order = await WorkOrderService(session).get_work_order(prepared[0])
        assert order.analysis_generation == 1 and order.status == WorkOrderStatus.SANDBOX_PASSED
        from app.policy.views import plan_responses
        assert plan_responses(order)[0]["current"]
    assert (await stored(validation_db, job_id)).status == "WAITING_DRY_RUN"


@pytest.mark.parametrize("restart", [False, True])
def test_equivalent_api_request_is_always_dry_run_and_version_bound(restart):
    from app.validation.operations import dry_run_request
    target = {"kind":"Deployment", "name":"api", "namespace":"social-network", "uid":"u", "resource_version":"1"}
    spec = candidate(restart=restart).command_spec
    now = datetime.now(UTC)
    request = dry_run_request(spec, target, restart_at=now)
    assert request["query"] == {"dryRun":"All", "fieldValidation":"Strict"}
    assert request["body"]["metadata"] == {"uid":"u", "resourceVersion":"1"}
    if restart:
        assert request["body"]["spec"] == {"template":{"metadata":{"annotations":{"kubectl.kubernetes.io/restartedAt":now.isoformat()}}}}
    else:
        assert request["body"]["spec"] == {"replicas":3}
    with pytest.raises(ValueError):
        dry_run_request(spec, {**target,"uid":None}, restart_at=now)
