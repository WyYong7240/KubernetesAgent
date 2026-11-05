"""Opt-in isolated real execution; retains PostgreSQL ledger after actual writes.
Requires operator preparation described in docs/pr10-execution.md; never runs by default.
Hand-authored candidate, no LLM diagnosis and no PR11 health conclusion.
"""
from datetime import UTC, datetime
from dataclasses import replace
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.context.collector import ContextCollector
from app.context.config import ContextSettings
from app.context.mcp import McpClient
from app.context.smoke import _claim
from app.core.config import Settings
from app.db.models import CommandPlan, FaultContext, WorkOrder, ValidationRequest, ValidationReport, RootCauseEvent
from app.main import create_app
from app.models.enums import AutomationMode, WorkOrderStatus
from app.operations.policy import load_policy, operation_binding
from app.policy.parser import parse_command
from app.policy.service import target_facts
from app.policy.service import stored_plan_hash
from app.policy.validator import ScopePolicy, validate_plan
from app.validation.config import ValidationSettings
from test_policy_validator import candidate

from test_pr7_security import authenticate

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(os.getenv('PR10_LIVE_EXECUTION') != '1',
    reason='Explicit PR10_LIVE_EXECUTION=1 required for isolated real writes')]
ROOT = Path(__file__).resolve().parents[1]


async def target_document(config, namespace, name):
    async with McpClient(config.mcp_url, timeout=config.mcp_timeout_seconds) as client:
        result = await client.call_tool('resources_get', {'apiVersion': 'apps/v1', 'kind': 'Deployment',
            'namespace': namespace, 'name': name})
        assert not result.is_error and not result.truncated
        document = ContextCollector._parse_yaml(result.text)
        assert document and document.get('metadata') and document.get('spec')
        # Status is allowed to progress independently; UID/version/spec must not change.
        return {key: document[key] for key in ('metadata', 'spec')}


