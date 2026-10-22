"""The work-order detail API exposes the immutable context and handover intent."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.work_orders import detail_response
from app.db import models  # noqa: F401 - register mappings
from app.db.base import Base
from app.db.models import AgentAnalysisRequest, FaultContext
from app.models.api import RootCauseEventCreate
from app.models.enums import AnalysisRequestStatus, AutomationMode, ContextCompleteness
from app.work_orders.service import WorkOrderService


@pytest.fixture
async def session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session
    await engine.dispose()


def event() -> RootCauseEventCreate:
    return RootCauseEventCreate(
        source="dagger",
        external_event_id="api-001",
        occurred_at=datetime(2026, 10, 21, tzinfo=UTC),
        automation_mode=AutomationMode.AUTO_TRIAGE,
        scope={
            "cluster": "cluster-test",
            "namespace": "social-network",
            "workload": {"kind": "Deployment", "name": "compose-post-service"},
        },
        root_cause={"summary": "connection pool exhausted", "confidence": 0.8},
    )


async def test_detail_without_context_is_unchanged(session: AsyncSession) -> None:
    _, order, _ = await WorkOrderService(session).ingest_event(event())
    detail = detail_response(await WorkOrderService(session).get_work_order(order.id))
    assert detail.context is None
    assert detail.analysis_request is None
    assert detail.root_cause_events
    assert detail.analysis_generation == 0

async def test_detail_exposes_context_evidence_and_handover(session: AsyncSession) -> None:
    _, order, _ = await WorkOrderService(session).ingest_event(event())
    order.analysis_generation = 1
    context = FaultContext(
        work_order_id=order.id,
        version=1,
        completeness=ContextCompleteness.PARTIAL,
        collector_version="pr4-1",
        lease_generation=1,
        cluster="cluster-test",
        namespace="social-network",
        workload_kind="Deployment",
        workload_name="compose-post-service",
        workload_uid="uid-1",
        workload_resource_version="42",
        context_hash="a" * 64,
        payload={"schema_version": "fault-context/1", "pods": {"count": 3, "items": []}},
        evidence=[
            {
                "id": "ev-1",
                "source": "k8s_mcp",
                "operation": "resources_get",
                "status": "ok",
                "duration_ms": 12,
                "bytes": 100,
            }
        ],
        errors=[{"code": "prometheus_timeout", "source": "prometheus", "operation": "pod_ready", "retryable": True}],
        collected_at=datetime(2026, 10, 21, 12, 0, tzinfo=UTC),
    )
    session.add(context)
    await session.flush()
    run_id = uuid4()
    session.add(
        AgentAnalysisRequest(
            work_order_id=order.id,
            fault_context_id=context.id,
            run_id=run_id,
            attempt_count=0,
            analysis_generation=1,
            context_version=1,
            context_hash=context.context_hash,
            input_hash="b" * 64,
            input_payload={"schema_version": "agent-analysis-request/1"},
            status=AnalysisRequestStatus.PENDING,
        )
    )
    await session.commit()

    detail = detail_response(await WorkOrderService(session).get_work_order(order.id))
    assert detail.context is not None
    assert detail.context.version == 1
    assert detail.context.completeness is ContextCompleteness.PARTIAL
    assert detail.context.workload == {
        "kind": "Deployment",
        "name": "compose-post-service",
        "uid": "uid-1",
        "resource_version": "42",
    }
    assert detail.context.evidence[0].operation == "resources_get"
    assert detail.context.errors[0]["code"] == "prometheus_timeout"
    assert detail.analysis_request is not None
    assert detail.analysis_request.status is AnalysisRequestStatus.PENDING
    assert detail.analysis_request.context_version == 1
    assert detail.analysis_request.run_id == run_id
    assert detail.analysis_generation == 1
