"""Agent-service run leases, per-session serialization and recovery on real PostgreSQL."""

import asyncio
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_gateway.contracts import AnalysisRequest, AnalysisState
from app.agent_service.config import AgentServiceSettings
from app.agent_service.errors import DiagnosisModelError, DraftRejected
from app.agent_service.runner import AnalysisRunner
from app.agent_service.service import (
    cancel_run,
    get_run,
    submit_run,
)
from app.db.models import AgentMessage, AnalysisRun
from app.models.enums import AnalysisRunStatus
from test_agent_service_api import make_request


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
FAST = AgentServiceSettings(
    database_url="postgresql+asyncpg://unused",
    lease_seconds=2,
    max_run_seconds=10,
    poll_seconds=0.01,
    max_attempts=3,
)


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for agent-service PostgreSQL tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr5_test_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))

    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        command.check(config)

    async with admin.begin() as connection:
        await connection.execute(CreateSchema(schema))
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False), engine, schema
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


def settings(**overrides) -> AgentServiceSettings:
    values = {field: getattr(FAST, field) for field in FAST.__dataclass_fields__}
    values.update(overrides)
    return AgentServiceSettings(**values)


async def submit(database, *, work_order_id=None, generation=1, context_version=1, **request_overrides):
    request = make_request(
        work_order_id=work_order_id or uuid4(),
        analysis_generation=generation,
        context_version=context_version,
        **request_overrides,
    )
    async with database[0].begin() as session:
        run, agent_session = await submit_run(session, request)
    return request, run, agent_session


async def stored(database, run_id):
    async with database[0]() as session:
        return await get_run(session, run_id)


async def test_runner_completes_queued_run_and_persists_result(database):
    request, run, agent_session = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())

    assert await runner.run_once() is True
    stored_run = await stored(database, run.id)
    assert stored_run.status is AnalysisRunStatus.SUCCEEDED
    assert stored_run.attempts == 1
    assert stored_run.lease_owner is None
    assert stored_run.finished_at is not None
    assert stored_run.result["diagnosis"]["simulated"] is True
    assert stored_run.result["diagnosis"]["engine"] == "mock-deterministic"
    assert stored_run.result["command_drafts"] == []
    assert stored_run.output_version == 1
    assert stored_run.input_hash == request.input_hash

    async with database[0]() as session:
        messages = list((await session.scalars(select(AgentMessage))).all())
    assert len(messages) == 3
    assert messages[0].session_id == agent_session.id
    assert messages[0].run_id == run.id
    assert messages[0].sequence == 1


async def test_one_session_runs_serially_while_other_sessions_run_in_parallel(database):
    first, first_run, _ = await submit(database)
    second_round = make_request(
        work_order_id=first.work_order_id, analysis_generation=2, context_version=2
    )
    async with database[0].begin() as session:
        await submit_run(session, second_round)

    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    claim = await runner.claim()
    assert claim is not None and claim.run_id == first_run.id
    # The same session cannot start a second run while the first holds its slot.
    assert await runner.claim() is None

    from app.agent_service.engine import MockDiagnosisEngine

    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(claim.input_request))
    await runner._complete(claim, result=result)
    assert (await stored(database, first_run.id)).status is AnalysisRunStatus.SUCCEEDED

    next_claim = await runner.claim()
    assert next_claim is not None and next_claim.run_id == second_round.run_id


async def test_different_sessions_are_claimed_by_different_runners(database):
    await submit(database)
    await submit(database)
    runner_a = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    runner_b = AnalysisRunner(database[0], owner="runner-b", settings=settings())
    claims = await asyncio.gather(runner_a.claim(), runner_b.claim())
    assert all(claim is not None for claim in claims)
    assert claims[0].run_id != claims[1].run_id


async def test_cancel_during_run_prevents_result_persistence(database):
    _, run, _ = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    claim = await runner.claim()
    assert claim is not None

    async with database[0].begin() as session:
        canceled = await cancel_run(session, run.id)
    assert canceled.status is AnalysisRunStatus.RUNNING  # best effort while executing

    from app.agent_service.engine import MockDiagnosisEngine

    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(claim.input_request))
    await runner._complete(claim, result=result)
    stored_run = await stored(database, run.id)
    assert stored_run.status is AnalysisRunStatus.CANCELED
    assert stored_run.result is None
    assert stored_run.error_code == "canceled_during_run"


