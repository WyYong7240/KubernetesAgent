"""Opt-in LAN acceptance: real collection/PG/API/Worker/mTLS/sandbox/dry-run.

Uses hand-authored acceptance candidates, not an LLM diagnosis or a real incident.
Only random test schemas and remote validation ledgers are written. No repair.
PR8_LIVE_VALIDATION=1 and TEST_DATABASE_URL are required; defaults never call LAN.
"""
from datetime import UTC, datetime
from dataclasses import replace
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.agent_gateway.contracts import canonical_hash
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
from test_postgres_worker import database
from test_pr7_security import security, authenticate

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(os.getenv('PR8_LIVE_VALIDATION') != '1',
    reason='Explicit PR8_LIVE_VALIDATION=1 required for real LAN validation')]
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


@pytest.mark.parametrize('restart', [False, True])
async def test_live_manual_api_to_dry_run_passed(database, monkeypatch, restart, security):
    config = ContextSettings.from_environment()
    namespace, name = 'k8sagentsystem', 'pr8-test-web'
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
        evidence_refs=list(facts.evidence_ids)[:1], rationale='Hand-authored PR8 acceptance, no real incident or model diagnosis')
    verdict = validate_plan(draft, scope=ScopePolicy(frozenset(config.allowed_namespaces),
        operation_policy=policy, cluster_id=config.cluster_id), facts=facts, now=datetime.now(UTC))
    assert verdict.accepted, verdict.reasons
    sessions = database[0]
    async with sessions.begin() as session:
        order = WorkOrder(id=uuid4(), status=WorkOrderStatus.PLAN_READY,
            automation_mode=AutomationMode.MANUAL_ONLY, control_mode='manual', control_revision=1,
            attempt_count=0, analysis_generation=1, queue_name='pr8-live-acceptance')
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
    # In-process isolated API, never changes auth or processes of the deployed workbench.
    app = create_app(Settings(environment='test'), security=replace(security,
        cluster=config.cluster_id, namespaces=(namespace,)))
    app.state.session_factory = sessions
    worker = ValidationSettings.from_environment().worker(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
        await authenticate(client)
        prefix = f'/api/v1/work-orders/{order.id}'
        response = await client.post(f'{prefix}/plans/{plan.id}/validate', json=dict(request_id=str(uuid4()),
            plan_version=1, plan_hash=plan_hash, control_revision=1, reason='PR8 live acceptance'))
        assert response.status_code == 202, response.text
        job_id = response.json()['id']
        assert await worker.run_once()
        body = (await client.get(prefix + '/validations')).json()
        assert body['adapters'] == {'sandbox': 'configured', 'dry_run': 'configured'}
        assert body['items'][0]['status'] == 'WAITING_DRY_RUN', body['items'][0]['error_code']
        assert not await worker.run_once()  # Manual dry-run gate is real.
        response = await client.post(f'{prefix}/validations/{job_id}/start', json=dict(request_id=str(uuid4()),
            control_revision=1, reason='Explicit dry-run acceptance'))
        assert response.status_code == 200, response.text
        assert await worker.run_once()
        body = (await client.get(prefix + '/validations')).json()
        assert body['items'][0]['status'] == 'PASSED', body['items'][0]['error_code']
        assert body['execution_enabled'] is False
        if os.getenv('PR9_LIVE_APPROVAL') == '1':
            approval_view=(await client.get(prefix+'/approvals')).json()
            c=approval_view['request_candidates'][0]
            fields={k:c[k] for k in ('plan_version','plan_hash','sandbox_report_id','dry_run_report_id')}
            response=await client.post(prefix+f'/validations/{job_id}/approvals',json={**fields,
                'request_id':str(uuid4()),'control_revision':1,'reason':'PR9 real readonly integration acceptance'})
            assert response.status_code==201,response.text
            item=response.json()
            response=await client.post(prefix+f"/approvals/{item['id']}/approve",json={
                'request_id':str(uuid4()),'control_revision':2,'reason':'Reviewed exact target and reports',
                'approval_binding_hash':item['binding_hash'],'plan_version':1,'plan_hash':plan_hash})
            assert response.status_code==200,response.text
            assert response.json()['effective_state']=='APPROVED' and not response.json()['execution_enabled']
    async with sessions() as session:
        assert (await session.get(WorkOrder, order.id)).status == (WorkOrderStatus.PENDING_APPROVAL
            if os.getenv('PR9_LIVE_APPROVAL') == '1' else WorkOrderStatus.DRY_RUN_PASSED)
        reports = (await session.scalars(select(ValidationReport).join(ValidationRequest,
            ValidationRequest.id == ValidationReport.validation_id).where(ValidationRequest.work_order_id == order.id))).all()
        assert len(reports) == 2 and all(r.outcome == 'passed' for r in reports)
    assert await target_document(config, namespace, name) == before
    print(('restart' if restart else 'scale') + (': REAL_PG_API_MTLS_APPROVED_TARGET_UNCHANGED'
        if os.getenv('PR9_LIVE_APPROVAL') == '1' else ': REAL_PG_API_MTLS_DRY_RUN_PASSED_TARGET_UNCHANGED'))
