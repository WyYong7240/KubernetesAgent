"""PR11 migration, target locking and immutable evidence on real PostgreSQL."""
import asyncio
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from test_postgres_worker import database
from test_verification_workflow import workflow, execution_ready, security, advance, task_state
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue

pytestmark=pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]


async def test_verification_binding_and_budget_are_protected(database,workflow):
    sessions=database[0]
    for statement in ("UPDATE verification_runs SET binding='{}'", "DELETE FROM verification_runs",
                      "TRUNCATE verification_runs", "UPDATE verification_runs SET execution_id=id"):
        with pytest.raises(DBAPIError):
            async with sessions.begin() as session:await session.execute(text(statement))
    async with sessions.begin() as session:
        await session.execute(text("UPDATE verification_runs SET compensation_attempts=1"))
    with pytest.raises(DBAPIError):
        async with sessions.begin() as session:
            await session.execute(text("UPDATE verification_runs SET compensation_attempts=0"))


async def test_concurrent_verification_claims_only_deliver_once(database,workflow):
    sessions,_,_,_,clock,*_=workflow
    calls=[]
    class Slow:
        async def verify(self,*args):
            calls.append(args)
            await asyncio.sleep(.1)
    clock[0]+=__import__('datetime').timedelta(seconds=60)
    workers=[VerificationQueue(sessions,Slow()) for _ in range(2)]
    await asyncio.gather(*(worker.run_once() for worker in workers))
    assert len(calls)==1


async def test_verification_resumes_to_health_on_postgres(database,workflow):
    for _ in range(15):await advance(workflow)
    task,run,order=await task_state(workflow)
    assert task.status=='COMPLETE' and not run.active
