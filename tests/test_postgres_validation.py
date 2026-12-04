"""Repeat validation scenarios on migrated PostgreSQL, including real row locks."""
import asyncio
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from dataclasses import replace
from uuid import uuid4
import httpx
from app.core.config import Settings
from app.db.models import RootCauseEvent
from app.main import create_app
from test_pr7_security import security, authenticate
from test_postgres_worker import database
from test_validation_remote import (wire, pki,
    test_api_worker_mtls_two_stage_and_remote_failure_resubmission)
from test_validation import (prepared, enqueue, PassingAdapter, ValidationWorker,
    test_unconfigured_blocks_without_business_success,
    test_manual_stages_and_idempotent_submission,
    test_withdraw_fences_late_result_and_blocks_plan_replacement,
    test_recovered_lease_rejects_previous_attempt,
    test_invalid_adapter_never_passes,
    test_takeover_stops_next_stage_then_resume_automatic,
    test_multi_candidate_does_not_autoselect,
    test_expired_plan_never_enters_adapter,
    test_cancel_invalidates_running_validation,
    test_discussion_can_continue_after_sandbox_without_replacing_plan,
    test_validation_does_not_inherit_diagnostic_namespace_scope,
    test_validation_api_submits_lists_and_checks_input)

pytestmark = pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]


async def test_concurrent_claim_and_immutable_history(validation_db, prepared):
    await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db)
    claims = await asyncio.gather(worker.claim(), worker.claim())
    assert sum(c is not None for c in claims) == 1
    claim = next(c for c in claims if c)
    assert await worker.finish(*claim, await PassingAdapter().validate(claim[0]))
    for sql in ("UPDATE validation_reports SET outcome='failed'", "DELETE FROM validation_reports",
                "UPDATE validation_requests SET binding='{}'", "DELETE FROM validation_requests"):
        with pytest.raises(DBAPIError, match="immutable|append-only"):
            async with validation_db.begin() as session:
                await session.execute(text(sql))


async def test_validation_routes_enforce_identity_roles_scope_and_csrf(validation_db, prepared, security):
    async with validation_db.begin() as session:
        session.add(RootCauseEvent(work_order_id=prepared[0], source="dagger", external_event_id=uuid4().hex,
            schema_version="1.0", payload={"scope":{"cluster":"test-cluster","namespace":"social-network"}}, payload_hash="d"*64))
    payload = {"request_id":str(uuid4()), "plan_version":1,"plan_hash":"a"*64,"control_revision":1,"reason":"test authorization"}
    for roles, namespaces, read_status, write_status in [
        (("viewer",), ("social-network",), 200, 403),
        (("viewer","operator"), ("other",), 404, 404),
        (("viewer","operator"), ("social-network",), 200, 202),
    ]:
        config = replace(security, cluster="test-cluster", namespaces=namespaces, roles=roles)
        app = create_app(Settings(), security=config)
        app.state.session_factory = validation_db
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            prefix = f"/api/v1/work-orders/{prepared[0]}"
            assert (await client.get(prefix+"/validations")).status_code == 401
            await authenticate(client)
            assert (await client.get(prefix+"/validations")).status_code == read_status
            assert (await client.post(prefix+f"/plans/{prepared[1]}/validate",json=payload)).status_code == write_status
            assert (await client.post(prefix+f"/plans/{prepared[1]}/validate",json=payload,
                headers={"X-CSRF-Token":"invalid"})).status_code == 403
