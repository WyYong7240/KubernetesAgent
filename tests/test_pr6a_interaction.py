"""Real PostgreSQL + HTTP service boundaries for manual controls and persistent turns."""
import asyncio
from uuid import uuid4
import httpx
import pytest
from sqlalchemy import select, update
from app.agent_gateway.client import HttpAgentGateway
from app.agent_gateway.dispatch import AnalysisDispatcher
from app.agent_service.config import AgentServiceSettings
from app.agent_service.graph import LangGraphDiagnosisEngine
from app.agent_service.model import RecordedDiagnosisModel
from app.agent_service.main import create_app as agent_app
from app.agent_service.runner import AnalysisRunner
from app.core.config import Settings
from app.db.models import AgentAnalysisRequest, AgentMessage, WorkOrder, WorkflowPolicy
from app.main import create_app
from app.models.enums import AnalysisRequestStatus, AutomationMode, WorkOrderStatus
from app.work_orders.interaction import set_control, turn_kind
from app.work_orders.reanalysis import request_reanalysis
from app.work_orders.service import WorkOrderService, WorkOrderStateError
from test_postgres_dispatcher import database, seed_context, DISPATCH, FakeGateway, outbox, order
from test_postgres_context import context_event

pytestmark = pytest.mark.postgres


@pytest.fixture
async def stack(database, monkeypatch):
    settings = AgentServiceSettings(database_url="postgresql+asyncpg://unused", engine="langgraph", model="recorded", checkpoint_enabled=False)
    agent = agent_app(settings)
    agent.state.agent_settings = settings
    agent.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=agent), base_url="http://agent.test") as internal:
        gateway = HttpAgentGateway("http://agent.test", client=internal)
        monkeypatch.setattr("app.api.interaction.gateway", lambda: gateway)
        monkeypatch.setattr("app.api.work_orders.HttpAgentGateway", lambda *a, **k: gateway)
        control = create_app(Settings(environment="test"))
        control.state.settings = Settings(environment="test")
        control.state.session_factory = database[0]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=control), base_url="http://control") as client:
            dispatcher = AnalysisDispatcher(database[0], owner="pr6a", settings=DISPATCH, gateway=gateway)
            runner = AnalysisRunner(database[0], owner="pr6a", settings=settings, engine=LangGraphDiagnosisEngine(RecordedDiagnosisModel()))
            yield client, dispatcher, runner, gateway


async def drain(stack):
    _, dispatcher, runner, _ = stack
    assert await dispatcher.dispatch_once()
    assert await runner.run_once()
    await asyncio.sleep(.03)
    assert await dispatcher.reconcile_once()


async def test_manual_context_requires_explicit_analysis_and_keeps_same_session(database, stack):
    client, dispatcher, _, _ = stack
    order_id = await seed_context(database)
    # Pause before automatic handover; no model run may start.
    response = await client.post(f"/api/v1/work-orders/{order_id}/control", headers={"X-Actor-Id":"operator"}, json={
        "automation_mode":"manual_only", "control_mode":"manual", "control_revision":1, "reason":"人工逐阶段"})
    assert response.status_code == 200, response.text
    assert not await dispatcher.dispatch_once()
    empty = await client.get(f"/api/v1/work-orders/{order_id}/session")
    assert empty.status_code == 200, empty.text
    assert empty.json()["messages"] == []
    request = {"request_id":str(uuid4()), "message":"开始分析并生成自愈草案", "kind":"plan"}
    started = await client.post(f"/api/v1/work-orders/{order_id}/analyze", json=request)
    assert started.status_code == 202, started.text
    await drain(stack)
    view = (await client.get(f"/api/v1/work-orders/{order_id}/session")).json()
    assert view["agent_session_id"] == empty.json()["agent_session_id"]
    assert [m["role"] for m in view["messages"]] == ["system","user","assistant"]
    assert "录制" in view["messages"][-1]["content"]
    assert (await order(database, order_id)).status == WorkOrderStatus.DIAGNOSED
    assert not await dispatcher.dispatch_once()


