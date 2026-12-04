"""Opt-in observation of an already-applied isolated execution; no compensation writes.

Requires operator-prepared PR11 schema, real health contract and remote configuration.
This is NOT the incident/model diagnosis or failure-compensation acceptance exercise.
"""
import asyncio
import os
import re
from uuid import UUID
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from app.execution.models import ExecutionRun
from app.execution.config import ExecutionSettings
from app.execution.remote import HTTPSExecutor
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue
from app.security.database import validate_runtime_database

pytestmark=[pytest.mark.postgres,pytest.mark.skipif(os.getenv('PR11_LIVE_VERIFICATION')!='1',
    reason='Explicit PR11 live health observation opt-in and isolated schema required')]


async def test_live_health_of_existing_applied_execution():
    schema=os.environ['PR11_ACCEPTANCE_SCHEMA']
    assert re.fullmatch(r'pr11_live_[a-f0-9]{32}',schema)
    execution_id=UUID(os.environ['PR11_ACCEPTANCE_EXECUTION_ID'])
    url=os.environ['PR11_ACCEPTANCE_DATABASE_URL']
    assert url.startswith('postgresql+asyncpg://')
    engine=create_async_engine(url,connect_args={'server_settings':{'search_path':schema}})
    try:
        await validate_runtime_database(engine)
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        async with sessions() as session:
            execution=await session.get(ExecutionRun,execution_id)
            assert execution and execution.status=='APPLIED' and execution.namespace=='k8sagentsystem'
            assert execution.binding['approval_binding']['compensation']=={'kind':'none'},'This harness is read-only at cluster boundary'
            assert not await session.scalar(select(ExecutionRun.id).where(ExecutionRun.active.is_(True),ExecutionRun.id!=execution_id))
        queue=VerificationQueue(sessions,HTTPSExecutor(ExecutionSettings.from_environment()))
        async with asyncio.timeout(1200):
            while True:
                await queue.run_once()
                async with sessions() as session:
                    task=await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==execution_id))
                    if task and task.status in {'COMPLETE','ESCALATED'}:
                        assert task.compensation_attempts==0
                        assert task.status=='COMPLETE',task.result
                        assert task.result['business_health']=='healthy'
                        break
                await asyncio.sleep(2)
    finally:
        await engine.dispose()
