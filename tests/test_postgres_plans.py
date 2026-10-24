"""Real PostgreSQL: atomic result/plan import, fencing, history and immutability."""
import asyncio
from datetime import timedelta
from uuid import uuid4

from alembic import command
import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.agent_gateway.contracts import AnalysisResult, AnalysisState
from app.agent_gateway.dispatch import AnalysisDispatcher
from app.api.work_orders import detail_response
from app.db.models import AgentAnalysisRequest, CommandPlan
from app.main import create_app
from app.models.enums import WorkOrderStatus, AnalysisRequestStatus
from app.policy.parser import parse_command
from app.work_orders.reanalysis import request_reanalysis
from app.work_orders.service import WorkOrderService
from app.work_orders.session_view import load_work_order_session
from test_postgres_dispatcher import database, seed_context, outbox, order, FakeGateway, DISPATCH, make_snapshot
from test_postgres_worker import database as migration_database
from test_postgres_context import context_event

pytestmark = pytest.mark.postgres


def draft(row, *, query=False, restart=False):
    target = row.input_payload["context_snapshot"]["target"]
    ns, name = target["namespace"], target["name"]
    replicas = target["spec"]["replicas"]
    command = f"kubectl get deployment/{name} -n {ns}" if query else (
        f"kubectl rollout restart deployment/{name} -n {ns}" if restart else f"kubectl scale deployment/{name} --replicas {replicas + 1} -n {ns}")
    return dict(intent="query" if query else "change", display_command=command,
        command_spec=parse_command(command).model_dump(), evidence_refs=["ev-1"],
        preconditions=[] if query else [dict(kind="Deployment", name=name, uid=target["uid"], resource_version=target["resource_version"], replicas=replicas)],
        expected_change=None if query else "roll pods" if restart else f"replicas {replicas} -> {replicas + 1}",
        rollback=None if query or restart else dict(description="restore replicas", command_spec=parse_command(f"kubectl scale deployment/{name} --replicas {replicas} -n {ns}").model_dump()),
        failure_action=None if query else "escalate_manual" if restart else "restore_replicas",
        verification=[] if query else [dict(metric="deployment_available_replicas", operator=">=", threshold=replicas if restart else replicas + 1, window_seconds=300)])


async def setup(database, monkeypatch):
    monkeypatch.setenv("CONTEXT_CLUSTER_ID", "cluster-test")
    monkeypatch.setenv("CONTEXT_ALLOWED_NAMESPACES", "social-network")
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="pr6-test", settings=DISPATCH, gateway=gateway)
    await dispatcher.dispatch_once()
    async with database[0].begin() as session:
        await session.execute(update(AgentAnalysisRequest).values(next_attempt_at=func.clock_timestamp() - timedelta(days=1)))
    return order_id, gateway, dispatcher, await outbox(database)


def snapshot(row, candidates, *, simulated=False):
    return make_snapshot(row, state=AnalysisState.SUCCEEDED, result=AnalysisResult(
        schema_version="2.0", output_version=1, diagnosis={"summary": "test diagnosis", "simulated": simulated},
        command_drafts=[], plan_candidates=candidates))


async def test_atomic_plan_import_versions_api_session_and_no_execution(database, monkeypatch):
    order_id, gateway, dispatcher, row = await setup(database, monkeypatch)
    gateway.snapshot = snapshot(row, [draft(row), draft(row, restart=True)])
    # Independent reconcilers race to import the same result.
    other = AnalysisDispatcher(database[0], owner="pr6-other", settings=DISPATCH, gateway=gateway)
    await asyncio.gather(dispatcher.reconcile_once(), other.reconcile_once())
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.PLAN_READY
    assert len(stored.command_plans) == 2
    assert [p.version for p in stored.command_plans] == [1, 2]
    assert all(p.accepted and not p.payload["execution_enabled"] for p in stored.command_plans)
    assert all(p.payload["route"] == "UNAVAILABLE" for p in stored.command_plans)
    assert detail_response(stored).command_plans[0]["current"]
    app = create_app()
    app.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/work-orders/{order_id}")
    assert response.status_code == 200
    assert len(response.json()["command_plans"]) == 2
    async with database[0]() as session:
        view = await load_work_order_session(session, order_id, gateway)
    assert len(view["command_plans"]) == 2
    original = [p.plan_hash for p in stored.command_plans]
    async with database[0]() as session:
        await request_reanalysis(session, order_id)
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.CONTEXT_READY
    assert all(not p["current"] for p in detail_response(stored).command_plans)
    await dispatcher.dispatch_once()
    async with database[0].begin() as session:
        await session.execute(update(AgentAnalysisRequest).values(next_attempt_at=func.clock_timestamp() - timedelta(days=1)))
    async with database[0]() as session:
        second = await session.scalar(select(AgentAnalysisRequest).order_by(AgentAnalysisRequest.analysis_generation.desc()).limit(1))
    gateway.snapshot = snapshot(second, [draft(second)])
    await dispatcher.reconcile_once()
    stored = await order(database, order_id)
    assert [p.version for p in stored.command_plans] == [1, 2, 3]
    assert [p.plan_hash for p in stored.command_plans[:2]] == original
    assert stored.command_plans[2].plan_hash not in original  # New Run/input binding.
    assert await dispatcher.reconcile_once() is False


