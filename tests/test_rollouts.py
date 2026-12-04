"""Batch gates use persisted ledgers; external approval checks are explicit substitutes here."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
import pytest
from sqlalchemy import select
from app.api.rollouts import Create, Control
from app.approvals.models import ApprovalRequest, ApprovalState
from app.db.models import WorkOrder, CommandPlan, ValidationRequest, RootCauseEvent
from app.execution.models import ExecutionRun
from app.models.enums import WorkOrderStatus, AutomationMode
from app.rollouts.models import Rollout, RolloutMember
from app.rollouts import service
from app.verification.models import VerificationRun
from app.work_orders.service import WorkOrderStateError
from test_validation import validation_db

ACTOR = {"id": "test-operator", "kind": "human", "development": False, "roles": ["operator"],
    "cluster": "test", "namespaces": ["test"]}


async def seed(sessions, count=3, *, batch_size=1, concurrency=1):
    ids, approvals = [], []
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        for i in range(count):
            order = WorkOrder(id=uuid4(), status=WorkOrderStatus.PENDING_APPROVAL, automation_mode=AutomationMode.MANUAL_ONLY)
            session.add(order); await session.flush()
            session.add(RootCauseEvent(work_order_id=order.id, source="test", external_event_id=uuid4().hex,
                schema_version="1", payload_hash="a"*64, payload={"scope": {"cluster": "test", "namespace": "test"}}))
            plan = CommandPlan(id=uuid4(), work_order_id=order.id, version=1, run_id=uuid4(), candidate_index=0,
                analysis_generation=1, accepted=True, intent="change", plan_hash="a"*64, payload={})
            session.add(plan); await session.flush()
            validation = ValidationRequest(id=uuid4(), request_key=uuid4(), work_order_id=order.id, plan_id=plan.id,
                binding={}, actor_id="test", reason="test", status="PASSED", stage="dry_run", human_requested=True,
                control_revision=1, start_key=uuid4(), expires_at=now + timedelta(hours=1))
            session.add(validation); await session.flush()
            approval = ApprovalRequest(id=uuid4(), request_key=uuid4(), work_order_id=order.id, plan_id=plan.id,
                validation_id=validation.id, binding={"validation_binding": {"cluster": "test", "command_spec": {
                    "namespace": "test", "resource_name": f"api-{i}"}, "snapshot": {"target": {"uid": f"uid-{i}"}}}},
                binding_hash="b"*64, requester=ACTOR, reason="test", input_hash="c"*64, expires_at=now + timedelta(hours=1))
            session.add(approval); await session.flush()
            session.add(ApprovalState(approval_id=approval.id, work_order_id=order.id, state="APPROVED", last_sequence=2))
            ids.append(order.id); approvals.append(approval)
    payload = Create(request_id=uuid4(), order_ids=ids, batch_size=batch_size, max_concurrent=concurrency, reason="test batch")
    return ids, approvals, payload


async def make_campaign(sessions, monkeypatch, **kwargs):
    ids, approvals, payload = await seed(sessions, **kwargs)
    async def evaluate(*args, **kwargs):
        return {"binding_valid": True, "effective_state": "APPROVED"}
    monkeypatch.setattr(service.approvals, "evaluate", evaluate)
    config = SimpleNamespace(permits=lambda _: True)
    async with sessions.begin() as s:
        rollout = await service.create(s, payload, ACTOR, settings=config)
        replay = await service.create(s, payload, ACTOR, settings=config)
        assert replay.id == rollout.id
    return ids, approvals, rollout.id


async def reserve(session, order_id, approval):
    order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id).with_for_update())
    member = await service.gate(session, order, approval)
    run = ExecutionRun(id=uuid4(), request_key=uuid4(), work_order_id=order_id, approval_id=approval.id,
        binding={}, input_hash="d"*64, cluster="test", namespace="test",
        target_name=approval.binding["validation_binding"]["command_spec"]["resource_name"],
        target_uid=approval.binding["validation_binding"]["snapshot"]["target"]["uid"], status="QUEUED", active=True)
    session.add(run); await session.flush()
    member.execution_id = run.id
    order.status = WorkOrderStatus.EXECUTING
    return run.id


async def healthy(sessions, order_id):
    now = datetime.now(UTC)
    async with sessions.begin() as s:
        member = await s.get(RolloutMember, order_id)
        run = await s.get(ExecutionRun, member.execution_id)
        run.status, run.active = "APPLIED", False
        (await s.get(WorkOrder, order_id)).status = WorkOrderStatus.RESOLVED
        s.add(VerificationRun(execution_id=run.id, binding={}, status="COMPLETE", next_sample_at=now,
            started_at=now, deadline=now, result={"business_health": "healthy"}))


async def test_batch_waits_for_business_health_and_survives_new_sessions(validation_db, monkeypatch):
    ids, approvals, rid = await make_campaign(validation_db, monkeypatch)
    async with validation_db.begin() as s:
        with pytest.raises(WorkOrderStateError, match="previous_batch"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), approvals[1])
        await reserve(s, ids[0], approvals[0])
    # APPLIED / releasing a mutex alone cannot advance a batch.
    async with validation_db.begin() as s:
        run = await s.scalar(select(ExecutionRun).where(ExecutionRun.work_order_id == ids[0]))
        run.status, run.active = "APPLIED", False
        with pytest.raises(WorkOrderStateError, match="previous_batch"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), approvals[1])
    await healthy(validation_db, ids[0])
    async with validation_db.begin() as s:
        await reserve(s, ids[1], approvals[1])
        view = await service.view(s, await s.get(Rollout, rid))
        assert view["items"][0]["healthy"] and view["items"][1]["execution_id"]


async def test_concurrency_pause_revision_and_target_drift(validation_db, monkeypatch):
    ids, approvals, rid = await make_campaign(validation_db, monkeypatch, batch_size=3)
    async with validation_db.begin() as s:
        await reserve(s, ids[0], approvals[0])
        with pytest.raises(WorkOrderStateError, match="concurrency"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), approvals[1])
        rollout = await s.get(Rollout, rid)
        await service.control(s, rollout, Control(revision=1, action="pause", reason="operator pause"), ACTOR)
    await healthy(validation_db, ids[0])
    async with validation_db.begin() as s:
        with pytest.raises(WorkOrderStateError, match="paused"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), approvals[1])
        rollout = await s.get(Rollout, rid)
        with pytest.raises(WorkOrderStateError, match="revision"):
            await service.control(s, rollout, Control(revision=1, action="resume", reason="stale"), ACTOR)
        await service.control(s, rollout, Control(revision=2, action="resume", reason="resume"), ACTOR)
        changed = SimpleNamespace(binding=deepcopy(approvals[1].binding))
        changed.binding["validation_binding"]["snapshot"]["target"]["uid"] = "replacement"
        with pytest.raises(WorkOrderStateError, match="target_changed"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), changed)


@pytest.mark.parametrize("status", ["UNKNOWN", "REJECTED", "CANCELED", "ESCALATED"])
async def test_failed_member_blocks_entire_campaign(validation_db, monkeypatch, status):
    ids, approvals, rid = await make_campaign(validation_db, monkeypatch, batch_size=3, concurrency=2)
    async with validation_db.begin() as s:
        run_id = await reserve(s, ids[0], approvals[0])
        (await s.get(ExecutionRun, run_id)).status = status
        await s.flush()
        with pytest.raises(WorkOrderStateError, match="member_failed"):
            await service.gate(s, await s.get(WorkOrder, ids[1]), approvals[1])
        assert (await service.view(s, await s.get(Rollout, rid)))["status"] == "BLOCKED"


async def test_same_order_cannot_belong_to_two_campaigns(validation_db, monkeypatch):
    ids, _, _ = await make_campaign(validation_db, monkeypatch)
    async with validation_db.begin() as s:
        with pytest.raises(WorkOrderStateError, match="already_assigned"):
            await service.create(s, Create(request_id=uuid4(), order_ids=ids, reason="duplicate"), ACTOR)


async def test_campaign_hides_other_member_if_its_order_scope_changes(validation_db, monkeypatch):
    from fastapi import HTTPException
    from app.api.rollouts import accessible
    from app.security.identity import Principal, current_principal
    ids, _, _ = await make_campaign(validation_db, monkeypatch)
    principal = Principal("viewer", "human", ("viewer",), "test", ("test",))
    token = current_principal.set(principal)
    try:
        async with validation_db.begin() as s:
            assert await accessible(s, ids[0], principal)
            s.add(RootCauseEvent(work_order_id=ids[1], source="test", external_event_id=uuid4().hex,
                schema_version="1", payload_hash="a"*64, payload={"scope":{"cluster":"test","namespace":"other"}}))
            await s.flush()
            with pytest.raises(HTTPException) as error:
                await accessible(s, ids[0], principal)
            assert error.value.status_code == 404
    finally:
        current_principal.reset(token)