async def test_discussion_preserves_generation_and_replay_is_idempotent(database, stack):
    client, _, _, _ = stack
    order_id = await seed_context(database)
    await drain(stack)
    before = await order(database, order_id)
    generation = before.analysis_generation
    message = {"request_id":str(uuid4()), "message":"请解释已有证据，不要生成新草案"}
    first = await client.post(f"/api/v1/work-orders/{order_id}/session/messages", json=message)
    assert first.status_code == 202, first.text
    again = await client.post(f"/api/v1/work-orders/{order_id}/session/messages", json=message)
    assert again.json() == first.json()
    await drain(stack)
    current = await order(database, order_id)
    assert current.analysis_generation == generation
    assert current.status == before.status
    assert len(current.command_plans) == len(before.command_plans)
    replay = await client.post(f"/api/v1/work-orders/{order_id}/session/messages", json=message)
    assert replay.status_code == 202
    assert replay.json()["status"] == "CONFIRMED"
    changed = await client.post(f"/api/v1/work-orders/{order_id}/session/messages", json={**message,"message":"changed"})
    assert changed.status_code == 409
    new = {"request_id":str(uuid4()),"message":"请再生成一版自愈草案"}
    response = await client.post(f"/api/v1/work-orders/{order_id}/session/messages", json=new)
    assert response.status_code == 202, response.text
    assert response.json()["task_type"] == "diagnose_and_plan"
    await drain(stack)
    assert (await order(database, order_id)).analysis_generation == generation + 1
    view = (await client.get(f"/api/v1/work-orders/{order_id}/session")).json()
    assert len(view["messages"]) == 9
    earlier = (await client.get(f"/api/v1/work-orders/{order_id}/session?before_sequence=4")).json()
    assert [m["sequence"] for m in earlier["messages"]] == [1,2,3]
    directory = (await client.get("/api/v1/work-order-sessions")).json()
    assert directory["items"][0]["id"] == str(order_id)
    # PR8 replaced the placeholder with a version-bound submission contract.
    assert (await client.post(f"/api/v1/work-orders/{order_id}/plans/{uuid4()}/validate")).status_code == 422


async def test_policy_precedence_and_append_only_revisions(database, stack):
    client, _, _, _ = stack
    body={"revision":0,"default_mode":"manual_only","sources":{"DAGGER":"auto_triage"},"reason":"配置来源"}
    result=await client.post("/api/v1/workflow-policy",headers={"X-Actor-Id":"operator"},json=body)
    assert result.status_code==200, result.text
    assert result.json()["sources"]=={"dagger":"auto_triage"}
    assert (await client.post("/api/v1/workflow-policy",headers={"X-Actor-Id":"operator"},json=body)).status_code==409
    event=context_event()
    implicit=type(event).model_validate(event.model_dump(exclude={"automation_mode"}))
    async with database[0]() as session:
        _, automatic, _=await WorkOrderService(session).ingest_event(implicit)
    assert automatic.control_mode=="automatic" and automatic.mode_source=="source_policy"
    explicit=event.model_copy(update={"external_event_id":uuid4().hex, "automation_mode":AutomationMode.MANUAL_ONLY})
    async with database[0]() as session:
        _, manual, _=await WorkOrderService(session).ingest_event(explicit)
    assert manual.control_mode=="manual" and manual.mode_source=="event"


async def test_control_revision_rejects_stale_change_and_resume_dispatches(database, stack):
    client, dispatcher, _, _=stack
    order_id=await seed_context(database)
    payload={"automation_mode":"auto_triage","control_mode":"manual","control_revision":1,"reason":"接管"}
    response=await client.post(f"/api/v1/work-orders/{order_id}/control",headers={"X-Actor-Id":"op"},json=payload)
    assert response.status_code==200
    assert not await dispatcher.dispatch_once()
    stale=await client.post(f"/api/v1/work-orders/{order_id}/control",headers={"X-Actor-Id":"op"},json=payload)
    assert stale.status_code==409
    resumed=await client.post(f"/api/v1/work-orders/{order_id}/control",headers={"X-Actor-Id":"op"},json={**payload,"control_revision":2,"control_mode":"automatic"})
    assert resumed.status_code==200, resumed.text
    await drain(stack)


async def test_discussion_graph_never_calls_planner():
    from test_agent_service_api import make_request
    class NoPlan(RecordedDiagnosisModel):
        async def plan(self,*args):
            raise AssertionError("discussion must not call planner")
    result=await LangGraphDiagnosisEngine(NoPlan()).run(make_request(task_type="discussion"))
    assert not result.plan_candidates and not result.command_drafts


