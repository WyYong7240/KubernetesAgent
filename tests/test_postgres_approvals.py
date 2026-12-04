"""Approval persistence, permissions, row locking on migrated PostgreSQL."""
import asyncio
from dataclasses import replace
import httpx
import pytest
from sqlalchemy import text, select
from sqlalchemy.exc import DBAPIError
from app.approvals.models import ApprovalEvent, ApprovalState
from test_postgres_worker import database
from test_approvals import (prepared, security, approval_ready, application, request_approval, decision_body, authenticate,
    test_approve_revoke_replay_and_no_execution, test_negative_decision_requires_new_validation,
    test_observation_gates_approval, test_lifecycle_invalidation, test_roles_csrf_scope_and_restart,
    test_automatic_request_is_once_and_does_not_execute, test_unreviewed_reports_and_compensation_are_rejected)

pytestmark=pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]


async def test_concurrent_decisions_and_immutable_history(validation_db,approval_ready):
    app=application(validation_db,approval_ready)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
        url=prefix+f"/approvals/{item['id']}"
        results=await asyncio.gather(client.post(url+"/approve",json=decision_body(item,2)),
            client.post(url+"/reject",json=decision_body(item,2)))
        assert sorted(r.status_code for r in results)==[200,409],[r.text for r in results]
    async with validation_db() as session:
        assert len((await session.scalars(select(ApprovalEvent))).all())==2
    for sql in ("UPDATE approval_requests SET binding='{}'","DELETE FROM approval_requests","TRUNCATE approval_requests CASCADE",
                "UPDATE approval_events SET action='APPROVED'","DELETE FROM approval_events","TRUNCATE approval_events",
                "DELETE FROM approval_states","UPDATE approval_states SET work_order_id=gen_random_uuid()","TRUNCATE approval_states"):
        with pytest.raises(DBAPIError):
            async with validation_db.begin() as session:
                await session.execute(text(sql))


async def test_cancel_during_remote_observation_without_db_lock(validation_db,approval_ready):
    entered,release=asyncio.Event(),asyncio.Event()
    from test_approvals import Observer
    class PausedObserver(Observer):
        async def observe(self,binding):
            entered.set()
            await release.wait()
            return await super().observe(binding)
    app=application(validation_db,approval_ready,observer=PausedObserver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await authenticate(client)
        prefix,item,_=await request_approval(client,approval_ready)
        task=asyncio.create_task(client.post(prefix+f"/approvals/{item['id']}/approve",json=decision_body(item,2)))
        await asyncio.wait_for(entered.wait(),5)
        try:
            canceled=await asyncio.wait_for(client.post(prefix+"/cancel",json={"reason":"cancel during read"}),5)
            assert canceled.status_code==200,canceled.text
        finally:
            release.set()
        assert (await task).status_code==409
