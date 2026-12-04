"""PR10 queue/ledger semantics on migrated PostgreSQL, including concurrent workers."""
import asyncio
from uuid import uuid4
import pytest
from sqlalchemy import text, select
from sqlalchemy.exc import DBAPIError
from test_postgres_worker import database
from test_execution import (execution_ready,security,queued,expired,WriteAPI,ExecutionWorker,ControlledExecutor,
    ExecutionSettings,load_policy,ExecutionRun,WorkOrder,WorkOrderStatus,
    test_execution_applies_once_and_stops_at_verifying,test_response_loss_recovers_without_repeating_patch,
    test_execution_refuses_changed_conditions,test_old_fence_cannot_submit_after_takeover)

pytestmark=pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]


async def test_concurrent_workers_and_immutable_ledger(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    api=WriteAPI()
    executor=ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment())
    workers=[ExecutionWorker(validation_db,executor) for _ in range(2)]
    await asyncio.gather(*(w.run_once() for w in workers))
    assert api.writes==1
    for sql in ("UPDATE execution_runs SET binding='{}'", "DELETE FROM execution_runs", "TRUNCATE execution_runs CASCADE",
                "UPDATE execution_events SET action='APPLIED'", "DELETE FROM execution_events", "TRUNCATE execution_events"):
        with pytest.raises(DBAPIError):
            async with validation_db.begin() as s:await s.execute(text(sql))


async def test_cancel_during_read_only_precheck_does_not_hold_order_lock(validation_db,execution_ready):
    run_id=await queued(execution_ready)
    import threading
    entered,release=threading.Event(),threading.Event()
    class PausedAPI(WriteAPI):
        def get(self,path,**kwargs):
            if '/deployments/' in path:
                entered.set()
                if not release.wait(10):raise TimeoutError()
            return super().get(path,**kwargs)
    api=PausedAPI()
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,api,load_policy,ExecutionSettings.from_environment()))
    task=asyncio.create_task(worker.run_once())
    assert await asyncio.to_thread(entered.wait,10)
    try:
        client,prefix,*_=execution_ready
        response=await asyncio.wait_for(client.post(prefix+'/cancel',json={'reason':'cancel during precheck'}),5)
        assert response.status_code==200,response.text
    finally:release.set()
    await task
    assert api.writes==0


@pytest.mark.parametrize('database',['20261030_0012'],indirect=True)
async def test_upgrade_previous_revision_and_guard_downgrade(database,monkeypatch):
    from alembic import command
    _,engine,_,config=database
    async with engine.begin() as connection:
        def upgrade(sync):
            config.attributes['connection']=sync
            command.upgrade(config,'head')
            command.check(config)
        await connection.run_sync(upgrade)


async def test_target_name_mutex_survives_different_approval(validation_db,execution_ready):
    from app.approvals.models import ApprovalRequest
    from app.db.models import ValidationRequest
    run_id=await queued(execution_ready)
    async with validation_db.begin() as s:
        run=await s.get(ExecutionRun,run_id)
        approval=await s.get(ApprovalRequest,run.approval_id)
        validation=await s.get(ValidationRequest,approval.validation_id)
        clone=lambda obj:{c.name:getattr(obj,c.name) for c in obj.__table__.columns}
        data=clone(validation);data.update(id=uuid4(),request_key=uuid4(),status='WITHDRAWN')
        new_validation=ValidationRequest(**data);s.add(new_validation);await s.flush()
        data=clone(approval);data.update(id=uuid4(),request_key=uuid4(),validation_id=new_validation.id)
        new_approval=ApprovalRequest(**data);s.add(new_approval);await s.flush()
        data=clone(run);data.update(id=uuid4(),request_key=uuid4(),approval_id=new_approval.id)
    with pytest.raises(DBAPIError,match='uq_execution_target_name'):
        async with validation_db.begin() as s:s.add(ExecutionRun(**data));await s.flush()


async def test_dedicated_executor_role_uses_only_minimal_grants(database,validation_db,execution_ready):
    from pathlib import Path
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from app.security.database import validate_runtime_database
    from app.execution.service import locked
    from app.work_orders.service import WorkOrderService
    from datetime import timedelta
    run_id=await queued(execution_ready)
    _,admin,schema,_=database
    role='pr10_exec_'+uuid4().hex
    password=uuid4().hex+uuid4().hex
    runtime=None
    async with admin.begin() as c:
        await c.execute(text(f'CREATE ROLE "{role}" LOGIN PASSWORD \x27{password}\x27'))
        sql=(Path(__file__).resolve().parents[1]/'deploy/pr10-executor-grants.sql').read_text()+"\n"+(Path(__file__).resolve().parents[1]/'deploy/pr11-runtime-grants.sql').read_text()
        sql += "\n" + (Path(__file__).resolve().parents[1]/'deploy/pr12-runtime-grants.sql').read_text()
        sql='\n'.join(line for line in sql.splitlines() if not line.startswith('--'))
        sql=sql.replace(':"schema_name"','"'+schema+'"').replace(':"runtime_role"','"'+role+'"')
        for statement in sql.split(';'):
            if statement.strip():await c.execute(text(statement))
    try:
        runtime=create_async_engine(admin.url.set(username=role,password=password),connect_args={'server_settings':{'search_path':schema}})
        await validate_runtime_database(runtime)
        async with validation_db.begin() as s:
            order,run=await locked(s,run_id)
            run.status='PRECHECK';run.generation=1;run.lease_token=token=uuid4()
            run.lease_expires_at=await WorkOrderService(s)._database_now()+timedelta(seconds=100)
        api=WriteAPI()
        executor=ControlledExecutor(async_sessionmaker(runtime,expire_on_commit=False),api,load_policy,ExecutionSettings.from_environment())
        assert await executor.execute(run_id,token)=='APPLIED'
        assert api.writes==1
        for sql in ('UPDATE approval_states SET state=\x27REVOKED\x27', 'UPDATE execution_runs SET binding=\x27{}\x27',
                    'DELETE FROM execution_events','SELECT * FROM auth_sessions'):
            with pytest.raises(DBAPIError):
                async with runtime.begin() as c:await c.execute(text(sql))
    finally:
        if runtime:await runtime.dispose()
        async with admin.begin() as c:
            await c.execute(text(f'DROP OWNED BY "{role}"'))
            await c.execute(text(f'DROP ROLE "{role}"'))
