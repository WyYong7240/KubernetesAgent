"""Real PostgreSQL tests: migrate a private schema, exercise HTTP, then remove it."""

import asyncio
from pathlib import Path
import os
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.db.models import AuditEvent, RootCauseEvent, WorkOrder
from app.main import create_app
from app.models.enums import WorkOrderStatus


pytestmark = pytest.mark.postgres
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def postgres_app():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("TEST_DATABASE_URL must use postgresql+asyncpg")

    # No existing tables are modified: all DDL and test data live in this schema.
    schema = "pr1_test_" + uuid4().hex
    admin_engine = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))

    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.upgrade(config, "head")  # A second startup migration must be a no-op.
        command.check(config)  # ORM metadata must match the migrated database.

    async with admin_engine.begin() as connection:
        await connection.execute(CreateSchema(schema))
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        app = create_app(Settings(environment="development"))
        async with app.router.lifespan_context(app):
            app.state.session_factory = sessions
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                yield client, sessions
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin_engine.dispose()


def event(external_id="postgres-api-001", mode="manual_only"):
    return {
        "schema_version": "1.0",
        "source": "dagger",
        "external_event_id": external_id,
        "occurred_at": "2026-10-19T04:00:00Z",
        "scope": {"cluster": "local-test", "namespace": "default"},
        "root_cause": {"summary": "Simulated connection pool exhaustion", "confidence": 0.87},
        "labels": {"api_key": "do-not-persist"},
        "automation_mode": mode,
    }


async def test_event_round_trip_and_manual_actions(postgres_app):
    client, sessions = postgres_app
    created = await client.post("/api/v1/root-cause-events", json=event())
    assert created.status_code == 201, created.text
    receipt = created.json()
    assert receipt["status"] == "WAITING_MANUAL"
    assert receipt["deduplicated"] is False
    order_id = receipt["work_order_id"]
    duplicate = await client.post("/api/v1/root-cause-events", json=event())
    assert duplicate.status_code == 200
    assert duplicate.json() == {**receipt, "deduplicated": True}

    detail = (await client.get(f"/api/v1/work-orders/{order_id}")).json()
    assert len(detail["audit_events"]) == 3
    assert detail["root_cause_events"][0]["payload"]["labels"]["api_key"] == "[REDACTED]"
    assert (await client.post(f"/api/v1/work-orders/{order_id}/retry")).status_code == 409
    triggered = await client.post(f"/api/v1/work-orders/{order_id}/trigger")
    assert triggered.status_code == 200, triggered.text
    assert triggered.json()["status"] == "QUEUED"
    assert triggered.json()["updated_at"]
    assert (await client.post(f"/api/v1/work-orders/{order_id}/trigger")).status_code == 409
    canceled = await client.post(f"/api/v1/work-orders/{order_id}/cancel")
    assert canceled.status_code == 200, canceled.text
    assert canceled.json()["status"] == "CANCELED"
    assert (await client.post(f"/api/v1/work-orders/{order_id}/trigger")).status_code == 409

    # Confirm actual stored enum values, rather than relying on ORM deserialization.
    async with sessions() as session:
        stored = await session.execute(text("SELECT automation_mode FROM work_orders"))
        assert stored.scalar_one() == "manual_only"
        types = (await session.execute(text("SELECT event_type FROM audit_events"))).scalars().all()
        assert "work_order.created" in types
        assert "work_order.cancellation_requested" in types
        schema = await session.scalar(text("SELECT current_schema()"))

    # A separate application and pool must still retrieve the persisted work order.
    restarted_engine = create_async_engine(
        os.environ["TEST_DATABASE_URL"], connect_args={"server_settings": {"search_path": schema}}
    )
    restarted = create_app(Settings(environment="development"))
    try:
        async with restarted.router.lifespan_context(restarted):
            restarted.state.session_factory = async_sessionmaker(restarted_engine, expire_on_commit=False)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://test") as other:
                assert (await other.get(f"/api/v1/work-orders/{order_id}")).json()["status"] == "CANCELED"
    finally:
        await restarted_engine.dispose()


async def test_concurrent_duplicate_delivery_creates_one_order(postgres_app):
    client, sessions = postgres_app
    responses = await asyncio.gather(*[
        client.post("/api/v1/root-cause-events", json=event("concurrent-001", "auto_triage"))
        for _ in range(6)
    ])
    assert sorted(response.status_code for response in responses) == [200] * 5 + [201]
    assert len({response.json()["work_order_id"] for response in responses}) == 1
    async with sessions() as session:
        assert len((await session.scalars(select(WorkOrder))).all()) == 1
        assert len((await session.scalars(select(RootCauseEvent))).all()) == 1
        assert len((await session.scalars(select(AuditEvent))).all()) == 3


