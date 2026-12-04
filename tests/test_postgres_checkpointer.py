"""PostgreSQL Checkpointer: setup, schema isolation and runner integration."""

import os
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_service.config import AgentServiceSettings
from app.agent_service.engine import DiagnosisEngine
from app.agent_service.graph import LangGraphDiagnosisEngine, build_graph, postgres_checkpointer
from app.agent_service.model import RecordedDiagnosisModel
from app.agent_service.runner import AnalysisRunner
from app.agent_service.service import submit_run
from app.db.models import AnalysisRun
from app.models.enums import AnalysisRunStatus
from test_agent_service_api import make_request


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


def checkpoint_dsn(base_url: str, schema: str) -> str:
    url = base_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return f"{url}?options={quote('-c search_path=' + schema)}"


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for checkpointer tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr5_graph_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))

    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")

    async with admin.begin() as connection:
        await connection.execute(CreateSchema(schema))
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False), engine, schema, url
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


async def test_graph_persists_checkpoints_in_the_isolated_schema(database):
    _, engine, schema, url = database
    dsn = checkpoint_dsn(url, schema)
    graph_engine = LangGraphDiagnosisEngine(
        RecordedDiagnosisModel(), checkpointer_factory=postgres_checkpointer(dsn)
    )
    result = await graph_engine.run(make_request(), session_id=uuid4())
    assert result.diagnosis["simulated"] is True

    async with engine.begin() as connection:
        tables = await connection.run_sync(lambda sync_conn: inspect(sync_conn).get_table_names())
    assert "checkpoints" in tables
    assert "checkpoint_writes" in tables


async def test_runner_uses_langgraph_engine_and_checkpointer(database):
    sessions, engine, schema, url = database
    request = make_request()
    async with sessions.begin() as session:
        await submit_run(session, request)

    settings = AgentServiceSettings(
        database_url=url,
        engine="langgraph",
        model="recorded",
        checkpoint_dsn=checkpoint_dsn(url, schema),
        checkpoint_enabled=True,
        lease_seconds=5,
        max_run_seconds=30,
    )
    runner = AnalysisRunner(sessions, owner="graph-runner", settings=settings)
    assert isinstance(runner.engine, LangGraphDiagnosisEngine)
    assert await runner.run_once() is True

    async with sessions() as session:
        stored = await session.scalar(select(AnalysisRun).where(AnalysisRun.id == request.run_id))
    assert stored is not None
    assert stored.status is AnalysisRunStatus.SUCCEEDED
    assert stored.result["diagnosis"]["engine"] == "langgraph"
    assert stored.result["diagnosis"]["simulated"] is True


async def test_graph_failure_marks_run_failed(database):
    sessions, engine, schema, url = database

    class FailingModel(RecordedDiagnosisModel):
        async def diagnose(self, snapshot):
            raise RuntimeError("model unavailable")

    request = make_request()
    async with sessions.begin() as session:
        await submit_run(session, request)

    settings = AgentServiceSettings(
        database_url=url,
        engine="langgraph",
        model="recorded",
        checkpoint_dsn=checkpoint_dsn(url, schema),
        checkpoint_enabled=True,
        lease_seconds=5,
        max_run_seconds=30,
    )
    runner = AnalysisRunner(
        sessions,
        owner="graph-runner",
        settings=settings,
        engine=LangGraphDiagnosisEngine(
            FailingModel(), checkpointer_factory=postgres_checkpointer(settings.checkpoint_dsn)
        ),
    )
    assert await runner.run_once() is True
    async with sessions() as session:
        stored = await session.scalar(select(AnalysisRun).where(AnalysisRun.id == request.run_id))
    assert stored.status is AnalysisRunStatus.FAILED
    assert stored.error_code == "engine_failed"


async def test_new_runner_resumes_persisted_graph_and_reuses_finished_result(database):
    sessions, _, schema, url = database

    class CountingModel(RecordedDiagnosisModel):
        calls = 0

        async def diagnose(self, snapshot):
            self.calls += 1
            return await super().diagnose(snapshot)

    model, request = CountingModel(), make_request()
    async with sessions.begin() as session:
        run, agent_session = await submit_run(session, request)
    factory = postgres_checkpointer(checkpoint_dsn(url, schema))
    config = {"configurable": {"thread_id": f"{agent_session.id}:{run.id}"}}
    async with factory() as saver:
        await build_graph(model, saver, interrupt_before=["plan"]).ainvoke(
            {"request": request.model_dump(mode="json"), "snapshot": request.context_snapshot}, config=config)
    settings = AgentServiceSettings(database_url=url, lease_seconds=5, max_run_seconds=30)
    graph_engine = LangGraphDiagnosisEngine(model, checkpointer_factory=factory)
    runner = AnalysisRunner(sessions, owner="replacement-runner", settings=settings, engine=graph_engine)
    assert await runner.run_once() is True
    async with sessions() as session:
        stored = await session.get(AnalysisRun, run.id)
        assert stored.status is AnalysisRunStatus.SUCCEEDED
        original = stored.result
    replay = await LangGraphDiagnosisEngine(model, checkpointer_factory=factory).run(request, session_id=agent_session.id)
    assert model.calls == 1
    assert replay.model_dump(mode="json") == original
