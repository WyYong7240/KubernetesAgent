"""Outbox dispatch, result import and cancellation against real PostgreSQL."""
import asyncio

from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_gateway.contracts import (
    AnalysisReceipt,
    AnalysisRequest,
    AnalysisResult,
    AnalysisSnapshot,
    AnalysisState,
    RunBinding,
    SUBMIT_PATH,
)
from app.agent_gateway.dispatch import AnalysisDispatcher, DispatchSettings
from app.agent_gateway.client import GatewayRejected, GatewayUnavailable
from app.agent_service.engine import MockDiagnosisEngine
from app.context.collector import ContextCollector
from app.context.config import ContextSettings
from app.context.handler import FaultContextHandler
from app.db.models import AgentAnalysisRequest, WorkOrder
from app.models.enums import AnalysisRequestStatus, AuditEventType, WorkOrderStatus
from app.work_orders.config import WorkerSettings
from app.work_orders.service import WorkOrderService
from app.work_orders.worker import ContextWorker
from test_context_collector import FakeMcp, FakePrometheus, responses
from test_postgres_context import context_event


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
CONTEXT_SETTINGS = ContextSettings(
    mcp_url="https://mcp.test/mcp",
    prometheus_url="https://prom.test",
    cluster_id="cluster-test",
    allowed_namespaces=("social-network",),
)
CONTEXT_WORKER = WorkerSettings(
    lease_seconds=5, heartbeat_seconds=0.05, max_processing_seconds=10,
    poll_seconds=0.01, shutdown_seconds=0.1, max_auto_retries=1,
    retry_base_seconds=0.01, retry_max_seconds=0.05,
)
DISPATCH = DispatchSettings(
    agent_service_url="http://agent.test",
    request_timeout_seconds=2,
    lease_seconds=5,
    poll_seconds=0.01,
    reconcile_interval_seconds=0.01,
    max_dispatch_attempts=2,
    retry_base_seconds=0.01,
    retry_max_seconds=0.05,
    analysis_deadline_seconds=60,
)


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for dispatcher tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr5_dispatch_" + uuid4().hex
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


class FakeGateway:
    def __init__(self, session_id=None):
        self.session_id = session_id or uuid4()
        self.submitted: list[AnalysisRequest] = []
        self.submit_error: Exception | None = None
        self.snapshot: AnalysisSnapshot | None = None
        self.canceled: list[UUID] = []
        self.cancel_error: Exception | None = None
        self.session_payload: dict = {"messages": [], "runs": []}
        self.requested_session: UUID | None = None

    async def close(self) -> None:
        return None

    async def submit(self, request: AnalysisRequest) -> AnalysisReceipt:
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append(request)
        return AnalysisReceipt(
            session_id=self.session_id,
            binding=RunBinding.from_request(request),
            state=AnalysisState.QUEUED,
        )

    async def get(self, run_id: UUID) -> AnalysisSnapshot:
        assert self.snapshot is not None
        return self.snapshot

    async def cancel(self, run_id: UUID) -> AnalysisSnapshot:
        if self.cancel_error is not None:
            raise self.cancel_error
        self.canceled.append(run_id)
        assert self.snapshot is not None
        return self.snapshot

    async def session_view(self, session_id: UUID) -> dict:
        self.requested_session = session_id
        return self.session_payload


