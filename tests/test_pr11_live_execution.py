"""Opt-in real PR11 API/Worker/executor/health exercise on one prepared schema.

Uses a hand-authored candidate: this does not validate model diagnosis or prove
that scaling fixes a business incident. Keeps durable evidence after the run.
"""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import time

from dotenv import dotenv_values
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

import test_execution_live as live
from app.db.models import WorkOrder
from app.execution.config import ExecutionSettings
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.remote import HTTPSExecutor
from app.models.enums import WorkOrderStatus
from app.security.config import SecuritySettings
from app.security.database import validate_runtime_database
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue

PRIVATE = Path.home()/'.k8sagent/pr11-acceptance'
pytestmark = [pytest.mark.postgres, pytest.mark.skipif(os.getenv('PR11_LIVE_EXECUTION') != '1',
    reason='Explicit PR11 live isolated write opt-in required')]


@pytest.fixture
async def database():
    state = json.loads((PRIVATE/'state.json').read_text())
    assert re.fullmatch(r'pr11_live_[a-f0-9]{32}', state['schema'])
    engine = create_async_engine((PRIVATE/'api-url').read_text().strip(), hide_parameters=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        await validate_runtime_database(engine)
        async with sessions() as session:
            assert not await session.scalar(select(ExecutionRun.id).limit(1)), 'Retain existing session evidence'
        yield sessions, engine, state['schema'], None
    finally:
        await engine.dispose()


@pytest.fixture
def security(monkeypatch):
    v = dotenv_values(PRIVATE/'control.env')
    for k, value in v.items():
        if k != 'OPERATION_POLICY_FILE':
            monkeypatch.setenv(k, value)
    for k, value in {'EXECUTION_TEST_ENABLED':'true', 'EXECUTION_ALLOWED_NAMESPACES':'k8sagentsystem',
        'EXECUTION_ALLOWED_TARGETS':'pr10-test-web', 'EXECUTION_URL':'https://127.0.0.1:19445/v1/execute',
        'EXECUTION_CERT_DIR':str(Path.home()/'.k8sagent/pr10-acceptance'),
        'PR10_LIVE_ACTION':'scale', 'PR10_LIVE_SCENARIO':'normal'}.items():
        monkeypatch.setenv(k, value)
    return SecuritySettings(password_hash=v['AUTH_PASSWORD_HASH'], cluster=v['AUTH_CLUSTER_ID'],
        namespaces=('k8sagentsystem',), origins=('http://127.0.0.1:5173',),
        secure_cookie=False, service_token='s'*48, dagger_keys=(('key-1','d'*48),))


async def test_real_api_execution_and_continuous_health(database, monkeypatch, security):
    sessions = database[0]
    execution_id = None
    try:
        # Real context, sandbox, dry-run, exact approval and durable execution Worker.
        await live.test_live_manual_api_to_executor_applied(database, monkeypatch, False, security)
        async with sessions() as session:
            execution = await session.scalar(select(ExecutionRun))
            execution_id = execution.id
            assert execution.binding['approval_binding']['compensation'] == {'kind':'none'}
        queue = VerificationQueue(sessions, HTTPSExecutor(ExecutionSettings.from_environment()))
        until = time.monotonic()+900
        while time.monotonic() < until:
            await queue.run_once()
            async with sessions() as session:
                task = await session.scalar(select(VerificationRun).where(VerificationRun.execution_id == execution_id))
                if task and task.status in {'COMPLETE', 'ESCALATED'}:
                    execution = await session.get(ExecutionRun, execution_id)
                    order = await session.get(WorkOrder, execution.work_order_id)
                    assert task.status == 'COMPLETE', task.result
                    assert task.result['business_health'] == 'healthy'
                    assert task.compensation_attempts == 0
                    assert order.status == WorkOrderStatus.RESOLVED and not execution.active
                    break
            await asyncio.sleep(2)
        else:
            pytest.fail('Real continuous health deadline exceeded; ledger retained')
    finally:
        async with sessions() as session:
            execution = await session.scalar(select(ExecutionRun))
            if execution:
                order = await session.get(WorkOrder, execution.work_order_id)
                task = await session.scalar(select(VerificationRun).where(VerificationRun.execution_id == execution.id))
                events = (await session.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id == execution.id)
                    .order_by(ExecutionEvent.sequence))).all()
                report = {'schema': database[2], 'execution_id':str(execution.id),
                    'work_order_id':str(order.id), 'execution_status':execution.status,
                    'order_status':order.status.value, 'target_mutex_active':execution.active,
                    'verification_status':task.status if task else None, 'result':task.result if task else None,
                    'compensation_attempts':task.compensation_attempts if task else None,
                    'events':[{'sequence':e.sequence, 'action':e.action, 'created_at':e.created_at.isoformat(),
                               'payload':e.payload} for e in events],
                    'model_diagnosis_verified':False, 'candidate_source':'hand-authored acceptance candidate'}
                Path('dist/pr11-live-normal-20261103.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
