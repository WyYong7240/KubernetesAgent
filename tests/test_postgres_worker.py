"""PR2 safety properties against isolated, Alembic-created PostgreSQL schemas."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.db.models import AuditEvent, WorkOrder
from app.main import create_app
from app.models.enums import AuditEventType, WorkOrderStatus
from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import ContextClaim, DemoHandler, DemoResult
from app.work_orders.queue import ContextQueue, LeaseLostError
from app.work_orders.service import WorkOrderService
from app.work_orders.worker import ContextWorker
from test_work_order_persistence import event_payload


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
FAST = WorkerSettings(
    lease_seconds=0.5, heartbeat_seconds=0.05, max_processing_seconds=2,
    poll_seconds=0.01, shutdown_seconds=0.05, max_auto_retries=1,
    retry_base_seconds=0.01, retry_max_seconds=0.05,
)


@pytest.fixture
async def database(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for PostgreSQL Worker and migration tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")
    schema = "pr2_test_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    target = getattr(request, "param", "head")

    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, target)
        command.upgrade(config, target)
        if target == "head":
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


async def seed(database, *, queue_name=None, mode="auto_triage"):
    sessions = database[0]
    queue_name = queue_name or "demo:" + uuid4().hex
    async with sessions() as session:
        _, order, _ = await WorkOrderService(session).ingest_event(
            event_payload(external_event_id=uuid4().hex, mode=mode), queue_name=queue_name,
        )
    return order.id, queue_name


def queue(database, queue_name, owner="worker-a", settings=FAST):
    return ContextQueue(database[0], owner=owner, handler_key=DemoHandler.key, queue_name=queue_name, settings=settings)


async def stored(database, order_id):
    async with database[0]() as session:
        return await WorkOrderService(session).get_work_order(order_id)


async def expire(database, order_id, *, deadline=False):
    values = {"lease_expires_at": func.clock_timestamp() - timedelta(seconds=1)}
    if deadline:
        values["processing_deadline_at"] = func.clock_timestamp() - timedelta(seconds=1)
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == order_id).values(**values))


async def make_due(database, order_id):
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == order_id).values(
            next_run_at=func.clock_timestamp() - timedelta(seconds=1),
        ))


async def test_two_workers_compete_for_one_lease(database):
    order_id, pool = await seed(database)
    claims = await asyncio.gather(queue(database, pool).claim(), queue(database, pool, "worker-b").claim())
    assert sum(claim is not None for claim in claims) == 1
    order = await stored(database, order_id)
    assert order.status is WorkOrderStatus.PROCESSING
    assert order.lease_generation == 1
    assert order.attempt_count == order.auto_retry_count == 0
    assert sum(event.event_type is AuditEventType.WORKER_CLAIMED for event in order.audit_events) == 1


async def test_skip_locked_does_not_block_other_due_orders(database):
    first, pool = await seed(database)
    second, _ = await seed(database, queue_name=pool)
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == first).values(priority=0))
    async with database[0].begin() as blocker:
        await blocker.scalar(select(WorkOrder).where(WorkOrder.id == first).with_for_update())
        claim = await asyncio.wait_for(queue(database, pool).claim(), timeout=2)
        assert claim.work_order_id == second
    assert (await queue(database, pool, "worker-b").claim()).work_order_id == first


async def test_only_due_queued_work_in_the_selected_pool_can_be_claimed(database):
    _, pool = await seed(database, mode="manual_only")
    future, _ = await seed(database, queue_name=pool)
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == future).values(
            next_run_at=func.clock_timestamp() + timedelta(days=1),
        ))
    for status in (WorkOrderStatus.WAITING_MANUAL, WorkOrderStatus.FAILED, WorkOrderStatus.CANCELED,
                   WorkOrderStatus.RESOLVED, WorkOrderStatus.ESCALATED, WorkOrderStatus.ROLLED_BACK,
                   WorkOrderStatus.PENDING_APPROVAL, WorkOrderStatus.EXECUTING, WorkOrderStatus.VERIFYING):
        order_id, _ = await seed(database, queue_name=pool)
        async with database[0].begin() as session:
            await session.execute(update(WorkOrder).where(WorkOrder.id == order_id).values(status=status))
    await seed(database)  # Another pool's due work must remain untouched.
    assert await queue(database, pool).claim() is None


async def test_expired_lease_cannot_renew_fail_or_complete_even_before_recovery(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool)
    claim = await worker_queue.claim()
    await expire(database, order_id)
    for operation in (worker_queue.renew(claim), worker_queue.complete(claim, DemoResult()),
                      worker_queue.fail(claim, code="temporary", retryable=True)):
        with pytest.raises(LeaseLostError):
            await operation
    order = await stored(database, order_id)
    assert order.status is WorkOrderStatus.PROCESSING
    assert order.auto_retry_count == 0


async def test_recovery_increments_generation_and_rejects_old_results(database):
    order_id, pool = await seed(database)
    first_queue = queue(database, pool)
    first = await first_queue.claim()
    await expire(database, order_id)
    # Reuse the owner name: fencing must depend on generation, not just owner.
    second_queue = queue(database, pool, first.owner)
    assert await second_queue.recover_expired() == 1
    recovering = await stored(database, order_id)
    assert recovering.lease_owner is recovering.lease_expires_at is None
    assert recovering.auto_retry_count == 1
    assert recovering.attempt_count == 0
    assert recovering.audit_events[-1].event_type is AuditEventType.LEASE_RECOVERED
    await make_due(database, order_id)
    second = await second_queue.claim()
    assert second.generation == first.generation + 1
    for operation in (first_queue.complete(first, DemoResult()), first_queue.renew(first)):
        with pytest.raises(LeaseLostError):
            await operation
    await second_queue.complete(second, DemoResult())
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.ESCALATED
    assert final.audit_events[-1].details["business_analysis_performed"] is False


async def test_crash_recovery_budget_is_bounded_and_manual_retry_resets_only_retry_count(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool)
    for _ in range(2):
        await worker_queue.claim()
        await expire(database, order_id)
        assert await worker_queue.recover_expired() == 1
        await make_due(database, order_id)
    failed = await stored(database, order_id)
    assert failed.status is WorkOrderStatus.FAILED
    assert failed.auto_retry_count == 1 and failed.lease_generation == 2
    assert failed.audit_events[-1].details["retry_exhausted"] is True
    app = create_app(Settings(environment="test"))
    async with app.router.lifespan_context(app):
        app.state.session_factory = database[0]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.post(f"/api/v1/work-orders/{order_id}/retry")
            assert response.status_code == 200
            retried = response.json()
            assert retried["attempt_count"] == 1 and retried["auto_retry_count"] == 0
            assert retried["lease_generation"] == 2 and retried["last_error_code"] is None
    assert (await worker_queue.claim()).generation == 3


async def test_worker_transient_failure_backs_off_then_demo_completes(database):
    order_id, pool = await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=DemoHandler("transient"), queue_name=pool, settings=FAST)
    assert await worker.run_once()
    retrying = await stored(database, order_id)
    assert retrying.status is WorkOrderStatus.QUEUED
    assert retrying.next_run_at is not None and retrying.last_error_code == "demo_transient"
    assert retrying.audit_events[-1].event_type is AuditEventType.AUTO_RETRY_SCHEDULED
    await make_due(database, order_id)
    assert await worker.run_once()
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.ESCALATED
    assert final.attempt_count == 0 and final.auto_retry_count == 1
    assert final.lease_owner is None


async def test_worker_permanent_error_does_not_retry(database):
    order_id, pool = await seed(database)
    worker = ContextWorker(database[0], owner="worker-a", handler=DemoHandler("permanent"), queue_name=pool, settings=FAST)
    await worker.run_once()
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.FAILED
    assert final.auto_retry_count == 0 and final.last_error_code == "demo_permanent"
    assert final.audit_events[-1].event_type is AuditEventType.WORKER_FAILED


async def test_heartbeat_extends_lease_without_extending_maximum_deadline(database):
    order_id, pool = await seed(database)
    # Generous margins: the assertion is "heartbeat happened", not scheduler precision.
    settings = replace(FAST, lease_seconds=1.0, heartbeat_seconds=0.1, max_processing_seconds=10)
    worker = ContextWorker(database[0], owner="worker-a", handler=DemoHandler(delay_seconds=3.0), queue_name=pool, settings=settings)
    await worker.run_once()
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.ESCALATED
    assert any(event.event_type is AuditEventType.LEASE_RENEWED for event in final.audit_events)


async def test_renewal_is_capped_at_the_persisted_deadline(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool)
    claim = await worker_queue.claim()
    async with database[0].begin() as session:
        await session.execute(update(WorkOrder).where(WorkOrder.id == order_id).values(
            processing_deadline_at=func.clock_timestamp() + timedelta(seconds=0.2),
        ))
    expires = await worker_queue.renew(claim)
    order = await stored(database, order_id)
    assert expires == order.processing_deadline_at
    assert order.processing_deadline_at < claim.deadline


async def test_unexpected_handler_errors_are_bounded_without_persisting_exception_text(database):
    order_id, pool = await seed(database)

    class BrokenHandler(DemoHandler):
        async def prepare(self, claim):
            raise RuntimeError("password=must-never-be-audited")

    worker = ContextWorker(database[0], owner="worker-a", handler=BrokenHandler(), queue_name=pool,
                           settings=replace(FAST, max_auto_retries=0))
    await worker.run_once()
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.FAILED
    assert final.last_error_code == "handler_exception"
    assert "must-never-be-audited" not in str([event.details for event in final.audit_events])


async def test_maximum_processing_timeout_is_durable_despite_heartbeats(database):
    order_id, pool = await seed(database)
    # Allow real LAN database renewal round trips while keeping the processing
    # deadline finite and longer than one lease, so heartbeats cannot extend it.
    settings = replace(FAST, lease_seconds=1.5, heartbeat_seconds=0.05, max_processing_seconds=2.5, max_auto_retries=0)
    worker = ContextWorker(database[0], owner="worker-a", handler=DemoHandler("timeout"), queue_name=pool, settings=settings)
    await asyncio.wait_for(worker.run_once(), timeout=8)
    await worker.queue.recover_expired()
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.FAILED
    assert final.last_error_code == "processing_timeout"
    assert final.audit_events[-1].details["retry_exhausted"] is True


async def test_cancel_holding_row_lock_wins_over_a_waiting_result(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool)
    claim = await worker_queue.claim()
    locked, release = asyncio.Event(), asyncio.Event()

    class HeldCancellation(WorkOrderService):
        async def _get_work_order_for_update(self, work_order_id):
            order = await super()._get_work_order_for_update(work_order_id)
            locked.set()
            await release.wait()
            return order

    async def cancel():
        async with database[0]() as session:
            return await HeldCancellation(session).cancel(order_id, "operator")

    cancel_task = asyncio.create_task(cancel())
    await asyncio.wait_for(locked.wait(), timeout=2)
    completion = asyncio.create_task(worker_queue.complete(claim, DemoResult()))
    await asyncio.sleep(0.03)
    release.set()
    assert (await cancel_task).status is WorkOrderStatus.CANCELED
    with pytest.raises(LeaseLostError):
        await completion
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.CANCELED
    assert final.next_run_at is final.lease_owner is final.processing_deadline_at is None
    with pytest.raises(LeaseLostError):
        await worker_queue.renew(claim)


async def test_lease_expiring_while_waiting_for_lock_is_not_accepted(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool, settings=replace(FAST, lease_seconds=0.15))
    claim = await worker_queue.claim()
    async with database[0].begin() as blocker:
        await blocker.scalar(select(WorkOrder).where(WorkOrder.id == order_id).with_for_update())
        completion = asyncio.create_task(worker_queue.complete(claim, DemoResult()))
        await asyncio.sleep(0.25)
    with pytest.raises(LeaseLostError):
        await completion
    assert (await stored(database, order_id)).status is WorkOrderStatus.PROCESSING


async def test_result_hook_writes_rollback_if_lease_expires_during_persistence(database):
    order_id, pool = await seed(database)
    worker_queue = queue(database, pool, settings=replace(FAST, lease_seconds=0.15))
    claim = await worker_queue.claim()

    class SlowResult(DemoResult):
        async def persist(self, session, order):
            session.add(AuditEvent(work_order_id=order.id, event_type=AuditEventType.STATUS_CHANGED,
                                   actor_type="test", details={"must_rollback": True}))
            await session.flush()
            await asyncio.sleep(0.25)

    with pytest.raises(LeaseLostError):
        await worker_queue.complete(claim, SlowResult())
    final = await stored(database, order_id)
    assert final.status is WorkOrderStatus.PROCESSING
    assert not any(event.details.get("must_rollback") for event in final.audit_events)


async def test_no_handler_does_not_claim_or_recover_real_work(database):
    order_id, _ = await seed(database, queue_name="context")
    worker = ContextWorker(database[0], owner="disabled")
    assert await worker.run_once() is False
    await worker.run(asyncio.Event())
    assert (await stored(database, order_id)).status is WorkOrderStatus.QUEUED


async def test_cancel_does_not_wait_for_remote_preparation_and_stale_return_is_rejected(database):
    order_id, pool = await seed(database)
    entered, finish = asyncio.Event(), asyncio.Event()

    class ControlledHandler(DemoHandler):
        async def prepare(self, claim):
            entered.set()
            await finish.wait()
            return DemoResult()

    worker = ContextWorker(database[0], owner="worker-a", handler=ControlledHandler(), queue_name=pool, settings=FAST)
    task = asyncio.create_task(worker.run_once())
    await asyncio.wait_for(entered.wait(), 2)
    async with database[0]() as session:
        canceled = await asyncio.wait_for(WorkOrderService(session).cancel(order_id, "operator"), 2)
        assert canceled.status is WorkOrderStatus.CANCELED
    finish.set()
    await task
    assert (await stored(database, order_id)).status is WorkOrderStatus.CANCELED


@pytest.mark.parametrize("finish_within_grace", [True, False])
async def test_graceful_shutdown_finishes_or_requeues_inflight_work(database, finish_within_grace):
    order_id, pool = await seed(database)
    entered = asyncio.Event()

    class ShutdownHandler(DemoHandler):
        async def prepare(self, claim):
            entered.set()
            if finish_within_grace:
                await asyncio.sleep(0.03)
                return DemoResult()
            await asyncio.Event().wait()

    # Successful completion includes several real database round trips. Keep its
    # lease/deadline/grace above LAN latency; the short cancellation branch still
    # exercises grace expiry without waiting for the handler to finish.
    settings = replace(FAST, lease_seconds=5 if finish_within_grace else FAST.lease_seconds,
        max_processing_seconds=8 if finish_within_grace else FAST.max_processing_seconds,
        shutdown_seconds=3 if finish_within_grace else 0.03)
    worker = ContextWorker(database[0], owner="worker-a", handler=ShutdownHandler(), queue_name=pool, settings=settings)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    await asyncio.wait_for(entered.wait(), 2)
    stop.set()
    await asyncio.wait_for(task, 8 if finish_within_grace else 3)
    final = await stored(database, order_id)
    assert final.lease_owner is None
    if finish_within_grace:
        assert final.status is WorkOrderStatus.ESCALATED
    else:
        assert final.status is WorkOrderStatus.QUEUED
        assert final.last_error_code == "worker_shutdown" and final.auto_retry_count == 1


async def test_real_worker_process_killed_then_another_worker_recovers(database):
    order_id, pool = await seed(database)
    env = {**os.environ, "PR2_TEST_SCHEMA": database[2], "PR2_TEST_QUEUE": pool}
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "worker_process.py")], cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        ready = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=10)
        assert ready.strip() == "CLAIMED", "Child Worker did not reach its claimed-task barrier"
        claimed = await stored(database, order_id)
        stale = ContextClaim(
            order_id, claimed.lease_owner, claimed.lease_generation, claimed.lease_handler, pool,
            claimed.attempt_count, claimed.auto_retry_count, claimed.lease_started_at,
            claimed.processing_deadline_at, (),
        )
        process.kill()
        await asyncio.to_thread(process.communicate, timeout=5)
        replacement = queue(database, pool, "replacement")
        # Wait for actual DB lease expiry, not a fixed workstation-clock delay.
        async with asyncio.timeout(5):
            while not await replacement.recover_expired():
                await asyncio.sleep(0.05)
        await make_due(database, order_id)
        current = await replacement.claim()
        assert current.generation == stale.generation + 1
        with pytest.raises(LeaseLostError):
            await replacement.complete(stale, DemoResult())
        await replacement.complete(current, DemoResult())
        assert (await stored(database, order_id)).status is WorkOrderStatus.ESCALATED
    finally:
        if process.poll() is None:
            process.kill()
        await asyncio.to_thread(process.communicate, timeout=5)


@pytest.mark.parametrize("database", ["20261019_0001"], indirect=True)
async def test_previous_revision_data_survives_upgrade(database):
    _, engine, _, config = database
    order_id = uuid4()
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO work_orders (id, status, automation_mode, attempt_count, next_run_at) "
            "VALUES (:id, 'QUEUED', 'auto_triage', 2, clock_timestamp())"
        ), {"id": order_id})

    def upgrade(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.check(config)

    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    order = await stored(database, order_id)
    assert order.attempt_count == 2
    assert order.auto_retry_count == order.lease_generation == 0
    assert order.queue_name == "context" and order.lease_owner is None


async def test_downgrade_does_not_delete_immutable_worker_audits(database):
    _, pool = await seed(database)
    await queue(database, pool).claim()
    _, engine, _, config = database

    def downgrade(connection):
        config.attributes["connection"] = connection
        command.downgrade(config, "20261019_0001")

    with pytest.raises(RuntimeError, match="Worker audits exist"):
        async with engine.begin() as connection:
            await connection.run_sync(downgrade)
    async with database[0]() as session:
        # The whole downgrade command rolls back, so the database stays at the current head.
        head = ScriptDirectory.from_config(config).get_current_head()
        assert await session.scalar(text("SELECT version_num FROM alembic_version")) == head
