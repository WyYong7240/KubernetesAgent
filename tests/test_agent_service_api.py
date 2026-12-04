"""Internal analysis protocol: durable accept, idempotency, conflicts and cancel."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agent_gateway.contracts import AnalysisRequest
from app.agent_service.config import AgentServiceSettings
from app.agent_service.main import create_app
from app.db import models  # noqa: F401 - register mappings
from app.db.base import Base
from app.models.enums import AnalysisRunStatus
from uuid import uuid4


def make_request(**overrides) -> AnalysisRequest:
    values = {
        "work_order_id": uuid4(),
        "run_id": uuid4(),
        "attempt_count": 0,
        "analysis_generation": 1,
        "context_version": 1,
        "authorized_scope": {
            "cluster": "cluster-test",
            "namespace": "social-network",
            "workload": {"kind": "Deployment", "name": "compose-post-service"},
        },
        "context_snapshot": {
            "schema_version": "fault-context/1",
            "target": {"kind": "Deployment", "name": "compose-post-service", "uid": "uid-1"},
            "pods": {"count": 2, "items": []},
            "missing": ["trace"],
            "evidence": [{"id": "ev-1", "source": "k8s_mcp", "operation": "resources_get", "status": "ok"}],
        },
    }
    values.update(overrides)
    return AnalysisRequest(**values)


@pytest.fixture
async def agent():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(database_url="sqlite+aiosqlite://")
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        yield client, sessions, settings
    await engine.dispose()


async def test_submit_returns_202_and_is_idempotent(agent):
    client, sessions, _ = agent
    request = make_request()
    body = request.model_dump(mode="json")

    first = await client.post("/internal/v1/analysis-runs", json=body)
    assert first.status_code == 202
    receipt = first.json()
    assert receipt["state"] == "QUEUED"
    assert receipt["session_id"]
    assert receipt["binding"]["input_hash"] == body["input_hash"]

    second = await client.post("/internal/v1/analysis-runs", json=body)
    assert second.status_code == 202
    assert second.json()["session_id"] == receipt["session_id"]
    assert second.json()["binding"]["run_id"] == receipt["binding"]["run_id"]

    from app.db.models import AgentSession, AnalysisRun
    from sqlalchemy import func, select

    async with sessions() as session:
        assert await session.scalar(select(func.count(AnalysisRun.id))) == 1
        assert await session.scalar(select(func.count(AgentSession.id))) == 1


async def test_same_run_id_with_different_input_is_a_conflict(agent):
    client, _, _ = agent
    request = make_request()
    assert (await client.post("/internal/v1/analysis-runs", json=request.model_dump(mode="json"))).status_code == 202

    changed = make_request(
        work_order_id=request.work_order_id, run_id=request.run_id, context_version=2
    )
    response = await client.post("/internal/v1/analysis-runs", json=changed.model_dump(mode="json"))
    assert response.status_code == 409


async def test_two_work_orders_get_separate_sessions_and_one_gets_one_session(agent):
    client, _, _ = agent
    first = make_request()
    other = make_request()
    r1 = await client.post("/internal/v1/analysis-runs", json=first.model_dump(mode="json"))
    r2 = await client.post("/internal/v1/analysis-runs", json=other.model_dump(mode="json"))
    assert r1.json()["session_id"] != r2.json()["session_id"]

    next_round = make_request(work_order_id=first.work_order_id, analysis_generation=2, context_version=2)
    r3 = await client.post("/internal/v1/analysis-runs", json=next_round.model_dump(mode="json"))
    assert r3.status_code == 202
    assert r3.json()["session_id"] == r1.json()["session_id"]


async def test_get_and_cancel_are_idempotent(agent):
    client, _, _ = agent
    request = make_request()
    run_id = str(request.run_id)
    assert (await client.post("/internal/v1/analysis-runs", json=request.model_dump(mode="json"))).status_code == 202

    snapshot = await client.get(f"/internal/v1/analysis-runs/{run_id}")
    assert snapshot.status_code == 200
    assert snapshot.json()["state"] == "QUEUED"

    canceled = await client.post(f"/internal/v1/analysis-runs/{run_id}/cancel")
    assert canceled.status_code == 200
    assert canceled.json()["state"] == "CANCELED"
    assert canceled.json()["error_code"] == "canceled_before_start"

    again = await client.post(f"/internal/v1/analysis-runs/{run_id}/cancel")
    assert again.json()["state"] == "CANCELED"


async def test_unknown_or_invalid_run_id_is_404(agent):
    client, _, _ = agent
    assert (await client.get(f"/internal/v1/analysis-runs/{uuid4()}")).status_code == 404
    assert (await client.get("/internal/v1/analysis-runs/not-a-uuid")).status_code == 404


async def test_service_token_is_enforced_when_configured():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(database_url="sqlite+aiosqlite://", internal_token="secret-token")
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    transport = httpx.ASGITransport(app=app)
    body = make_request().model_dump(mode="json")
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        assert (await client.post("/internal/v1/analysis-runs", json=body)).status_code == 401
        assert (
            await client.post("/internal/v1/analysis-runs", json=body, headers={"X-Internal-Service-Token": "wrong"})
        ).status_code == 401
        assert (
            await client.post(
                "/internal/v1/analysis-runs", json=body, headers={"X-Internal-Service-Token": "secret-token"}
            )
        ).status_code == 202
    await engine.dispose()


async def test_oversized_input_is_rejected():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(database_url="sqlite+aiosqlite://", max_input_bytes=4096)
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    request = make_request(
        context_snapshot={
            "schema_version": "fault-context/1",
            "logs": [{"text": "x" * 5000}],
            "evidence": [],
        }
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        response = await client.post("/internal/v1/analysis-runs", json=request.model_dump(mode="json"))
    assert response.status_code == 413
    await engine.dispose()

async def test_queue_cap_rejects_new_runs_but_allows_idempotent_replay():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(database_url="sqlite+aiosqlite://", max_queued_runs=1)
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    transport = httpx.ASGITransport(app=app)
    first = make_request()
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        assert (
            await client.post("/internal/v1/analysis-runs", json=first.model_dump(mode="json"))
        ).status_code == 202
        rejected = await client.post(
            "/internal/v1/analysis-runs", json=make_request().model_dump(mode="json")
        )
        assert rejected.status_code == 429
        assert rejected.headers.get("retry-after") == "5"
        replay = await client.post("/internal/v1/analysis-runs", json=first.model_dump(mode="json"))
        assert replay.status_code == 202
    await engine.dispose()


async def test_concurrent_run_cap_serializes_across_sessions():
    """Capacity is enforced by the runner; the API only caps queued runs."""
    from app.agent_service.config import AgentServiceSettings as Settings
    from app.agent_service.runner import AnalysisRunner
    from app.agent_service.service import submit_run

    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        database_url="sqlite+aiosqlite://", lease_seconds=5, max_run_seconds=10, max_concurrent_runs=1
    )
    for _ in range(2):
        request = make_request()
        async with sessions.begin() as session:
            await submit_run(session, request)
    runner = AnalysisRunner(sessions, owner="runner-a", settings=settings)
    first_claim = await runner.claim()
    assert first_claim is not None
    assert await runner.claim() is None
    await engine.dispose()

async def test_session_view_lists_messages_and_runs(agent):
    client, _, _ = agent
    request = make_request()
    receipt = await client.post("/internal/v1/analysis-runs", json=request.model_dump(mode="json"))
    session_id = receipt.json()["session_id"]

    view = await client.get(f"/internal/v1/sessions/{session_id}")
    assert view.status_code == 200
    body = view.json()
    assert body["session_type"] == "work_order"
    assert body["work_order_id"] == str(request.work_order_id)
    assert [run["status"] for run in body["runs"]] == ["QUEUED"]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert "上下文 v1" in body["messages"][0]["content"]

    missing = await client.get(f"/internal/v1/sessions/{uuid4()}")
    assert missing.status_code == 404
    invalid = await client.get("/internal/v1/sessions/not-a-uuid")
    assert invalid.status_code == 404
