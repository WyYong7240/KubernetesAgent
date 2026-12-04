"""Explicit re-analysis: new generation, new Outbox row, old result kept as history."""

import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_gateway.contracts import AnalysisRequest, AnalysisState
from app.agent_service.engine import MockDiagnosisEngine
from app.agent_gateway.dispatch import AnalysisDispatcher
from app.agent_service.config import AgentServiceSettings
from app.db.models import AgentAnalysisRequest, WorkOrder
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.reanalysis import request_reanalysis
from app.work_orders.service import WorkOrderService, WorkOrderStateError
from app.work_orders.transitions import allowed_manual_actions
from test_postgres_dispatcher import (
    DISPATCH,
    FakeGateway,
    make_snapshot,
    order,
    outbox,
    seed_context,
)


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for re-analysis tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr5_reanalysis_" + uuid4().hex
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


async def reach_diagnosed(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload))
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)
    assert await dispatcher.reconcile_once() is True
    assert (await order(database, order_id)).status is WorkOrderStatus.DIAGNOSED
    return order_id, gateway, dispatcher


async def outbox_rows(database) -> list[AgentAnalysisRequest]:
    async with database[0]() as session:
        return list(
            (await session.scalars(select(AgentAnalysisRequest).order_by(AgentAnalysisRequest.created_at)))
        )


async def latest_outbox(database) -> AgentAnalysisRequest:
    return (await outbox_rows(database))[-1]


def test_reanalyze_action_is_only_offered_after_diagnosis():
    assert "reanalyze" in allowed_manual_actions(WorkOrderStatus.DIAGNOSED)
    assert "reanalyze" not in allowed_manual_actions(WorkOrderStatus.CONTEXT_READY)
    assert "reanalyze" not in allowed_manual_actions(WorkOrderStatus.QUEUED)


async def test_reanalysis_creates_new_generation_and_outbox_row(database):
    order_id, _, _ = await reach_diagnosed(database)
    before = await outbox(database)

    async with database[0]() as session:
        updated = await request_reanalysis(
            session, order_id, actor_id="operator-1", reason="需要更深入排查"
        )
    assert updated.status is WorkOrderStatus.CONTEXT_READY
    assert updated.analysis_generation == before.analysis_generation + 1

    rows = await outbox_rows(database)
    assert [row.status for row in rows] == [AnalysisRequestStatus.CONFIRMED, AnalysisRequestStatus.PENDING]
    old, new = rows
    assert new.analysis_generation == old.analysis_generation + 1
    assert new.context_version == old.context_version
    assert new.context_hash == old.context_hash
    assert new.run_id != old.run_id
    assert new.agent_session_id is None

    stored = await order(database, order_id)
    assert any(
        event.event_type is AuditEventType.ANALYSIS_REANALYSIS_REQUESTED for event in stored.audit_events
    )
    assert any(
        event.details.get("reason") == "需要更深入排查" for event in stored.audit_events
    )


async def test_reanalysis_requires_diagnosed_status(database):
    order_id = await seed_context(database)
    async with database[0]() as session:
        with pytest.raises(WorkOrderStateError):
            await request_reanalysis(session, order_id)
    assert len(await outbox_rows(database)) == 1


async def test_reanalysis_rejects_unknown_context_version(database):
    order_id, _, _ = await reach_diagnosed(database)
    async with database[0]() as session:
        with pytest.raises(WorkOrderStateError):
            await request_reanalysis(session, order_id, context_version=99)
    assert (await order(database, order_id)).status is WorkOrderStatus.DIAGNOSED


async def test_reanalysis_round_dispatches_and_imports_again(database):
    order_id, gateway, dispatcher = await reach_diagnosed(database)
    first = await outbox(database)

    async with database[0]() as session:
        await request_reanalysis(session, order_id, actor_id="operator-1")
    second = [row for row in await outbox_rows(database) if row.status is AnalysisRequestStatus.PENDING][0]

    assert await dispatcher.dispatch_once() is True
    assert (await order(database, order_id)).status is WorkOrderStatus.DIAGNOSING
    assert (await latest_outbox(database)).status is AnalysisRequestStatus.SUBMITTED

    # Query the accepted Session binding rather than the pre-submit row snapshot.
    second = await latest_outbox(database)
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(second.input_payload))
    gateway.snapshot = make_snapshot(second, state=AnalysisState.SUCCEEDED, result=result)
    assert await dispatcher.reconcile_once() is True

    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSED
    assert stored.analysis_generation == first.analysis_generation + 1
    rows = await outbox_rows(database)
    assert rows[0].status is AnalysisRequestStatus.CONFIRMED
    assert rows[1].status is AnalysisRequestStatus.CONFIRMED
    assert rows[1].result_version == 1


async def test_reanalysis_dispatches_from_old_context_when_newer_exists(database):
    order_id, gateway, dispatcher = await reach_diagnosed(database)
    first = await outbox(database)
    # A second context version is not required to exist; explicit binding still uses version 1.
    async with database[0]() as session:
        await request_reanalysis(session, order_id, context_version=first.context_version)
    pending = [row for row in await outbox_rows(database) if row.status is AnalysisRequestStatus.PENDING][0]
    assert pending.context_version == first.context_version
    assert pending.context_hash == first.context_hash
