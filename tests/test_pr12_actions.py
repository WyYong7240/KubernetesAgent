"""PR12 parameter boundaries and complete local workflow using an explicit fake cluster."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
import time

import pytest
from sqlalchemy import select

from app.operations.policy import OperationPolicy, ResourceRule, RevisionRule, operation_binding, STATIC_POLICY_VERSION, load_policy
from app.operations.registry import build_dry_run, digest
from app.operations.templates import resources, baseline_resources, expected_diff, apply_request, image_independent_hash
from app.policy.parser import parse_command, CommandParseError
from app.policy.schemas import CommandPlanDraft
from app.policy.service import target_facts
from app.policy.validator import validate_plan, ScopePolicy
from app.execution.executor import response_evidence, ControlledExecutor
from app.execution.config import ExecutionSettings
from app.execution.worker import ExecutionWorker
from app.execution.models import ExecutionRun, ExecutionEvent
from app.verification.models import VerificationRun
from app.verification.rules import Observation
from app.verification.collector import HealthCollector
from app.verification.service import VerificationQueue
from app.verification.processor import VerificationProcessor
from app.operations.revisions import verified_revisions
from app.db.models import WorkOrder
from app.models.enums import WorkOrderStatus
from app.work_orders.service import WorkOrderService
from server.pr8_validator.validation import reviewed_request, run_validation, check_facts, collect
from server.pr8_validator.recovery import validate_inverse
from server.pr8_validator.kube import Rejected
from test_cluster_validator import API
from test_execution import execution_ready, validation_db, security, queued


PIN = 'registry.invalid/web@sha256:' + '1' * 64
BAD = 'registry.invalid/web@sha256:' + '2' * 64


def document():
    result = API().target
    result['metadata'].update(name='api', uid='uid-1', annotations={'deployment.kubernetes.io/revision': '2'})
    web = result['spec']['template']['spec']['containers'][0]
    web.update(image=BAD, env=[{'name': 'KEEP', 'value': 'retained'}], ports=[{'containerPort': 8080}],
        resources={'requests': {'cpu': '25m', 'memory': '32Mi'},
                   'limits': {'cpu': '250m', 'memory': '128Mi', 'ephemeral-storage': '128Mi'}})
    result['spec']['template']['spec']['containers'].append({'name': 'sidecar', 'image': PIN,
        'args': ['keep'], 'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'},
                                     'limits': {'cpu': '100m', 'memory': '32Mi'}}})
    return result


def snapshot():
    live = document()
    template = live['spec']['template']
    return {'kind': 'Deployment', 'name': 'api', 'namespace': 'k8sagentsystem', 'uid': 'uid-1',
        'resource_version': '123', 'spec': {'replicas': 2, 'strategy': {'type': 'RollingUpdate'}, 'paused': False,
            'containers': [{k: deepcopy(c[k]) for k in ('name', 'image', 'resources')} for c in template['spec']['containers']]},
        'image_independent_hash': image_independent_hash(template),
        'verified_revisions': [{'revision': 1, 'target_uid': 'uid-1', 'images': {'web': PIN, 'sidecar': PIN},
            'image_independent_hash': image_independent_hash(template), 'verification_id': str(uuid4())}]}


def policy():
    return OperationPolicy(policy_version='pr12-test', cluster_ids=('test-cluster',), namespaces=('k8sagentsystem',),
        resources=ResourceRule(enabled=True), rollback=RevisionRule(enabled=True))


def draft(action='resources'):
    target = snapshot()
    text = ('kubectl set resources deployment/api -n k8sagentsystem -c web '
        '--requests=cpu=50m,memory=64Mi --limits=cpu=250m,memory=128Mi' if action == 'resources' else
        'kubectl rollout undo deployment/api -n k8sagentsystem --to-revision=1')
    spec = parse_command(text)
    inverse = (spec.model_copy(update={'arguments': baseline_resources(target, 'web')}) if action == 'resources' else None)
    return CommandPlanDraft(intent='change', display_command=text, command_spec=spec,
        preconditions=[{'kind': 'Deployment', 'name': 'api', 'uid': 'uid-1', 'resource_version': '123', 'replicas': 2}],
        expected_change='Only the reviewed resource fields or verified images change',
        risk_level='high' if action == 'rollback' else 'medium',
        rollback={'description': 'Restore the four original CPU/memory fields', 'command_spec': inverse} if inverse else None,
        failure_action='restore_resources' if inverse else 'escalate_manual', evidence_refs=['ev-1'],
        verification=[{'metric': 'deployment_available_replicas', 'operator': '>=', 'threshold': 2, 'window_seconds': 300}])


def binding(action='resources'):
    target = snapshot()
    plan = draft(action)
    safety = {'collected_at': datetime.now(UTC).isoformat(), 'enrolled': True, 'hpa_enabled': False, 'pdb_disruptions_allowed': 1}
    return {'cluster': 'test-cluster', 'command_spec': plan.command_spec.model_dump(mode='json'),
        'operation_binding': operation_binding(plan.command_spec, policy()), 'policy_version': STATIC_POLICY_VERSION,
        'plan_hash': 'a' * 64, 'context_hash': 'b' * 64, 'snapshot': {'target': target, 'policy_facts': safety},
        'expected_diff': expected_diff(plan.command_spec, target),
        'dry_run_request': build_dry_run(plan.command_spec, target, restart_at=datetime.now(UTC))}


class TemplateAPI(API):
    def __init__(self):
        super().__init__()
        self.target = document()
        self.writes = 0
        self.lose_response = False

    def request(self, method, path, *, deadline, query, body, content_type='application/merge-patch+json'):
        assert method == 'PATCH' and path.endswith('/deployments/api')
        assert body['metadata']['uid'] == self.target['metadata']['uid']
        assert body['metadata']['resourceVersion'] == self.target['metadata']['resourceVersion']
        request = {'body': body, 'content_type': content_type}
        result = apply_request(self.target, request)
        result['metadata']['generation'] += 1
        if 'dryRun' not in query:
            self.writes += 1
            result['metadata']['resourceVersion'] = str(int(self.target['metadata']['resourceVersion']) + 1)
            result['metadata']['annotations']['deployment.kubernetes.io/revision'] = str(
                int(self.target['metadata']['annotations']['deployment.kubernetes.io/revision']) + 1)
            self.target = result
            if self.lose_response:
                raise Rejected('api_transport_unavailable', unavailable=True)
        return deepcopy(result)


@pytest.mark.parametrize('action', ['resources', 'rollback'])
def test_new_actions_require_explicit_policy_and_safe_complete_snapshots(action):
    b = binding(action)
    facts = target_facts({**b['snapshot'], 'evidence': [{'id': 'ev-1', 'status': 'ok'}]})
    scope = ScopePolicy(frozenset({'k8sagentsystem'}), operation_policy=policy(), cluster_id='test-cluster')
    assert validate_plan(draft(action), scope=scope, facts=facts).accepted
    disabled = ScopePolicy(scope.allowed_namespaces, operation_policy=OperationPolicy(
        policy_version='disabled', cluster_ids=('test-cluster',), namespaces=('k8sagentsystem',)), cluster_id='test-cluster')
    assert 'operation_policy_denied' in validate_plan(draft(action), scope=disabled, facts=facts).reasons
    from dataclasses import replace
    for changes in ({'replicas': 1}, {'pdb_disruptions_allowed': 0}, {'paused': True}, {'deployment_strategy': 'Recreate'}):
        assert not validate_plan(draft(action), scope=scope, facts=replace(facts, **changes)).accepted
    bad = draft(action).model_copy(update={'verification': []})
    assert not validate_plan(bad, scope=scope, facts=facts).accepted


@pytest.mark.parametrize('text', [
    'kubectl rollout undo deployment/api -n k8sagentsystem',
    'kubectl rollout undo deployment/api -n k8sagentsystem --to-revision=0',
    'kubectl rollout restart deployment/api -n k8sagentsystem --to-revision=1',
    'kubectl set resources deployment/api -n k8sagentsystem -c web --requests=cpu=251m,memory=64Mi --limits=cpu=500m,memory=128Mi',
    'kubectl set resources deployment/api -n k8sagentsystem -c web --requests=cpu=50m,memory=64Mi --limits=cpu=20m,memory=128Mi',
    'kubectl set resources deployment/api -n k8sagentsystem -c web --requests=cpu=50m,memory=64Mi --limits=cpu=250m,ephemeral-storage=128Mi',
    'kubectl set resources deployment/api -n k8sagentsystem -c * --requests=cpu=50m,memory=64Mi --limits=cpu=250m,memory=128Mi',
])
def test_parser_rejects_unbounded_template_operations(text):
    with pytest.raises(CommandParseError):
        parse_command(text)


@pytest.mark.parametrize('action', ['resources', 'rollback'])
def test_remote_dry_run_and_executor_evidence_preserve_unreviewed_fields(action):
    api, b = TemplateAPI(), binding(action)
    spec, request = reviewed_request(b, {'cluster_id': 'test-cluster'}, policy())
    if action == 'rollback':
        assert [c['name'] for c in request['body']['spec']['template']['spec']['containers']] == ['web', 'sidecar']
    from server.pr8_sandbox.offline import validate_binding
    b['binding_hash'] = digest(b)
    assert validate_binding({'binding': b})['request_hash'] == digest(request)
    proof = run_validation(api, b, spec, request, policy(), [], deadline=time.monotonic() + 15)
    assert proof['request_hash'] == digest(request) and api.writes == 0
    before = deepcopy(api.target)
    result = api.request('PATCH', request['path'], deadline=time.monotonic()+5,
        query={'fieldValidation': 'Strict'}, body=request['body'], content_type=request['content_type'])
    response_evidence(before, result, request)
    old = before['spec']['template']['spec']['containers']
    new = result['spec']['template']['spec']['containers']
    assert new[0]['env'] == old[0]['env'] and new[0]['ports'] == old[0]['ports'] and new[1] == old[1]
    assert new[0]['resources']['limits']['ephemeral-storage'] == '128Mi'
    result['spec']['template']['spec']['containers'][0]['env'][0]['value'] = 'unreviewed'
    with pytest.raises(ValueError, match='unexpected_response_spec'):
        response_evidence(before, result, request)
    b['dry_run_request']['body']['spec']['template']['spec']['containers'][0]['command'] = ['sh']
    with pytest.raises(Rejected, match='reviewed_patch_mismatch'):
        reviewed_request(b, {'cluster_id': 'test-cluster'}, policy())


@pytest.mark.parametrize('change', ['uid', 'template', 'tag', 'missing', 'ambiguous'])
def test_revision_cannot_use_model_claims_or_incompatible_history(change):
    b = binding('rollback')
    target = b['snapshot']['target']
    row = target['verified_revisions'][0]
    if change == 'uid': row['target_uid'] = 'recreated'
    if change == 'template': row['image_independent_hash'] = '0' * 64
    if change == 'tag': row['images']['web'] = 'nginx:latest'
    if change == 'missing': target['verified_revisions'] = []
    if change == 'ambiguous': target['verified_revisions'].append(deepcopy(row))
    with pytest.raises(Rejected):
        reviewed_request(b, {'cluster_id': 'test-cluster'}, policy())


def test_resource_inverse_checks_grant_drift_and_live_policy():
    b, api = binding(), TemplateAPI()
    spec, request = reviewed_request(b, {'cluster_id': 'test-cluster'}, policy())
    api.target = apply_request(api.target, request)
    api.target['metadata'].update(resourceVersion='124', generation=4)
    grant = {'kind': 'restore_pre_execution_resources', 'baseline_resources': baseline_resources(b['snapshot']['target'], 'web')}
    execution = SimpleNamespace(binding={'approval_binding': {'validation_binding': b, 'compensation': grant}},
        target_uid='uid-1', cluster='test-cluster', namespace='k8sagentsystem')
    task = SimpleNamespace(binding={'application': {'after': {'spec_hash': digest(api.target['spec']), 'generation': 4}}})
    before, patch = validate_inverse(api, execution, task, policy(), deadline=time.monotonic()+10)
    restored = apply_request(before, {**request, 'body': patch})
    assert restored['spec'] == document()['spec'] and api.writes == 0
    api.target['spec']['template']['spec']['containers'][0]['image'] = PIN
    with pytest.raises(ValueError, match='inverse_resource_target_or_grant_changed'):
        validate_inverse(api, execution, task, policy(), deadline=time.monotonic()+10)


def options(action='resources', compensation=False):
    target = snapshot()
    return {'target': target, 'draft': draft(action).model_dump(mode='json'),
            'operation_policy': policy().model_dump(mode='json'), 'compensation': compensation}


async def start_chain(validation_db, execution_ready, monkeypatch, tmp_path):
    api = TemplateAPI()
    clock = [datetime.now(UTC)]
    health = {'bad': False}
    import json
    service = {'cluster': 'test-cluster', 'namespace': 'k8sagentsystem', 'target': 'api',
        'prometheus_url': 'https://metrics.invalid', 'metric_window_seconds': 30,
        'queries': {k:k for k in ('error_rate','requests','alert_firing','source_age_seconds')},
        'conditions': [{'metric':'error_rate','operator':'<=','threshold':.01,'window_seconds':30}]}
    path = tmp_path/'health.json'
    path.write_text(json.dumps({'schema_version':1,'services':[service]}))
    monkeypatch.setenv('VERIFICATION_POLICY_FILE', str(path))
    async def sample(self, path, service):
        target = api.target
        return Observation(collected_at=clock[0], source='explicit-local-test', target_uid='uid-1',
            generation=target['metadata']['generation'], observed_generation=target['metadata']['generation'],
            spec_hash=digest(target['spec']), replicas=2, updated_replicas=2, total_replicas=2,
            ready_replicas=2, available_replicas=2, metrics={'error_rate':.1 if health['bad'] else .001}, requests=100, alert_firing=False,
            metrics_started_at=clock[0]-timedelta(seconds=30), metrics_ended_at=clock[0], revision=3,
            images={c['name']: c['image'] for c in target['spec']['template']['spec']['containers']},
            image_independent_hash=image_independent_hash(target['spec']['template']))
    monkeypatch.setattr(HealthCollector, 'collect', sample)
    run_id = await queued(execution_ready)
    await ExecutionWorker(validation_db, ControlledExecutor(validation_db, api, load_policy, ExecutionSettings.from_environment())).run_once()
    processor = VerificationProcessor(validation_db, api, load_policy, ExecutionSettings.from_environment(), guards=[])
    monkeypatch.setattr('app.verification.processor.verify_guards', lambda *a, **kw: {})
    worker = VerificationQueue(validation_db, processor)
    await worker.run_once()
    async def now(self): return clock[0]
    monkeypatch.setattr(WorkOrderService, '_database_now', now)
    return api, clock, health, worker, processor, run_id


@pytest.mark.parametrize('execution_ready', [options(), options('rollback')], indirect=True)
async def test_approval_execution_health_and_catalog_are_connected(validation_db, execution_ready, monkeypatch, tmp_path):
    api, clock, health, worker, processor, run_id = await start_chain(validation_db, execution_ready, monkeypatch, tmp_path)
    for _ in range(12):
        clock[0] += timedelta(seconds=30)
        await worker.run_once()
    async with validation_db() as session:
        execution = await session.get(ExecutionRun, run_id)
        order = await session.get(WorkOrder, execution.work_order_id)
        assert order.status == WorkOrderStatus.RESOLVED and not execution.active and api.writes == 1
        catalog = await verified_revisions(session, cluster='test-cluster', namespace='k8sagentsystem', name='api', uid='uid-1')
        assert len(catalog) == 1 and catalog[0]['revision'] == 3
        assert not await verified_revisions(session, cluster='test-cluster', namespace='other', name='api', uid='uid-1')
        assert not await verified_revisions(session, cluster='test-cluster', namespace='k8sagentsystem', name='api', uid='recreated')
    response = await execution_ready[0].get(execution_ready[1] + '/verified-revisions')
    assert response.status_code == 200 and len(response.json()['items']) == 1
    # Recollection binds the ledger-derived catalog into the next Agent input/hash.
    from app.context.collector import CollectionOutcome
    from app.context.admission import TargetScope
    from app.context.handler import ReadyContext
    from app.models.api import FaultScope
    from app.models.enums import AutomationMode, ContextCompleteness
    from app.db.models import FaultContext, AgentAnalysisRequest
    from app.agent_gateway.contracts import canonical_hash, AnalysisRequest
    payload = {'target': snapshot(), 'policy_facts': {'collected_at': clock[0].isoformat()}}
    payload['target'].pop('verified_revisions')
    evidence = [{'id':'ev-1', 'status':'ok'}]
    outcome = CollectionOutcome(TargetScope('test-cluster','k8sagentsystem','Deployment','api'),
        ContextCompleteness.COMPLETE, payload, evidence, [], clock[0], canonical_hash({**payload,'evidence':evidence}))
    ready = ReadyContext(outcome, uuid4(), FaultScope(cluster='test-cluster',namespace='k8sagentsystem',workload={'kind':'Deployment','name':'api'}), 1)
    async with validation_db.begin() as session:
        order = WorkOrder(id=uuid4(), status=WorkOrderStatus.PROCESSING, automation_mode=AutomationMode.APPROVAL_REQUIRED,
            control_mode='automatic',control_revision=1,attempt_count=0,analysis_generation=1,lease_generation=1)
        session.add(order)
        await session.flush()
        await ready.persist(session, order)
        context = await session.scalar(select(FaultContext).where(FaultContext.work_order_id == order.id))
        outbox = await session.scalar(select(AgentAnalysisRequest).where(AgentAnalysisRequest.work_order_id == order.id))
        assert context.payload['target']['verified_revisions'] == catalog
        assert context.context_hash == ready.audit_details['context_hash'] == outbox.context_hash
        assert AnalysisRequest.model_validate(outbox.input_payload).context_hash == context.context_hash


@pytest.mark.parametrize('constraint', ['quota', 'limitrange', 'ratio', 'scope', 'unsupported'])
def test_resource_constraints_are_checked_beyond_deployment_dry_run(constraint):
    b, api = binding(), TemplateAPI()
    spec, request = reviewed_request(b, {'cluster_id': 'test-cluster'}, policy())
    facts = collect(api, spec, request, time.monotonic()+10)
    quota = {'metadata': {'namespace':'k8sagentsystem'}, 'spec': {'hard': {'requests.cpu':'1', 'requests.memory':'1Gi', 'pods':'20'}},
             'status': {'hard': {'requests.cpu':'1', 'requests.memory':'1Gi', 'pods':'20'}, 'used': {'requests.cpu':'100m', 'requests.memory':'128Mi','pods':'4'}}}
    limit = {'metadata': {'namespace':'k8sagentsystem'}, 'spec': {'limits': [{'type':'Container','min':{'cpu':'10m','memory':'16Mi'},'max':{'cpu':'500m','memory':'256Mi'}}]}}
    facts['quota'] = [quota]
    facts['limitrange'] = [limit]
    check_facts(facts, spec, b, policy())
    if constraint == 'quota': quota['status']['used']['requests.cpu'] = '990m'
    if constraint == 'limitrange': limit['spec']['limits'][0]['max']['memory'] = '32Mi'
    if constraint == 'ratio': limit['spec']['limits'][0]['maxLimitRequestRatio'] = {'cpu':'2'}
    if constraint == 'scope': quota['spec']['scopes'] = ['BestEffort']
    if constraint == 'unsupported': quota['spec']['hard']['requests.storage'] = '1Gi'
    with pytest.raises(Rejected, match='quota_or_limitrange_rejected'):
        check_facts(facts, spec, b, policy())


@pytest.mark.parametrize('execution_ready', [options(compensation='restore_pre_execution_resources')], indirect=True)
@pytest.mark.parametrize('failure', [None, 'lost_response', 'drift', 'hpa', 'pdb', 'expired'])
async def test_resource_compensation_is_bounded_and_health_verified(validation_db, execution_ready, monkeypatch, tmp_path, failure):
    api, clock, health, worker, processor, run_id = await start_chain(validation_db, execution_ready, monkeypatch, tmp_path)
    health['bad'] = True
    for _ in range(22):
        clock[0] += timedelta(seconds=30)
        await worker.run_once()
        async with validation_db() as session:
            task = await session.scalar(select(VerificationRun).where(VerificationRun.execution_id == run_id))
            if task.status == 'COMPENSATING': break
    assert task.status == 'COMPENSATING'
    if failure == 'lost_response': api.lose_response = True
    if failure == 'drift': api.target['spec']['template']['spec']['containers'][0]['image'] = PIN
    if failure == 'expired': clock[0] += timedelta(seconds=900)
    if failure == 'hpa': api.lists['hpa'] = [{'metadata': {'namespace':'k8sagentsystem'}, 'spec': {'scaleTargetRef': {'kind':'Deployment','apiVersion':'apps/v1','name':'api'}}}]
    if failure == 'pdb': api.lists['pdb'] = [{'metadata': {'namespace':'k8sagentsystem','generation':1}, 'spec': {'selector':{}}, 'status': {'observedGeneration':1,'disruptionsAllowed':0}}]
    clock[0] += timedelta(seconds=30)
    await worker.run_once()
    health['bad'] = False
    for _ in range(14):
        clock[0] += timedelta(seconds=30)
        await worker.run_once()
    async with validation_db() as session:
        execution = await session.get(ExecutionRun, run_id)
        order = await session.get(WorkOrder, execution.work_order_id)
        task = await session.scalar(select(VerificationRun).where(VerificationRun.execution_id == run_id))
        assert execution.active
        if failure:
            assert order.status == WorkOrderStatus.ESCALATED
            assert api.writes == (2 if failure == 'lost_response' else 1)
        else:
            assert order.status == WorkOrderStatus.ROLLED_BACK
            assert task.result['business_health'] == 'healthy' and task.compensation_attempts == 1
            assert api.writes == 2 and api.target['spec'] == document()['spec']
        assert not await verified_revisions(session, cluster='test-cluster', namespace='k8sagentsystem', name='api', uid='uid-1')


@pytest.mark.parametrize('execution_ready', [options('rollback')], indirect=True)
async def test_failed_revision_rollback_escalates_without_returning_to_bad_image(validation_db, execution_ready, monkeypatch, tmp_path):
    api, clock, health, worker, processor, run_id = await start_chain(validation_db, execution_ready, monkeypatch, tmp_path)
    health['bad'] = True
    for _ in range(24):
        clock[0] += timedelta(seconds=30)
        await worker.run_once()
    async with validation_db() as session:
        execution = await session.get(ExecutionRun, run_id)
        order = await session.get(WorkOrder, execution.work_order_id)
        assert order.status == WorkOrderStatus.ESCALATED and api.writes == 1
        assert api.target['spec']['template']['spec']['containers'][0]['image'] == PIN
        assert not await verified_revisions(session, cluster='test-cluster', namespace='k8sagentsystem', name='api', uid='uid-1')