@pytest.mark.parametrize('restart', [os.getenv('PR10_LIVE_ACTION') == 'restart'])
async def test_live_manual_api_to_executor_applied(database, monkeypatch, restart, security,
                                                 compensation='none', approval_expires_at=None):
    assert os.getenv('PR10_LIVE_ACTION','scale') in {'scale','restart'}
    scenario=os.getenv('PR10_LIVE_SCENARIO','normal')
    assert scenario in {'normal','cancel_before','cancel_after','response_lost'}
    config = ContextSettings.from_environment()
    namespace, name = 'k8sagentsystem', 'pr10-test-web'
    assert config.cluster_id == 'cluster-192-168-3-221' and config.namespace_allowed(namespace)
    monkeypatch.setenv('OPERATION_POLICY_FILE', str(ROOT / 'deploy/pr8-operation-policy.json'))
    monkeypatch.setenv('VALIDATION_CLUSTER_ID', config.cluster_id)
    monkeypatch.setenv('VALIDATION_ALLOWED_NAMESPACES', namespace)
    certificate_root = Path.home() / '.k8sagent'
    for prefix, port, path, directory in (
        ('VALIDATION_SANDBOX', 9443, '/v1/sandbox/validate', 'pr8-sandbox'),
        ('VALIDATION_DRY_RUN', 30444, '/v1/dry-run/validate', 'pr8-validator')):
        monkeypatch.setenv(prefix + '_URL', f'https://192.168.3.221:{port}{path}')
        monkeypatch.setenv(prefix + '_CERT_DIR', str(certificate_root / directory))
    policy = load_policy(config)
    before = await target_document(config, namespace, name)
    context = await ContextCollector(config).collect(_claim(config, namespace, 'Deployment', name))
    facts = target_facts({**context.payload, 'evidence': context.evidence})
    target = context.payload['target']
    command = (f'kubectl rollout restart deployment/{name} -n {namespace}' if restart else
               f'kubectl scale deployment/{name} --replicas={facts.replicas + 1} -n {namespace}')
    draft = candidate(restart=restart, display_command=command, command_spec=parse_command(command).model_dump(),
        expected_change='planned rolling restart' if restart else f'replicas {facts.replicas} -> {facts.replicas + 1}',
        preconditions=[dict(kind='Deployment', name=name, uid=facts.uid,
            resource_version=facts.resource_version, replicas=facts.replicas)],
        rollback=None if restart else dict(description='restore snapshot replicas', command_spec=parse_command(
            f'kubectl scale deployment/{name} --replicas={facts.replicas} -n {namespace}').model_dump()),
        verification=[dict(metric='deployment_available_replicas', operator='>=',
            threshold=facts.replicas if restart else facts.replicas + 1, window_seconds=300)],
        evidence_refs=list(facts.evidence_ids)[:1], rationale='Hand-authored PR10 acceptance, no real incident or model diagnosis')
    verdict = validate_plan(draft, scope=ScopePolicy(frozenset(config.allowed_namespaces),
        operation_policy=policy, cluster_id=config.cluster_id), facts=facts, now=datetime.now(UTC))
    assert verdict.accepted, verdict.reasons
    sessions = database[0]
    async with sessions.begin() as session:
        order = WorkOrder(id=uuid4(), status=WorkOrderStatus.PLAN_READY,
            automation_mode=AutomationMode.MANUAL_ONLY, control_mode='manual', control_revision=1,
            attempt_count=0, analysis_generation=1, queue_name='pr10-live-acceptance')
        session.add(order)
        await session.flush()
        session.add(RootCauseEvent(work_order_id=order.id, source='pr8-live-acceptance',
            external_event_id=uuid4().hex, schema_version='1.0', payload_hash='0' * 64,
            payload={'scope': {'cluster': config.cluster_id, 'namespace': namespace}}))
        session.add(FaultContext(work_order_id=order.id, version=1, completeness=context.completeness,
            collector_version=config.collector_version, lease_generation=1, cluster=config.cluster_id,
            namespace=namespace, workload_kind='Deployment', workload_name=name, workload_uid=facts.uid,
            workload_resource_version=facts.resource_version, context_hash=context.context_hash,
            payload=context.payload, evidence=context.evidence, errors=context.errors, collected_at=facts.collected_at))
        binding = dict(work_order_id=str(order.id), cluster=config.cluster_id, analysis_generation=1,
            attempt_count=0, context_version=1, context_hash=context.context_hash)
        plan = CommandPlan(id=uuid4(), work_order_id=order.id, version=1, run_id=uuid4(), candidate_index=0,
            analysis_generation=1, accepted=True, intent='change',
            payload=dict(candidate=draft.model_dump(mode='json'), normalized=verdict.normalized.model_dump(mode='json'),
                binding=binding, snapshot={'target': target, 'policy_facts': context.payload['policy_facts']},
                expected_diff={'spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt': 'planned rolling restart'}
                    if restart else {'spec.replicas': {'before': facts.replicas, 'after': facts.replicas + 1}},
                risk_level=verdict.risk_level,policy_version='pr8-static-1', capability_version='pr6-offline-v1',
                operation_binding=operation_binding(draft.command_spec, policy)))
        plan.plan_hash = plan_hash = stored_plan_hash(plan)
        session.add(plan)
    return await execute_prepared_plan(database, security, config, before, order, plan,
        restart=restart, compensation=compensation, approval_expires_at=approval_expires_at)