async def test_invalid_stored_input_fails_the_run(database):
    request = make_request()
    async with database[0].begin() as session:
        from app.db.models import AgentSession
        from app.models.enums import AgentSessionType

        agent_session = AgentSession(session_type=AgentSessionType.WORK_ORDER, work_order_id=request.work_order_id)
        session.add(agent_session)
        await session.flush()
        session.add(
            AnalysisRun(
                id=request.run_id,
                session_id=agent_session.id,
                work_order_id=request.work_order_id,
                status=AnalysisRunStatus.QUEUED,
                attempt_count=0,
                analysis_generation=1,
                context_version=1,
                context_hash="a" * 64,
                input_hash="b" * 64,
                input_request={"not": "a valid request"},
            )
        )
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    assert await runner.run_once() is True
    stored_run = await stored(database, request.run_id)
    assert stored_run.status is AnalysisRunStatus.FAILED
    assert stored_run.error_code == "invalid_input"


async def test_expired_lease_is_requeued_then_failed_when_attempts_exhausted(database):
    _, run, _ = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings(max_attempts=1))
    claim = await runner.claim()
    assert claim is not None

    async with database[0].begin() as session:
        await session.execute(
            update(AnalysisRun)
            .where(AnalysisRun.id == run.id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    assert await runner.recover() == 1
    assert (await stored(database, run.id)).status is AnalysisRunStatus.FAILED
    assert (await stored(database, run.id)).error_code == "lease_expired"

    # With budget left the same recovery puts the run back in the queue.
    _, second_run, _ = await submit(database)
    runner2 = AnalysisRunner(database[0], owner="runner-b", settings=settings(max_attempts=3))
    claim2 = await runner2.claim()
    assert claim2 is not None
    async with database[0].begin() as session:
        await session.execute(
            update(AnalysisRun)
            .where(AnalysisRun.id == second_run.id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    assert await runner2.recover() == 1
    recovered = await stored(database, second_run.id)
    assert recovered.status is AnalysisRunStatus.QUEUED
    assert recovered.lease_owner is None


async def test_late_runner_cannot_overwrite_recovered_run(database):
    _, run, _ = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    claim = await runner.claim()
    assert claim is not None

    # Simulate recovery moving the run back to QUEUED before the first runner finishes.
    async with database[0].begin() as session:
        await session.execute(
            update(AnalysisRun).where(AnalysisRun.id == run.id).values(
                status=AnalysisRunStatus.QUEUED, lease_owner=None, lease_expires_at=None
            )
        )
    from app.agent_service.engine import MockDiagnosisEngine

    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(claim.input_request))
    await runner._complete(claim, result=result)
    assert (await stored(database, run.id)).status is AnalysisRunStatus.QUEUED
    assert (await stored(database, run.id)).result is None


async def test_snapshot_reports_simulation_flags(database):
    request, run, _ = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    assert await runner.run_once() is True

    async with database[0]() as session:
        stored_run = await get_run(session, run.id)
    assert stored_run.result["diagnosis"]["missing_information"] == ["trace"]
    state = AnalysisState(stored_run.status.value)
    assert state is AnalysisState.SUCCEEDED

async def test_global_concurrency_cap_limits_claims(database):
    await submit(database)
    await submit(database)
    limited = settings(max_concurrent_runs=1, lease_seconds=5, max_run_seconds=30)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=limited)

    claim = await runner.claim()
    assert claim is not None
    # A different session is ready, but the global slot is taken.
    assert await runner.claim() is None

    from app.agent_service.engine import MockDiagnosisEngine

    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(claim.input_request))
    await runner._complete(claim, result=result)
    assert await runner.claim() is not None


async def test_slow_engine_times_out_and_fails_the_run(database):
    _, run, _ = await submit(database)

    class SlowEngine:
        name = "slow-test"

        async def run(self, request, *, session_id=None):
            await asyncio.sleep(5)
            raise AssertionError("unreachable")

    # Leave room for real PostgreSQL round trips while still timing out quickly.
    bounded = settings(lease_seconds=0.6, max_run_seconds=1.2, max_attempts=1)
    runner = AnalysisRunner(database[0], owner="slow-runner", settings=bounded, engine=SlowEngine())
    assert await runner.run_once() is True
    stored_run = await stored(database, run.id)
    assert stored_run.status is AnalysisRunStatus.FAILED
    assert stored_run.error_code == "run_timeout"

async def test_completed_run_appears_in_session_view(database):
    _, run, agent_session = await submit(database)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings())
    assert await runner.run_once() is True

    from app.agent_service.service import load_session_view

    async with database[0]() as session:
        stored_session, messages, runs = await load_session_view(session, agent_session.id)
    assert stored_session.id == agent_session.id
    assert len(messages) == 3
    assert [m.role.value for m in messages] == ["system", "user", "assistant"]
    assert messages[0].run_id == run.id
    assert len(runs) == 1
    assert runs[0].status is AnalysisRunStatus.SUCCEEDED
    assert runs[0].output_version == 1