@pytest.mark.parametrize("mode,reason", [
    ("missing_identity", "target_uid_mismatch"),
    ("injection", "parse_shell_metacharacter"),
    ("unknown_evidence", "evidence_missing_or_unknown"),
    ("malformed", "candidate_schema_invalid"),
    ("simulated", "simulated_or_unidentified_analysis"),
])
async def test_rejected_plan_preserves_diagnosis_and_reasons(database, monkeypatch, mode, reason):
    order_id, gateway, dispatcher, row = await setup(database, monkeypatch)
    candidate = draft(row)
    if mode == "missing_identity":
        candidate["preconditions"][0].pop("uid")
    elif mode == "injection":
        candidate["display_command"] += "; echo injected"
    elif mode == "unknown_evidence":
        candidate["evidence_refs"] = ["forged"]
    elif mode == "malformed":
        candidate["route"] = "arbitrary-host"
    gateway.snapshot = snapshot(row, [candidate], simulated=mode == "simulated")
    await dispatcher.reconcile_once()
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSED
    assert len(stored.command_plans) == 1
    assert not stored.command_plans[0].accepted
    assert reason in stored.command_plans[0].payload["reasons"]
    assert (await outbox(database)).result["diagnosis"]["summary"] == "test diagnosis"


async def test_query_plan_never_enters_change_workflow(database, monkeypatch):
    order_id, gateway, dispatcher, row = await setup(database, monkeypatch)
    gateway.snapshot = snapshot(row, [draft(row, query=True)])
    await dispatcher.reconcile_once()
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSED
    assert stored.command_plans[0].accepted
    assert stored.command_plans[0].intent == "query"


async def test_cancel_wins_over_late_candidate_and_plans_are_immutable(database, monkeypatch):
    order_id, gateway, dispatcher, row = await setup(database, monkeypatch)
    gateway.snapshot = snapshot(row, [draft(row)])
    claim = await dispatcher._claim(AnalysisRequestStatus.SUBMITTED)
    async with database[0]() as session:
        await WorkOrderService(session).cancel(order_id, "tester")
    await dispatcher._import_result(claim, gateway.snapshot)
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.CANCELED and not stored.command_plans


async def test_database_rejects_plan_mutation(database, monkeypatch):
    _, gateway, dispatcher, row = await setup(database, monkeypatch)
    gateway.snapshot = snapshot(row, [draft(row)])
    await dispatcher.reconcile_once()
    for sql in ("UPDATE command_plans SET accepted = false", "DELETE FROM command_plans"):
        with pytest.raises(DBAPIError, match="immutable"):
            async with database[1].begin() as connection:
                await connection.execute(text(sql))


@pytest.mark.parametrize("field", ["session", "work_order_id", "attempt_count"])
async def test_foreign_session_or_processing_binding_cannot_import_a_plan(database, monkeypatch, field):
    order_id, gateway, dispatcher, row = await setup(database, monkeypatch)
    result = snapshot(row, [draft(row)])
    if field == "session":
        result = result.model_copy(update={"session_id": uuid4()})
    else:
        value = uuid4() if field == "work_order_id" else row.attempt_count + 1
        result = result.model_copy(update={"binding": result.binding.model_copy(update={field: value})})
    gateway.snapshot = result
    await dispatcher.reconcile_once()
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.FAILED and not stored.command_plans
    assert (await outbox(database)).last_error_code == "binding_mismatch"


@pytest.mark.parametrize("migration_database", ["20261021_0007", "20261023_0008"], indirect=True)
async def test_pr5_data_survives_pr6_migration(migration_database):
    sessions, engine, _, config = migration_database
    # Seed with the previous schema, not the latest ORM with new PR6A columns.
    original_id = uuid4()
    async with engine.begin() as connection:
        await connection.execute(text("INSERT INTO work_orders (id,status,automation_mode) VALUES (:id,'QUEUED','auto_triage')"), {"id": original_id})
    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.check(config)
    async with engine.begin() as connection:
        await connection.run_sync(migrate)
    async with sessions() as session:
        stored = await WorkOrderService(session).get_work_order(original_id)
    assert stored.status == WorkOrderStatus.QUEUED and stored.command_plans == []
    assert stored.control_mode == "automatic" and stored.control_revision == 1