async def test_manual_collection_does_not_create_outbox(database, stack):
    from app.context.collector import ContextCollector
    from app.context.handler import FaultContextHandler
    from app.work_orders.worker import ContextWorker
    from test_context_collector import FakeMcp, FakePrometheus, responses
    from test_postgres_dispatcher import CONTEXT_SETTINGS, CONTEXT_WORKER
    event = context_event().model_copy(update={"automation_mode": AutomationMode.MANUAL_ONLY})
    async with database[0]() as session:
        _, created, _ = await WorkOrderService(session).ingest_event(event)
        await WorkOrderService(session).trigger_manual(created.id, "operator")
    worker = ContextWorker(database[0], owner="manual-collector", settings=CONTEXT_WORKER,
        handler=FaultContextHandler(ContextCollector(CONTEXT_SETTINGS,
            mcp_factory=lambda:FakeMcp(responses()), prometheus_factory=lambda:FakePrometheus())))
    assert await worker.run_once()
    current = await order(database, created.id)
    assert current.status == WorkOrderStatus.CONTEXT_READY
    assert current.analysis_requests == []
    assert len(current.fault_contexts) == 1
    assert not await stack[1].dispatch_once()


async def test_concurrent_sends_one_active_turn_and_retains_candidate(database, stack):
    from app.agent_service.schemas import PlanOutput
    from test_postgres_plans import draft
    from app.policy.views import plan_responses
    client, _, runner, _ = stack
    order_id = await seed_context(database)
    row = await outbox(database)
    class HasCandidate(RecordedDiagnosisModel):
        async def plan(self, snapshot, diagnosis):
            return PlanOutput(candidates=[draft(row, query=True)])
    runner.engine = LangGraphDiagnosisEngine(HasCandidate())
    await drain(stack)
    before = await order(database, order_id)
    assert len(before.command_plans) == 1 and plan_responses(before)[0]["current"]
    payload={"request_id":str(uuid4()), "message":"继续解释证据"}
    first, second = await asyncio.gather(*[client.post(f"/api/v1/work-orders/{order_id}/session/messages",json=payload) for _ in range(2)])
    assert first.status_code == second.status_code == 202
    conflict=await client.post(f"/api/v1/work-orders/{order_id}/session/messages",json={**payload,"request_id":str(uuid4()),"message":"另一个问题"})
    assert conflict.status_code == 409
    await drain(stack)
    after = await order(database, order_id)
    assert len(after.analysis_requests) == 2
    assert after.analysis_generation == before.analysis_generation
    assert plan_responses(after)[0]["current"]
    assert after.command_plans[0].plan_hash == before.command_plans[0].plan_hash


async def test_control_history_prevents_lossy_downgrade(database, stack):
    from alembic import command
    from alembic.config import Config
    from pathlib import Path
    client, _, _, _ = stack
    response = await client.post('/api/v1/workflow-policy', headers={"X-Actor-Id":"op"},json={"revision":0,"default_mode":"manual_only","sources":{},"reason":"配置"})
    assert response.status_code == 200
    config=Config(str(Path(__file__).resolve().parents[1]/'alembic.ini'))
    def downgrade(connection):
        config.attributes['connection']=connection
        command.downgrade(config, '20261023_0008')
    with pytest.raises(RuntimeError,match='PR7 identity history exists|PR6A interaction history exists'):
        async with database[1].begin() as connection:
            await connection.run_sync(downgrade)


async def test_discussion_cannot_cite_evidence_outside_snapshot():
    from app.agent_service.schemas import DiagnosisOutput, Hypothesis
    from app.agent_service.errors import EvidenceReferenceError
    from test_agent_service_api import make_request
    class UnknownEvidence(RecordedDiagnosisModel):
        async def diagnose(self, snapshot):
            return DiagnosisOutput(summary="Unsupported claim", hypotheses=[Hypothesis(statement="unknown", confidence=.5, evidence_refs=["not-in-context"])])
    with pytest.raises(EvidenceReferenceError):
        await LangGraphDiagnosisEngine(UnknownEvidence()).run(make_request(task_type="discussion"))