async def test_model_error_codes_are_persisted(database):
    _, run, _ = await submit(database)

    class BrokenEngine:
        name = "broken"

        async def run(self, request, *, session_id=None):
            raise DiagnosisModelError("model_output_invalid")

    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings(), engine=BrokenEngine())
    assert await runner.run_once() is True
    stored_run = await stored(database, run.id)
    assert stored_run.status is AnalysisRunStatus.FAILED
    assert stored_run.error_code == "model_output_invalid"


async def test_invalid_draft_is_persisted_as_invalid_draft(database):
    _, run, _ = await submit(database)

    class DraftEngine:
        name = "draft"

        async def run(self, request, *, session_id=None):
            raise DraftRejected("write draft")

    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings(), engine=DraftEngine())
    assert await runner.run_once() is True
    stored_run = await stored(database, run.id)
    assert stored_run.status is AnalysisRunStatus.FAILED
    assert stored_run.error_code == "invalid_draft"


async def test_running_model_is_renewed_and_cannot_be_reclaimed(database):
    _, run, _ = await submit(database)
    entered, release = asyncio.Event(), asyncio.Event()
    from app.agent_service.engine import MockDiagnosisEngine

    class SlowEngine(MockDiagnosisEngine):
        async def run(self, request, **kwargs):
            entered.set()
            await release.wait()
            return await super().run(request, **kwargs)

    config = settings(lease_seconds=0.6, max_run_seconds=5)
    runner = AnalysisRunner(database[0], owner="runner-a", settings=config, engine=SlowEngine())
    competitor = AnalysisRunner(database[0], owner="runner-b", settings=config)
    task = asyncio.create_task(runner.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.sleep(1.5)  # More than two original leases.
        assert await competitor.recover() == 0
        assert await competitor.claim() is None
        assert not task.done()
    finally:
        release.set()
        await asyncio.wait_for(task, 3)
    final = await stored(database, run.id)
    assert final.status is AnalysisRunStatus.SUCCEEDED
    assert final.attempts == 1


async def test_expired_claim_and_same_owner_old_generation_cannot_commit(database):
    _, run, _ = await submit(database)
    runner = AnalysisRunner(database[0], owner="reused-owner", settings=settings())
    old = await runner.claim()
    from app.agent_service.engine import MockDiagnosisEngine
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(old.input_request))
    async with database[0].begin() as session:
        await session.execute(update(AnalysisRun).where(AnalysisRun.id == run.id).values(
            lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)))
    await runner._complete(old, result=result)
    assert (await stored(database, run.id)).result is None
    assert await runner.recover() == 1
    current = await runner.claim()
    assert current.attempts == old.attempts + 1
    await runner._complete(old, result=result)
    assert (await stored(database, run.id)).status is AnalysisRunStatus.RUNNING
    assert (await stored(database, run.id)).result is None
    await runner._complete(current, result=result)
    assert (await stored(database, run.id)).status is AnalysisRunStatus.SUCCEEDED


async def test_lease_loss_cancels_model_without_committing(database):
    _, run, _ = await submit(database)
    entered, canceled = asyncio.Event(), asyncio.Event()

    class WaitingEngine:
        name = "waiting"

        async def run(self, request, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                canceled.set()

    runner = AnalysisRunner(database[0], owner="runner-a", settings=settings(lease_seconds=.6, max_run_seconds=5), engine=WaitingEngine())
    task = asyncio.create_task(runner.run_once())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async with database[0].begin() as session:
            await session.execute(update(AnalysisRun).where(AnalysisRun.id == run.id).values(lease_owner="replacement"))
        await asyncio.wait_for(task, 2)
        assert canceled.is_set()
        final = await stored(database, run.id)
        assert final.lease_owner == "replacement"
        assert final.result is None
        assert final.status is AnalysisRunStatus.RUNNING
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