async def execute_prepared_plan(database, security, config, before, order, plan, *,
                                restart=False, compensation='none', approval_expires_at=None):
    """Validate and execute an existing accepted plan; never constructs a candidate."""
    namespace, name = 'k8sagentsystem', 'pr10-test-web'
    sessions = database[0]
    plan_hash = plan.plan_hash
    scenario = os.getenv('PR10_LIVE_SCENARIO', 'normal')
    # In-process isolated API, never changes auth or processes of the deployed workbench.
    app = create_app(Settings(environment='test'), security=replace(security,
        cluster=config.cluster_id, namespaces=(namespace,)))
    app.state.session_factory = sessions
    worker = ValidationSettings.from_environment().worker(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
        await authenticate(client)
        prefix = f'/api/v1/work-orders/{order.id}'
        response = await client.post(f'{prefix}/plans/{plan.id}/validate', json=dict(request_id=str(uuid4()),
            plan_version=plan.version, plan_hash=plan_hash, control_revision=order.control_revision, reason='PR10 live acceptance'))
        assert response.status_code == 202, response.text
        job_id = response.json()['id']
        assert await worker.run_once()
        body = (await client.get(prefix + '/validations')).json()
        assert body['adapters'] == {'sandbox': 'configured', 'dry_run': 'configured'}
        assert body['items'][0]['status'] == 'WAITING_DRY_RUN', body['items'][0]['error_code']
        assert not await worker.run_once()  # Manual dry-run gate is real.
        response = await client.post(f'{prefix}/validations/{job_id}/start', json=dict(request_id=str(uuid4()),
            control_revision=order.control_revision, reason='Explicit dry-run acceptance'))
        assert response.status_code == 200, response.text
        assert await worker.run_once()
        body = (await client.get(prefix + '/validations')).json()
        assert body['items'][0]['status'] == 'PASSED', body['items'][0]['error_code']
        assert body['execution_enabled'] is False  # PR8 validation never authorizes execution itself.
        approval_view=(await client.get(prefix+'/approvals')).json()
        c=approval_view['request_candidates'][0]
        fields={k:c[k] for k in ('plan_version','plan_hash','sandbox_report_id','dry_run_report_id')}
        response=await client.post(prefix+f'/validations/{job_id}/approvals',json={**fields,
            'request_id':str(uuid4()),'control_revision':order.control_revision,'reason':'Isolated exact approval acceptance',
            'compensation':compensation,
            **({'expires_at':approval_expires_at} if approval_expires_at else {})})
        assert response.status_code==201,response.text
        item=response.json()
        response=await client.post(prefix+f"/approvals/{item['id']}/approve",json={
            'request_id':str(uuid4()),'control_revision':order.control_revision+1,'reason':'Reviewed exact target and reports',
            'approval_binding_hash':item['binding_hash'],'plan_version':plan.version,'plan_hash':plan_hash})
        assert response.status_code==200,response.text
        assert response.json()['effective_state']=='APPROVED'
        view=(await client.get(prefix+'/executions')).json()
        assert len(view['start_candidates'])==1,view['stop_reason']
        start_body={'request_id':str(uuid4()),'control_revision':view['control_revision'],
            'approval_binding_hash':item['binding_hash'],'reason':'Authorized PR10 isolated live scale acceptance'}
        execution_url=prefix+f"/approvals/{item['id']}/execute"
        response=await client.post(execution_url,json=start_body)
        assert response.status_code==201,response.text
        from app.execution.worker import ExecutionWorker
        from app.execution.remote import HTTPSExecutor
        from app.execution.config import ExecutionSettings
        ew=ExecutionWorker(sessions,HTTPSExecutor(ExecutionSettings.from_environment()))
        from uuid import UUID
        from app.execution.models import ExecutionRun
        run_id=UUID(response.json()['id'])
        if scenario=='cancel_before':
            canceled=await client.post(prefix+'/cancel',json={'reason':'PR10 live cancellation before delivery'})
            assert canceled.status_code==200,canceled.text
        assert await ew.run_once()
        view=(await client.get(prefix+'/executions')).json()
        if scenario=='response_lost':
            assert view['items'][0]['status']=='UNKNOWN',view
            from datetime import timedelta
            from app.work_orders.service import WorkOrderService
            async with sessions.begin() as session:
                row=await session.get(ExecutionRun,run_id)
                row.lease_expires_at=await WorkOrderService(session)._database_now()-timedelta(seconds=1)
            # New Worker instance recovers persisted intent, using only a target GET.
            ew=ExecutionWorker(sessions,HTTPSExecutor(ExecutionSettings.from_environment()))
            assert await ew.run_once()
            view=(await client.get(prefix+'/executions')).json()
            assert view['items'][0]['status']=='ESCALATED',view
            assert [e['action'] for e in view['items'][0]['events']]==['QUEUED','PRECHECK','SUBMITTING','UNKNOWN','RECONCILING','ESCALATED']
        elif scenario=='cancel_before':
            assert view['items'][0]['status']=='CANCELED',view
            assert [e['action'] for e in view['items'][0]['events']]==['QUEUED','CANCELED']
        else:
            assert view['items'][0]['status']=='APPLIED',view
            assert [e['action'] for e in view['items'][0]['events']]==['QUEUED','PRECHECK','SUBMITTING','APPLIED']
            assert (await client.post(execution_url,json=start_body)).json()['id']==str(run_id)
            if scenario=='cancel_after':
                canceled=await client.post(prefix+'/cancel',json={'reason':'PR10 live cancellation after application'})
                assert canceled.status_code==200,canceled.text
                assert await ew.run_once()
                view=(await client.get(prefix+'/executions')).json()
                assert view['items'][0]['status']=='ESCALATED',view
        assert not await ew.run_once()
        print('REAL_EXECUTOR_RESULT',scenario,str(run_id),view['items'][0]['status'])
    async with sessions() as session:
        expected_status=WorkOrderStatus.CANCELED if scenario=='cancel_before' else (WorkOrderStatus.ESCALATED if scenario in {'response_lost','cancel_after'} else WorkOrderStatus.VERIFYING)
        assert (await session.get(WorkOrder, order.id)).status == expected_status
        reports = (await session.scalars(select(ValidationReport).join(ValidationRequest,
            ValidationRequest.id == ValidationReport.validation_id).where(ValidationRequest.work_order_id == order.id))).all()
        assert len(reports) == 2 and all(r.outcome == 'passed' for r in reports)
    after=await target_document(config,namespace,name)
    assert after['metadata']['uid']==before['metadata']['uid']
    if scenario=='cancel_before':
        assert after['spec']==before['spec']
    elif restart:
        assert after['metadata']['resourceVersion']!=before['metadata']['resourceVersion']
        assert after['spec']['replicas']==before['spec']['replicas']
        assert after['spec']['template']['metadata']['annotations']['kubectl.kubernetes.io/restartedAt']
    else:
        assert after['spec']['replicas']==before['spec']['replicas']+1
    print(('RESTART' if restart else 'SCALE')+': REAL_PG_API_MTLS_'+scenario.upper()+'_NO_REPEAT')
    return {'app':app, 'order_id':order.id, 'execution_id':run_id}


@pytest.fixture
async def database():
    """Persistent isolated operator-created schema: retain real write evidence."""
    import json
    import re
    from dotenv import dotenv_values
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    private=Path.home()/'.k8sagent/pr10-acceptance'
    state=json.loads((private/'state.json').read_text())
    assert re.fullmatch(r'pr10_live_[a-f0-9]{32}',state['schema']), 'Only isolated acceptance schemas are allowed'
    url=make_url(dotenv_values(ROOT/'.env')['MIGRATION_DATABASE_URL']).set(drivername='postgresql+asyncpg')
    engine=create_async_engine(url,connect_args={'server_settings':{'search_path':state['schema']}})
    sessions=async_sessionmaker(engine,expire_on_commit=False)
    try:
        from app.execution.models import ExecutionRun
        async with sessions() as session:
            assert not await session.scalar(select(ExecutionRun.id).where(ExecutionRun.active.is_(True)).limit(1)), \
                'Retain the existing active ledger; prepare a separate acceptance session before another write'
        yield (sessions,engine,state['schema'],None)
    finally:
        await engine.dispose()


@pytest.fixture
def security(monkeypatch):
    from dotenv import dotenv_values
    from app.security.config import SecuritySettings
    v=dotenv_values(Path.home()/'.k8sagent/pr10-acceptance/control.env')
    for k,value in v.items():
        if k!='OPERATION_POLICY_FILE':monkeypatch.setenv(k,value)
    for k,value in {'EXECUTION_TEST_ENABLED':'true','EXECUTION_ALLOWED_NAMESPACES':'k8sagentsystem',
        'EXECUTION_ALLOWED_TARGETS':'pr10-test-web','EXECUTION_URL':'https://127.0.0.1:19445/v1/execute',
        'EXECUTION_CERT_DIR':str(Path.home()/'.k8sagent/pr10-acceptance')}.items():monkeypatch.setenv(k,value)
    return SecuritySettings(password_hash=v['AUTH_PASSWORD_HASH'],cluster=v['AUTH_CLUSTER_ID'],namespaces=('k8sagentsystem',),
        origins=('http://127.0.0.1:5173',),secure_cookie=False,service_token='s'*48,dagger_keys=(('key-1','d'*48),))