async def test_failed_order_can_retry_but_cannot_use_trigger(postgres_app):
    client, sessions = postgres_app
    receipt = (await client.post("/api/v1/root-cause-events", json=event())).json()
    order_id = receipt["work_order_id"]
    async with sessions.begin() as session:
        order = await session.get(WorkOrder, UUID(order_id))
        order.status = WorkOrderStatus.FAILED  # Simulate a future worker failure.
    assert (await client.post(f"/api/v1/work-orders/{order_id}/trigger")).status_code == 409
    retried = await client.post(f"/api/v1/work-orders/{order_id}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "QUEUED"
    assert retried.json()["attempt_count"] == 1


async def test_unsupported_modes_are_rejected(postgres_app):
    client, _ = postgres_app
    response = await client.post("/api/v1/root-cause-events", json=event(mode="auto_execute_limited"))
    assert response.status_code == 422


async def test_workbench_pagination_filters_and_tied_sorting(postgres_app):
    client, sessions = postgres_app
    assert (await client.get("/api/v1/work-orders/search")).json() == {
        "items": [], "total": 0, "page": 1, "page_size": 12,
    }
    ids = []
    for index in range(5):
        payload = event(f"workbench-{index}", "auto_triage" if index == 4 else "manual_only")
        payload["source"] = "monitor" if index == 3 else "dagger"
        ids.append((await client.post("/api/v1/root-cause-events", json=payload)).json()["work_order_id"])
    async with sessions.begin() as session:
        await session.execute(update(WorkOrder).values(created_at=text("'2026-10-20T00:00:00Z'")))
        # More than one matching event must never duplicate an order in a page/count.
        session.add(RootCauseEvent(
            work_order_id=UUID(ids[0]), source="dagger", external_event_id="additional-event",
            schema_version="1.0", payload={}, payload_hash="0" * 64,
        ))
    pages = [(await client.get(f"/api/v1/work-orders/search?page={page}&page_size=2")).json() for page in (1, 2, 3)]
    assert [page["total"] for page in pages] == [5, 5, 5]
    assert [item["id"] for page in pages for item in page["items"]] == sorted(ids, reverse=True)
    assert (await client.get("/api/v1/work-orders/search?page=20&page_size=2")).json()["total"] == 5
    filtered = (await client.get("/api/v1/work-orders/search?source=DAGGER&status=WAITING_MANUAL")).json()
    assert filtered["total"] == 3
    assert {item["id"] for item in filtered["items"]} == set(ids[:3])
    assert all(item["allowed_actions"] == ["trigger", "cancel"] for item in filtered["items"])
    assert all(item["scope"]["cluster"] == "local-test" for item in filtered["items"])
    assert (await client.get("/api/v1/work-orders/search?source=missing")).json()["total"] == 0
    # PR1 clients still receive the original bare list.
    assert isinstance((await client.get("/api/v1/work-orders")).json(), list)
    for query in ("page=0", "page_size=101", "status=INVALID", "source=" ):
        assert (await client.get(f"/api/v1/work-orders/search?{query}")).status_code == 422


async def test_action_reasons_are_validated_atomic_and_visible(postgres_app):
    client, _ = postgres_app
    order_id = (await client.post("/api/v1/root-cause-events", json=event())).json()["work_order_id"]
    path = f"/api/v1/work-orders/{order_id}"
    for reason in ("", "   ", "x" * 1001):
        assert (await client.post(path + "/trigger", json={"reason": reason})).status_code == 422
    before = (await client.get(path)).json()
    assert before["status"] == "WAITING_MANUAL"
    assert len(before["audit_events"]) == 3
    response = await client.post(path + "/trigger", json={"reason": "  已确认影响范围  "}, headers={"X-Actor-Id": "dev-operator"})
    assert response.status_code == 200
    assert response.json()["allowed_actions"] == ["cancel"]
    assert (await client.post(path + "/trigger", json={"reason": "stale page"})).status_code == 409
    detail = (await client.get(path)).json()
    audits = [item for item in detail["audit_events"] if item["event_type"] == "work_order.manual_triggered"]
    assert len(audits) == 1
    assert audits[0]["actor_id"] == "local-owner"  # Client actor headers never choose identity.
    assert audits[0]["details"]["reason"] == "已确认影响范围"
    assert audits[0]["details"]["request_id"] == response.headers["x-request-id"]
    assert (await client.post(path + "/cancel", json={"reason": "已由其他流程接管"})).status_code == 200
    canceled = (await client.get(path)).json()
    assert canceled["allowed_actions"] == []
    assert any(item["details"].get("reason") == "已由其他流程接管" for item in canceled["audit_events"])


async def test_retry_reason_and_demo_marker(postgres_app):
    client, sessions = postgres_app
    order_id = (await client.post("/api/v1/root-cause-events", json=event())).json()["work_order_id"]
    async with sessions.begin() as session:
        order = await session.get(WorkOrder, UUID(order_id))
        order.status = WorkOrderStatus.ESCALATED
        order.queue_name = "demo:workbench-test"
    path = f"/api/v1/work-orders/{order_id}"
    before = (await client.get(path)).json()
    assert before["is_demo"] is True
    assert before["allowed_actions"] == ["retry"]
    assert (await client.post(path + "/retry", json={"reason": "重新验证演示流程"})).status_code == 200
    detail = (await client.get(path)).json()
    assert detail["attempt_count"] == 1
    assert any(item["details"].get("reason") == "重新验证演示流程" for item in detail["audit_events"])