async def seed_context(database) -> UUID:
    async with database[0]() as session:
        _, order, _ = await WorkOrderService(session).ingest_event(context_event())
    # Make the seeded order unambiguously due: claim compares database time, and a
    # heavily loaded suite should not depend on the ingest timestamp ordering.
    async with database[0].begin() as session:
        await session.execute(
            update(WorkOrder)
            .where(WorkOrder.id == order.id)
            .values(next_run_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    collector = ContextCollector(
        CONTEXT_SETTINGS,
        mcp_factory=lambda: FakeMcp(responses()),
        prometheus_factory=lambda: FakePrometheus(),
    )
    worker = ContextWorker(
        database[0], owner="context-worker", handler=FaultContextHandler(collector), settings=CONTEXT_WORKER
    )
    assert await worker.run_once() is True
    return order.id


async def outbox(database) -> AgentAnalysisRequest:
    async with database[0]() as session:
        row = await session.scalar(select(AgentAnalysisRequest))
        assert row is not None
        return row


async def order(database, order_id: UUID) -> WorkOrder:
    async with database[0]() as session:
        return await WorkOrderService(session).get_work_order(order_id)


def make_snapshot(
    row: AgentAnalysisRequest,
    *,
    state: AnalysisState,
    result=None,
    error_code=None,
    input_hash: str | None = None,
) -> AnalysisSnapshot:
    binding = RunBinding(
        work_order_id=row.work_order_id,
        run_id=row.run_id,
        attempt_count=row.attempt_count,
        analysis_generation=row.analysis_generation,
        context_version=row.context_version,
        context_hash=row.context_hash,
        input_hash=input_hash or row.input_hash,
    )
    return AnalysisSnapshot(
        session_id=UUID(row.agent_session_id) if row.agent_session_id else uuid4(),
        binding=binding,
        state=state,
        result=result,
        error_code=error_code,
    )


async def test_dispatch_moves_work_order_to_diagnosing(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)

    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.SUBMITTED
    assert row.agent_session_id == str(gateway.session_id)
    assert gateway.submitted[0].run_id == row.run_id

    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSING
    assert any(event.event_type is AuditEventType.ANALYSIS_SUBMITTED for event in stored.audit_events)
    assert await dispatcher.dispatch_once() is False


async def test_retryable_dispatch_failure_backs_off_then_succeeds(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    gateway.submit_error = GatewayUnavailable("agent_timeout")
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)

    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.PENDING
    assert row.dispatch_attempts == 1
    assert row.last_error_code == "agent_timeout"
    assert (await order(database, order_id)).status is WorkOrderStatus.CONTEXT_READY

    async with database[0].begin() as session:
        await session.execute(
            update(AgentAnalysisRequest).values(next_attempt_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    gateway.submit_error = None
    assert await dispatcher.dispatch_once() is True
    assert (await outbox(database)).status is AnalysisRequestStatus.SUBMITTED
    assert (await order(database, order_id)).status is WorkOrderStatus.DIAGNOSING


async def test_non_retryable_dispatch_failure_fails_both_rows(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    gateway.submit_error = GatewayRejected("agent_http_422")
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)

    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.FAILED
    assert row.last_error_code == "agent_http_422"
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.FAILED
    assert stored.last_error_code == "agent_http_422"


async def test_reconcile_imports_successful_result(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)

    request = AnalysisRequest.model_validate(row.input_payload)
    result = await MockDiagnosisEngine().run(request)
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)
    assert await dispatcher.reconcile_once() is True

    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.CONFIRMED
    assert row.result["diagnosis"]["simulated"] is True
    assert row.result_version == 1
    assert row.imported_at is not None

    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSED
    assert any(event.event_type is AuditEventType.ANALYSIS_COMPLETED for event in stored.audit_events)


async def test_reconcile_rejects_result_with_foreign_binding(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)

    snapshot = make_snapshot(
        row,
        state=AnalysisState.SUCCEEDED,
        result=await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload)),
        input_hash="0" * 64,
    )
    gateway.snapshot = snapshot
    assert await dispatcher.reconcile_once() is True

    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.FAILED
    assert row.last_error_code == "binding_mismatch"
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.FAILED
    assert stored.last_error_code == "binding_mismatch"


async def test_reconcile_marks_failed_analysis(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    gateway.snapshot = make_snapshot(row, state=AnalysisState.FAILED, error_code="engine_failed")
    assert await dispatcher.reconcile_once() is True

    assert (await outbox(database)).status is AnalysisRequestStatus.FAILED
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.FAILED
    assert stored.last_error_code == "engine_failed"


async def test_business_cancel_cancels_submitted_run(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)

    async with database[0]() as session:
        canceled = await WorkOrderService(session).cancel(order_id, actor_id="operator-1")
    assert canceled.status is WorkOrderStatus.CANCELED
    assert (await outbox(database)).status is AnalysisRequestStatus.CANCELED

    gateway.snapshot = make_snapshot(row, state=AnalysisState.CANCELED, error_code="canceled_during_run")
    assert await dispatcher.cancel_once() is True
    row = await outbox(database)
    assert row.cancel_sent_at is not None
    assert gateway.canceled == [row.run_id]


async def test_reconcile_ignores_late_result_after_cancel(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)

    async with database[0]() as session:
        await WorkOrderService(session).cancel(order_id, actor_id="operator-1")

    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload))
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)
    assert await dispatcher.reconcile_once() is False  # row is CANCELED, not SUBMITTED
    assert (await order(database, order_id)).status is WorkOrderStatus.CANCELED
    assert (await outbox(database)).result is None


async def test_analysis_timeout_fails_work_order(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)

    async with database[0].begin() as session:
        await session.execute(
            update(AgentAnalysisRequest).where(AgentAnalysisRequest.id == row.id).values(
                created_at=datetime.now(UTC) - timedelta(seconds=DISPATCH.analysis_deadline_seconds + 10)
            )
        )
    gateway.snapshot = make_snapshot(row, state=AnalysisState.RUNNING)
    assert await dispatcher.reconcile_once() is True

    row = await outbox(database)
    assert row.status is AnalysisRequestStatus.FAILED
    assert row.last_error_code == "analysis_timeout"
    assert (await order(database, order_id)).status is WorkOrderStatus.FAILED

