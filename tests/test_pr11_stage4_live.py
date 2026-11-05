"""Opt-in real Kubernetes/Prometheus failure matrix. No clock or metric mocks.

Each invocation uses a new restricted PostgreSQL schema and the same exact test
Deployment. Faults are operator-owned fixtures; normal executor code is exercised.
"""
import asyncio
import copy
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import ssl
import sys
import time
from uuid import uuid4
import httpx
import pytest
from sqlalchemy import select

import test_execution_live as live
import test_pr11_live_execution as normal
from app.db.models import WorkOrder
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.config import ExecutionSettings
from app.execution.remote import HTTPSExecutor
from app.models.enums import WorkOrderStatus
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue
from app.validation.service import utc
from test_pr7_security import authenticate

normal.PRIVATE=Path(os.environ.get('PR11_STAGE4_PRIVATE',str(normal.PRIVATE)))
database=normal.database
security=normal.security
pytestmark=[pytest.mark.postgres,pytest.mark.skipif(os.getenv('PR11_STAGE4_LIVE')!='1',
    reason='Explicit isolated live failure-matrix opt-in required')]


async def test_real_failure_case(database, security, monkeypatch):
    # Paramiko is an operator-only dependency; normal/CI test collection must not
    # require it when this explicitly opted-in live test is skipped.
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
    from pr11_live_operator import Operator, NS
    case=os.environ['PR11_STAGE4_CASE']
    prefix=Path(os.environ['PR11_STAGE4_PREFIX'])
    private=Path(os.environ['PR11_STAGE4_PRIVATE'])
    monkeypatch.setenv('APPROVAL_POLICY_FILE',str(private/'approval-policy.json'))
    restart=case=='restart_failure'
    if restart: monkeypatch.setenv('PR10_LIVE_ACTION','restart')
    grant=case not in {'restart_failure','alert_persists'}
    op=Operator(os.environ['PR11_SSH_USER'],os.environ['PR11_SSH_PASSWORD'])
    op.forward_state=Path(os.environ['PR11_FORWARD_STATE'])
    sessions=database[0]
    worker=None
    worker_log=None
    audits=[]
    run_id=None
    phase_history=[]
    report={'case':case,'schema':database[2],'passed':False,'real_clock':True,
            'signal_source':'real client HTTP requests to isolated nginx, synthetic acceptance traffic',
            'model_diagnosis_verified':False}
    started=time.monotonic()

    def signals():
        policy=json.loads((Path(__file__).resolve().parents[1]/'deploy/pr11-metrics/health-policy.json').read_text())['services'][0]
        queries={**policy['queries'],
            'probe_completion_age':'time()-max(pr11_probe_last_completed_timestamp_seconds{namespace="k8sagentsystem",service="pr11-health-probe"})',
            'actual_alerts':'ALERTS{namespace="k8sagentsystem",alertname="PR11SyntheticProbeUnhealthy",alertstate="firing"}',
            'scrape_up':'up{namespace="k8sagentsystem",service="pr11-health-probe"}'}
        ctx=ssl.create_default_context(cafile=str(Path(__file__).resolve().parents[1]/'deploy/pr11-metrics/ca.crt'))
        with httpx.Client(verify=ctx,trust_env=False,timeout=10) as client:
            return {name:client.get(policy['prometheus_url']+'/api/v1/query',params={'query':query}).json()['data']['result']
                    for name,query in queries.items()}

    async def state():
        async with sessions() as session:
            run=await session.scalar(select(ExecutionRun))
            task=await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==run.id))
            order=await session.get(WorkOrder,run.work_order_id)
            return run,task,order

    async def cancel(app, order_id):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://127.0.0.1') as client:
            await authenticate(client)
            response=await client.post(f'/api/v1/work-orders/{order_id}/cancel',
                json={'reason':'PR11 live '+case+' acceptance'})
            assert response.status_code==200,response.text

    def launch_worker():
        nonlocal worker,worker_log
        env=dict(os.environ,DATABASE_URL=(private/'api-url').read_text().strip(),
            AUTH_ALLOWED_ORIGINS=','.join(security.origins),
            AUTH_COOKIE_SECURE=str(security.secure_cookie).lower())
        for key in ('PR11_SSH_USER','PR11_SSH_PASSWORD'):
            env.pop(key,None)
        worker_log=Path(str(prefix)+'-worker.log').open('a',encoding='utf-8')
        worker=subprocess.Popen([sys.executable,'-m','app.verification.worker'],env=env,
            stdout=worker_log,stderr=subprocess.STDOUT)
        report.setdefault('worker_processes',[]).append({'pid':worker.pid,'started_at':datetime.now(UTC).isoformat()})

    def stop_worker():
        nonlocal worker,worker_log
        if worker is not None:
            if worker.poll() is None: worker.terminate();worker.wait(timeout=15)
            report['worker_processes'][-1].update(stopped_at=datetime.now(UTC).isoformat(),returncode=worker.returncode)
            worker=None
        if worker_log: worker_log.close();worker_log=None

    def restart_executor():
        audits.extend(op.patch_audit())
        old=op.get('deployment','pr10-executor')
        report.setdefault('executor_restarts',[]).append({'old_template_generation':old['metadata']['generation']})
        op.stop_forward()
        op.remote('kubectl rollout restart deployment/pr10-executor -n '+NS)
        op.remote('kubectl rollout status deployment/pr10-executor -n '+NS+' --timeout=120s',timeout=130)
        op.start_forward(local=False)

    try:
        result=await live.test_live_manual_api_to_executor_applied(database,monkeypatch,restart,security,
            compensation='restore_pre_execution_replicas' if grant else 'none',
            approval_expires_at=(datetime.now(UTC)+timedelta(seconds=180)).isoformat() if case=='expired' else None)
        run_id=result['execution_id']
        report['executor_image']=op.get('deployment','pr10-executor')['spec']['template']['spec']['containers'][0]['image']
        delivered_tokens=[]
        class RecordingRemote(HTTPSExecutor):
            async def verify(self, execution_id, token):
                delivered_tokens.append(token)
                return await super().verify(execution_id,token)
        adapter=RecordingRemote(ExecutionSettings.from_environment())
        queue=VerificationQueue(sessions,adapter)
        assert await queue.run_once()
        run,task,order=await state()
        assert task.status=='OBSERVING' and task.compensation_attempts==0
        report['approval_compensation']=run.binding['approval_binding']['compensation']
        if case=='cancel_observing':
            await cancel(result['app'],result['order_id'])
        elif case=='target_drift':
            spec=copy.deepcopy(op.target()['spec']);spec['replicas']=6;op.target_spec(spec)
        elif case=='worker_restart':
            launch_worker()
        else:
            mode={'missing':'missing','low_traffic':'low_traffic','stale':'stale'}.get(case,'bad_http')
            op.fault(mode)
            report['fault']=mode
        compensated=False
        blocked=False
        canceled=False
        restarted=False
        deadline=time.monotonic()+1600
        while time.monotonic()<deadline:
            pending=(await state())[1]
            if (case=='cancel_inflight' and not canceled and pending.status=='COMPENSATING'
                and utc(pending.next_sample_at)<=datetime.now(UTC)):
                delivery=asyncio.create_task(queue.run_once())
                until=time.monotonic()+70
                while time.monotonic()<until:
                    logs=await asyncio.to_thread(op.remote,'kubectl logs -n '+NS+' deployment/pr10-executor --tail=30')
                    if 'PR11_INVERSE_RESPONSE_HELD_AFTER_REAL_PATCH' in logs: break
                    if delivery.done():
                        claimed=await delivery
                        if not claimed:
                            # The database clock owns queue eligibility. A local
                            # wall-clock comparison can become due slightly first.
                            break
                        pytest.fail('Inverse delivery ended before the held-response boundary')
                    await asyncio.sleep(.5)
                else: pytest.fail('Held-response boundary not reached')
                if delivery.done() and not delivery.result():
                    await asyncio.sleep(1)
                    continue
                await cancel(result['app'],result['order_id'])
                await delivery
                canceled=True
                report['cancellation_submitted_during_inverse_response_hold']=True
            elif case!='worker_restart': await queue.run_once()
            elif worker is not None and worker.poll() is not None:
                pytest.fail('Real verification Worker exited unexpectedly')
            run,task,order=await state()
            if case=='inverse_crash' and task.status=='SUBMITTING' and not restarted:
                # The pre-PATCH SUBMITTING transaction survived an abrupt process
                # exit after the actual write. Reconnect only after container recovery.
                until=time.monotonic()+120
                while time.monotonic()<until:
                    pods=json.loads(op.remote('kubectl get pods -n '+NS+' -l app=pr10-executor -o json'))['items']
                    recovered=[p for p in pods if any(s.get('ready') and s.get('restartCount',0)>=1
                        for s in p.get('status',{}).get('containerStatuses',[]))]
                    if recovered: break
                    await asyncio.sleep(2)
                else: pytest.fail('Executor container did not recover after injected crash')
                audits.extend(op.patch_audit(previous=True))
                assert any(x.get('process_exit_after_real_patch')==86 for x in audits)
                op.stop_forward();op.start_forward(local=False)
                restarted=True
                report['executor_crash_recovered_from_durable_submitting']=True
            phase=(task.status,order.status.value)
            if not phase_history or phase_history[-1]['phase']!=list(phase):
                phase_history.append({'at':datetime.now(UTC).isoformat(),'phase':list(phase),
                                      'attempts':task.compensation_attempts})
                print('LIVE_PHASE',case,task.status,order.status.value,task.compensation_attempts,flush=True)
            if case=='worker_restart' and not restarted and time.monotonic()-started>100:
                stop_worker()
                restart_executor()
                async with sessions() as session:
                    before_events=(await session.scalars(select(ExecutionEvent.sequence).where(
                        ExecutionEvent.execution_id==run_id))).all()
                await adapter.verify(run_id,delivered_tokens[0])
                async with sessions() as session:
                    after_events=(await session.scalars(select(ExecutionEvent.sequence).where(
                        ExecutionEvent.execution_id==run_id))).all()
                assert before_events==after_events,'Old delivery token changed the durable ledger'
                report['old_delivery_token_rejected_after_restart']=True
                launch_worker()
                restarted=True
                report['worker_process_restarted']=True
            if task.status=='COMPENSATING' and not blocked and case=='compensation_blocked':
                target=op.target()
                op.apply({'apiVersion':'policy/v1','kind':'PodDisruptionBudget',
                    'metadata':{'name':'pr11-compensation-block','namespace':NS},
                    'spec':{'minAvailable':5,'selector':{'matchLabels':target['spec']['selector']['matchLabels']}}})
                blocked=True
            if task.status=='COMPENSATING' and not blocked and case=='inverse_rejected':
                name='pr11-acceptance-inverse-rejection'
                op.apply({'apiVersion':'admissionregistration.k8s.io/v1','kind':'ValidatingAdmissionPolicy',
                    'metadata':{'name':name},'spec':{'failurePolicy':'Fail',
                    'matchConstraints':{'resourceRules':[{'apiGroups':['apps'],'apiVersions':['v1'],
                        'operations':['UPDATE'],'resources':['deployments'],'scope':'Namespaced'}]},
                    'matchConditions':[{'name':'exact-isolated-executor-target',
                        'expression':"request.userInfo.username == 'system:serviceaccount:k8sagentsystem:pr10-executor' && request.namespace == 'k8sagentsystem' && request.name == 'pr10-test-web'"}],
                    'validations':[{'expression':'request.dryRun == true || object.spec.replicas >= oldObject.spec.replicas',
                        'message':'PR11 acceptance-only inverse write rejection after allowed dry-run'}]}})
                op.apply({'apiVersion':'admissionregistration.k8s.io/v1','kind':'ValidatingAdmissionPolicyBinding',
                    'metadata':{'name':name},'spec':{'policyName':name,'validationActions':['Deny']}})
                await asyncio.sleep(3)
                policy=op.get('validatingadmissionpolicy',name,None)
                assert not policy.get('status',{}).get('typeChecking',{}).get('expressionWarnings')
                blocked=True
            if task.status=='COMPENSATING' and 'failure_signals' not in report:
                report['failure_signals']=signals()
            if task.status=='COMPENSATING' and case=='cancel_compensating' and not canceled:
                await cancel(result['app'],result['order_id']);canceled=True
            if task.status=='ROLLBACK_OBSERVING' and not compensated:
                compensated=True
                if case=='cancel_rollback':
                    await cancel(result['app'],result['order_id']);canceled=True
                elif case=='compensation':
                    assert op.target()['spec']['replicas']==4
                    op.fault('normal')
            if task.status in {'COMPLETE','ESCALATED'}: break
            await asyncio.sleep(2)
        else: pytest.fail('Real-time failure case deadline exceeded; preserve ledger')
        stop_worker()
        if case=='inverse_response_lost':
            restart_executor()
            # Retry with a new dispatcher after the process restart; terminal intent
            # must remain terminal even though the actual replicas equal baseline.
            queue=VerificationQueue(sessions,HTTPSExecutor(ExecutionSettings.from_environment()))
        for _ in range(3):
            assert not await queue.run_once()
        audits.extend(op.patch_audit())
        real_patches=[x for x in audits if not x['dry_run']]
        expected=2 if case in {'compensation','inverse_response_lost','inverse_crash','inverse_rejected','cancel_rollback','cancel_inflight'} else 1
        assert len(real_patches)==expected,audits
        if case=='inverse_rejected':
            assert [x['returned'] for x in real_patches]==[True,False],audits
            assert op.target()['spec']['replicas']==5
        else:
            assert all(x['returned'] for x in real_patches),audits
        run,task,order=await state()
        report['terminal_signals']=signals()
        async with sessions() as session:
            actions=list(await session.scalars(select(ExecutionEvent.action).where(ExecutionEvent.execution_id==run_id)))
        if case in {'inverse_response_lost','inverse_crash','inverse_rejected'}:
            assert actions.count('COMPENSATION_SUBMITTING')==1 and 'COMPENSATION_APPLIED' not in actions
        elif case in {'compensation','cancel_rollback','cancel_inflight'}:
            assert actions.count('COMPENSATION_SUBMITTING')==actions.count('COMPENSATION_APPLIED')==1
        else:
            assert 'COMPENSATION_SUBMITTING' not in actions and 'COMPENSATION_APPLIED' not in actions
        if case=='compensation':
            assert task.status=='COMPLETE' and order.status==WorkOrderStatus.ROLLED_BACK,task.result
            assert task.result['business_health']=='healthy' and task.compensation_attempts==1
            assert run.active and op.target()['spec']['replicas']==4
        elif case=='worker_restart':
            assert restarted and order.status==WorkOrderStatus.RESOLVED and not run.active,task.result
            assert task.compensation_attempts==0
        else:
            assert order.status==WorkOrderStatus.ESCALATED and run.active,task.result
            assert task.compensation_attempts==(1 if case in {'inverse_response_lost','inverse_crash','inverse_rejected','cancel_rollback','cancel_inflight'} else 0)
            reason=task.result['reason']
            if case=='target_drift': assert reason=='target_changed'
            if case.startswith('cancel_'): assert reason=='verification_canceled'
            if case=='inverse_response_lost':
                assert reason=='compensation_effect_unknown'
                assert sum(bool(x.get('response_discarded')) for x in audits)==1
                assert op.target()['spec']['replicas']==4
            if case=='inverse_rejected': assert reason=='compensation_effect_unknown'
            if case=='inverse_crash':
                assert restarted and reason=='compensation_effect_unknown'
                assert op.target()['spec']['replicas']==4
                async with sessions() as session:
                    assert await session.scalar(select(ExecutionEvent.id).where(ExecutionEvent.execution_id==run_id,
                        ExecutionEvent.action=='COMPENSATION_RECONCILED'))
            if case in {'compensation_blocked','expired'}: assert reason=='compensation_precheck_failed'
            if case in {'missing','low_traffic','stale'}:
                assert reason=='health_insufficient' and task.result['business_health']!='healthy',task.result
            if case in {'alert_persists','restart_failure'}:
                assert reason=='health_unhealthy',task.result
                assert float(report['terminal_signals']['alert_firing'][0]['value'][1])==1
            if case=='low_traffic':
                assert float(report['terminal_signals']['requests'][0]['value'][1])<20
            if case=='stale':
                assert float(report['terminal_signals']['probe_completion_age'][0]['value'][1])>60
            if case=='missing':
                assert not report['terminal_signals']['scrape_up'] or all(float(x['value'][1])==0 for x in report['terminal_signals']['scrape_up'])
        report.update(passed=True,patch_audit=audits)
    finally:
        stop_worker()
        try:
            async with sessions() as session:
                run=await session.scalar(select(ExecutionRun))
                if run:
                    task=await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==run.id))
                    order=await session.get(WorkOrder,run.work_order_id)
                    events=(await session.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id==run.id)
                        .order_by(ExecutionEvent.sequence))).all()
                    report.update(execution_id=str(run.id),work_order_id=str(run.work_order_id),
                        order_status=order.status.value,target_mutex_active=run.active,
                        verification_status=task.status if task else None,result=task.result if task else None,
                        verification_started_at=task.started_at.isoformat() if task else None,
                        verification_deadline=task.deadline.isoformat() if task else None,
                        verification_generation=task.generation if task else None,
                        compensation_attempts=task.compensation_attempts if task else None,
                        events=[{'sequence':e.sequence,'action':e.action,'created_at':e.created_at.isoformat(),
                                 'payload':e.payload} for e in events])
            report.update(elapsed_seconds=round(time.monotonic()-started,2),phase_history=phase_history,
                          patch_audit=audits)
            prefix.with_suffix('.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        finally:
            op.close()
