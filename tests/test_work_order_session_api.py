"""Control-plane proxy for the bound Agent session (no cross-service table reads)."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agent_gateway.client import GatewayUnavailable
from app.core.config import Settings
from app.db import models  # noqa: F401 - register mappings
from app.db.base import Base
from app.db.models import AgentAnalysisRequest, FaultContext
from app.main import create_app
from app.models.api import RootCauseEventCreate
from app.models.enums import AnalysisRequestStatus, ContextCompleteness
from app.work_orders.service import WorkOrderService


SESSION_ID = str(uuid4())
RUN_ID = str(uuid4())
PAYLOAD = {
    "session_id": SESSION_ID,
    "session_type": "work_order",
    "work_order_id": str(uuid4()),
    "created_at": "2026-10-21T12:00:00Z",
    "messages": [
        {
            "role": "assistant",
            "content": "simulated summary",
            "run_id": RUN_ID,
            "sequence": 1,
            "created_at": "2026-10-21T12:00:00Z",
        }
    ],
    "runs": [
        {
            "run_id": RUN_ID,
            "status": "SUCCEEDED",
            "attempts": 1,
            "context_version": 1,
            "created_at": "2026-10-21T12:00:00Z",
            "finished_at": "2026-10-21T12:00:01Z",
            "result_version": 1,
            "error_code": None,
        }
    ],
}


class StubGateway:
    error: Exception | None = None
    requested: UUID | None = None

    def __init__(self, *args, **kwargs):
        pass

    async def session_view(self, session_id: UUID) -> dict:
        type(self).requested = session_id
        if type(self).error is not None:
            raise type(self).error
        return PAYLOAD

    async def close(self) -> None:
        return None


@pytest.fixture
async def api(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(database_url="sqlite+aiosqlite://", environment="test")
    app = create_app(settings)
    app.state.session_factory = sessions
    monkeypatch.setattr("app.api.work_orders.HttpAgentGateway", StubGateway)
    StubGateway.error = None
    StubGateway.requested = None
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://control") as client:
        yield client, sessions
    await engine.dispose()


async def seed(sessions, *, bind: bool = True):
    async with sessions() as session:
        _, order, _ = await WorkOrderService(session).ingest_event(
            RootCauseEventCreate(
                source="dagger",
                external_event_id=uuid4().hex,
                occurred_at=datetime(2026, 10, 21, tzinfo=UTC),
                automation_mode="auto_triage",
                scope={
                    "cluster": "cluster-test",
                    "namespace": "social-network",
                    "workload": {"kind": "Deployment", "name": "compose-post-service"},
                },
                root_cause={"summary": "pool exhausted"},
            )
        )
        order.analysis_generation = 1
        context = FaultContext(
            work_order_id=order.id,
            version=1,
            completeness=ContextCompleteness.COMPLETE,
            collector_version="pr4-1",
            lease_generation=1,
            cluster="cluster-test",
            namespace="social-network",
            workload_kind="Deployment",
            workload_name="compose-post-service",
            context_hash="a" * 64,
            payload={"schema_version": "fault-context/1"},
            evidence=[],
            errors=[],
            collected_at=datetime(2026, 10, 21, 12, 0, tzinfo=UTC),
        )
        session.add(context)
        await session.flush()
        if bind:
            session.add(
                AgentAnalysisRequest(
                    work_order_id=order.id,
                    fault_context_id=context.id,
                    run_id=uuid4(),
                    attempt_count=0,
                    analysis_generation=1,
                    context_version=1,
                    context_hash=context.context_hash,
                    input_hash="b" * 64,
                    input_payload={},
                    status=AnalysisRequestStatus.SUBMITTED,
                    agent_session_id=SESSION_ID,
                )
            )
        await session.commit()
    PAYLOAD["work_order_id"] = str(order.id)
    return order.id


async def test_session_endpoint_returns_messages_and_runs(api):
    client, sessions = api
    order_id = await seed(sessions)
    response = await client.get(f"/api/v1/work-orders/{order_id}/session")
    assert response.status_code == 200
    body = response.json()
    assert body["agent_session_id"] == SESSION_ID
    assert body["messages"][0]["content"] == "simulated summary"
    assert body["runs"][0]["status"] == "SUCCEEDED"
    assert StubGateway.requested == UUID(SESSION_ID)


async def test_session_endpoint_requires_bound_session(api):
    client, sessions = api
    order_id = await seed(sessions, bind=False)
    response = await client.get(f"/api/v1/work-orders/{order_id}/session")
    assert response.status_code == 404
    assert "not available" in response.json()["detail"]


async def test_session_endpoint_reports_agent_outage(api):
    client, sessions = api
    order_id = await seed(sessions)
    StubGateway.error = GatewayUnavailable("agent_transport_error")
    response = await client.get(f"/api/v1/work-orders/{order_id}/session")
    assert response.status_code == 502


async def test_session_endpoint_unknown_work_order(api):
    client, _ = api
    response = await client.get(f"/api/v1/work-orders/{uuid4()}/session")
    assert response.status_code == 404


async def test_session_endpoint_rejects_cross_order_binding(api):
    client, sessions = api
    order_id = await seed(sessions)
    PAYLOAD["work_order_id"] = str(uuid4())
    response = await client.get(f"/api/v1/work-orders/{order_id}/session")
    assert response.status_code == 404