async def test_crash_after_agent_accepts_retries_same_run_id(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)

    # Simulate a process crash after the service accepted the run but before finalization.
    claim = await dispatcher._claim(AnalysisRequestStatus.PENDING)
    assert claim is not None
    await gateway.submit(AnalysisRequest.model_validate(claim.input_payload))
    async with database[0].begin() as session:
        await session.execute(
            update(AgentAnalysisRequest).values(lease_owner=None, lease_expires_at=None)
        )

    assert await dispatcher.dispatch_once() is True
    assert len(gateway.submitted) == 2
    assert gateway.submitted[0].run_id == gateway.submitted[1].run_id
    assert (await outbox(database)).status is AnalysisRequestStatus.SUBMITTED
    assert (await order(database, order_id)).status is WorkOrderStatus.DIAGNOSING


async def test_crash_after_result_fetch_imports_exactly_once(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload))
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)

    # Simulate a crash between the GET and the import transaction.
    claim = await dispatcher._claim(AnalysisRequestStatus.SUBMITTED)
    assert claim is not None
    await gateway.get(claim.run_id)
    async with database[0].begin() as session:
        await session.execute(
            update(AgentAnalysisRequest).values(lease_owner=None, lease_expires_at=None)
        )

    assert await dispatcher.reconcile_once() is True
    assert await dispatcher.reconcile_once() is False
    stored = await order(database, order_id)
    assert stored.status is WorkOrderStatus.DIAGNOSED
    completed = [event for event in stored.audit_events if event.event_type is AuditEventType.ANALYSIS_COMPLETED]
    assert len(completed) == 1

async def test_control_plane_reads_session_history_through_the_gateway(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload))
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)
    assert await dispatcher.reconcile_once() is True

    gateway.session_payload = {
        "messages": [
            {"role": "assistant", "content": "simulated summary", "run_id": str(row.run_id), "sequence": 1, "created_at": "2026-10-21T12:00:00Z"}
        ],
        "runs": [
            {"run_id": str(row.run_id), "status": "SUCCEEDED", "attempts": 1, "context_version": 1, "created_at": "2026-10-21T12:00:00Z", "finished_at": "2026-10-21T12:00:01Z", "result_version": 1, "error_code": None}
        ],
    }
    from app.work_orders.session_view import load_work_order_session

    async with database[0]() as session:
        payload = await load_work_order_session(session, order_id, gateway)
    assert payload["agent_session_id"] == str(gateway.session_id)
    assert gateway.requested_session == gateway.session_id
    assert payload["messages"][0]["content"] == "simulated summary"
    assert payload["runs"][0]["status"] == "SUCCEEDED"


async def test_session_view_requires_a_bound_agent_session(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    from app.work_orders.session_view import load_work_order_session
    from app.work_orders.service import WorkOrderStateError

    async with database[0]() as session:
        with pytest.raises(WorkOrderStateError):
            await load_work_order_session(session, order_id, gateway)

async def test_concurrent_dispatchers_submit_once(database):
    await seed_context(database)
    gateway = FakeGateway()
    first = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    second = AnalysisDispatcher(database[0], owner="dispatcher-b", settings=DISPATCH, gateway=gateway)

    results = await asyncio.gather(first.dispatch_once(), second.dispatch_once())
    assert sum(results) == 1
    # The SKIP LOCKED lease lets exactly one dispatcher hand the run over.
    assert len(gateway.submitted) == 1
    assert (await outbox(database)).status is AnalysisRequestStatus.SUBMITTED


async def test_concurrent_reconcilers_import_once(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    first = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await first.dispatch_once() is True
    row = await outbox(database)
    result = await MockDiagnosisEngine().run(AnalysisRequest.model_validate(row.input_payload))
    gateway.snapshot = make_snapshot(row, state=AnalysisState.SUCCEEDED, result=result)

    second = AnalysisDispatcher(database[0], owner="dispatcher-b", settings=DISPATCH, gateway=gateway)
    results = await asyncio.gather(first.reconcile_once(), second.reconcile_once())
    assert sum(results) == 1
    stored = await order(database, order_id)
    completed = [event for event in stored.audit_events if event.event_type is AuditEventType.ANALYSIS_COMPLETED]
    assert len(completed) == 1
    assert (await outbox(database)).status is AnalysisRequestStatus.CONFIRMED


async def test_cancel_after_dispatch_reaches_the_service_once(database):
    order_id = await seed_context(database)
    gateway = FakeGateway()
    dispatcher = AnalysisDispatcher(database[0], owner="dispatcher-a", settings=DISPATCH, gateway=gateway)
    assert await dispatcher.dispatch_once() is True
    row = await outbox(database)
    gateway.snapshot = make_snapshot(row, state=AnalysisState.CANCELED, error_code="canceled_before_start")

    async with database[0]() as session:
        await WorkOrderService(session).cancel(order_id, actor_id="operator-1")
    assert (await outbox(database)).status is AnalysisRequestStatus.CANCELED

    assert await dispatcher.cancel_once() is True
    assert len(gateway.canceled) == 1
    assert (await outbox(database)).cancel_sent_at is not None
    # A second loop must not resend the cancel.
    assert await dispatcher.cancel_once() is False
