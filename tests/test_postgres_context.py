"""PR4 atomicity, Outbox invalidation and recovery against real PostgreSQL."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.context.collector import ContextCollector
from app.context.config import ContextSettings
from app.context.errors import AdapterUnavailable
from app.context.handler import FaultContextHandler
from app.context.mcp import McpToolRejected
from app.db.models import AgentAnalysisRequest, FaultContext, WorkOrder
from app.models.api import RootCauseEventCreate
from app.models.enums import AnalysisRequestStatus, AuditEventType, ContextCompleteness, WorkOrderStatus
from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import ContextClaim
from app.work_orders.queue import ContextQueue, LeaseLostError
from app.work_orders.service import WorkOrderService
from app.work_orders.worker import ContextWorker
from test_context_collector import FakeMcp, FakePrometheus, TARGET_YAML, responses


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
FAST = WorkerSettings(
    lease_seconds=5, heartbeat_seconds=0.05, max_processing_seconds=10,
    poll_seconds=0.01, shutdown_seconds=0.1, max_auto_retries=1,
    retry_base_seconds=0.01, retry_max_seconds=0.05,
)
SETTINGS = ContextSettings(
    mcp_url="https://mcp.test/mcp",
    prometheus_url="https://prom.test",
    cluster_id="cluster-test",
    allowed_namespaces=("social-network",),
)


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for PostgreSQL context tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr4_test_" + uuid4().hex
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
        yield async_sessionmaker(engine, expire_on_commit=False), engine, schema, config
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


def context_event(*, external_event_id: str | None = None) -> RootCauseEventCreate:
    return RootCauseEventCreate(
        source="dagger",
        external_event_id=external_event_id or uuid4().hex,
        occurred_at=datetime(2026, 10, 21, tzinfo=UTC),
        automation_mode="auto_triage",
        scope={
            "cluster": "cluster-test",
            "namespace": "social-network",
            "workload": {"kind": "Deployment", "name": "compose-post-service"},
        },
        root_cause={"summary": "connection pool exhausted", "confidence": 0.8},
    )


async def seed(database) -> object:
    sessions = database[0]
    async with sessions() as session:
        _, order, _ = await WorkOrderService(session).ingest_event(context_event())
    return order.id


def handler(mcp=None, prom=None, *, run_id=None) -> FaultContextHandler:
    mcp = mcp or FakeMcp(responses())
    prom = prom or FakePrometheus()
    collector = ContextCollector(
        SETTINGS, mcp_factory=lambda: mcp, prometheus_factory=lambda: prom
    )
    if run_id is not None:
        return FaultContextHandler(collector, run_id_factory=lambda: run_id)
    return FaultContextHandler(collector)


def queue(database, owner="worker-a") -> ContextQueue:
    return ContextQueue(database[0], owner=owner, handler_key=FaultContextHandler.key, queue_name="context", settings=FAST)


async def rows(database) -> tuple[list[FaultContext], list[AgentAnalysisRequest]]:
    async with database[0]() as session:
        contexts = list((await session.scalars(select(FaultContext).order_by(FaultContext.version))).all())
        requests = list((await session.scalars(select(AgentAnalysisRequest).order_by(AgentAnalysisRequest.created_at))).all())
    return contexts, requests


async def test_worker_persists_context_status_audit_and_outbox_atomically(database):
    order_id = await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=handler(), settings=FAST)

    assert await worker.run_once() is True

    async with database[0]() as session:
        order = await WorkOrderService(session).get_work_order(order_id)
    assert order.status is WorkOrderStatus.CONTEXT_READY
    assert order.lease_owner is None
    assert order.lease_expires_at is None
    assert order.lease_generation == 1
    assert order.last_error_code is None

    contexts, requests = await rows(database)
    assert len(contexts) == 1
    assert contexts[0].version == 1
    assert contexts[0].completeness is ContextCompleteness.COMPLETE
    assert contexts[0].lease_generation == 1
    assert contexts[0].workload_uid == "513c7722-d84a-469b-a231-5bc6503df03f"
    assert len(requests) == 1
    assert requests[0].status is AnalysisRequestStatus.PENDING
    assert requests[0].context_version == 1
    assert requests[0].context_hash == contexts[0].context_hash
    assert requests[0].analysis_generation == 1
    assert str(requests[0].run_id) in [
        entry.details.get("run_id") for entry in order.audit_events if entry.event_type is AuditEventType.CONTEXT_COLLECTED
    ]


async def test_duplicate_completion_cannot_create_second_handover(database):
    order_id = await seed(database)
    q = queue(database)
    claim = await q.claim()
    assert isinstance(claim, ContextClaim)
    result = await handler().prepare(claim)
    await q.complete(claim, result)

    with pytest.raises(LeaseLostError):
        await q.complete(claim, result)

    contexts, requests = await rows(database)
    assert len(contexts) == 1
    assert len(requests) == 1

    # Re-using the same prepared result under the same fencing token is idempotent.
    async with database[0].begin() as session:
        order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id))
        await result.persist(session, order)
    contexts, requests = await rows(database)
    assert len(contexts) == 1
    assert len(requests) == 1


async def test_cancel_invalidates_pending_handover(database):
    order_id = await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=handler(), settings=FAST)
    assert await worker.run_once() is True

    async with database[0]() as session:
        await WorkOrderService(session).cancel(order_id, actor_id="operator-1")

    contexts, requests = await rows(database)
    assert len(contexts) == 1
    assert requests[0].status is AnalysisRequestStatus.CANCELED
    assert requests[0].last_error_code == "work_order_canceled"

    async with database[0]() as session:
        order = await WorkOrderService(session).get_work_order(order_id)
    assert order.status is WorkOrderStatus.CANCELED


async def test_manual_retry_bumps_generation_and_supersedes_old_handover(database):
    order_id = await seed(database)
    first_handler = handler(run_id=uuid4())
    worker = ContextWorker(database[0], owner="worker-a", handler=first_handler, settings=FAST)
    assert await worker.run_once() is True

    async with database[0].begin() as session:
        await session.execute(
            update(WorkOrder).where(WorkOrder.id == order_id).values(status=WorkOrderStatus.FAILED)
        )

    async with database[0]() as session:
        retried = await WorkOrderService(session).retry(order_id, actor_id="operator-1")
    assert retried.status is WorkOrderStatus.QUEUED
    assert retried.attempt_count == 1
    assert retried.analysis_generation == 2

    _, requests = await rows(database)
    assert [request.status for request in requests] == [AnalysisRequestStatus.FAILED]
    assert requests[0].last_error_code == "superseded_by_retry"

    # Exercise generation replacement independently of an immediate scheduling
    # boundary on the shared test database (other tests use the same clock).
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == order_id)
            .values(next_run_at=func.clock_timestamp() - timedelta(days=1)))

    second_handler = handler(FakeMcp(responses(resources_get=TARGET_YAML.replace("55997826", "55997900"))), run_id=uuid4())
    second_worker = ContextWorker(database[0], owner="worker-b", handler=second_handler, settings=FAST)
    assert await second_worker.run_once() is True

    contexts, requests = await rows(database)
    assert [context.version for context in contexts] == [1, 2]
    assert [request.analysis_generation for request in requests] == [1, 2]
    assert requests[1].status is AnalysisRequestStatus.PENDING
    assert requests[1].run_id != requests[0].run_id
    assert requests[1].context_version == 2


async def test_partial_context_still_becomes_context_ready(database):
    order_id = await seed(database)
    worker = ContextWorker(
        database[0], owner="worker-a",
        handler=handler(prom=FakePrometheus(fail=AdapterUnavailable("prometheus_timeout"))),
        settings=FAST,
    )
    assert await worker.run_once() is True

    contexts, requests = await rows(database)
    assert contexts[0].completeness is ContextCompleteness.PARTIAL
    assert any(error["code"] == "prometheus_timeout" for error in contexts[0].errors)
    assert requests[0].status is AnalysisRequestStatus.PENDING
    async with database[0]() as session:
        order = await WorkOrderService(session).get_work_order(order_id)
    assert order.status is WorkOrderStatus.CONTEXT_READY


async def test_missing_target_fails_without_fabricated_context(database):
    from app.context.mcp import McpToolRejected

    order_id = await seed(database)
    mcp = FakeMcp(responses(), errors={"resources_get": McpToolRejected('deployments "compose-post-service" not found')})
    worker = ContextWorker(database[0], owner="worker-a", handler=handler(mcp=mcp), settings=FAST)
    assert await worker.run_once() is True

    contexts, requests = await rows(database)
    assert contexts == []
    assert requests == []
    async with database[0]() as session:
        order = await WorkOrderService(session).get_work_order(order_id)
    assert order.status is WorkOrderStatus.FAILED
    assert order.last_error_code == "target_not_found"


async def test_crash_inside_persist_rolls_back_context_and_outbox(database):
    order_id = await seed(database)
    q = queue(database)
    claim = await q.claim()
    assert isinstance(claim, ContextClaim)
    result = await handler().prepare(claim)

    @dataclass(frozen=True, slots=True)
    class ExplodingContext:
        ready: object
        target_status: WorkOrderStatus = WorkOrderStatus.CONTEXT_READY

        @property
        def audit_details(self) -> dict:
            return result.audit_details

        async def persist(self, session, order) -> None:
            await result.persist(session, order)
            raise RuntimeError("simulated crash between context and status commit")

    with pytest.raises(RuntimeError):
        await q.complete(claim, ExplodingContext(result))

    contexts, requests = await rows(database)
    assert contexts == []
    assert requests == []

    # The lease is still held, so the ordinary failure path can retry the same order.
    await q.fail(claim, code="handler_exception", retryable=True)
    async with database[0]() as session:
        order = await WorkOrderService(session).get_work_order(order_id)
    assert order.status is WorkOrderStatus.QUEUED
    assert order.auto_retry_count == 1
    assert order.last_error_code == "handler_exception"


async def test_outbox_generation_is_unique_per_work_order(database):
    order_id = await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=handler(), settings=FAST)
    assert await worker.run_once() is True

    contexts, _ = await rows(database)
    with pytest.raises(IntegrityError):
        async with database[0].begin() as session:
            session.add(
                AgentAnalysisRequest(
                    work_order_id=order_id,
                    fault_context_id=contexts[0].id,
                    run_id=uuid4(),
                    attempt_count=0,
                    analysis_generation=1,
                    context_version=1,
                    context_hash=contexts[0].context_hash,
                    input_hash="x" * 64,
                    input_payload={},
                )
            )
            await session.flush()


async def test_downgrade_is_refused_while_context_audits_exist(database):
    _, engine, _, config = database
    await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=handler(), settings=FAST)
    assert await worker.run_once() is True

    def downgrade(connection):
        config.attributes["connection"] = connection
        command.downgrade(config, "20261020_0002")

    with pytest.raises(RuntimeError, match="PR4 context audits exist"):
        async with engine.begin() as connection:
            await connection.run_sync(downgrade)
    async with database[0]() as session:
        from sqlalchemy import text

        assert await session.scalar(text("SELECT version_num FROM alembic_version")) == (
            ScriptDirectory.from_config(config).get_current_head()
        )
