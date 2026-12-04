"""Opt-in controlled HTTP failure, real model, persisted event-to-health pipeline."""
import asyncio
from dataclasses import replace
from datetime import datetime, UTC
import json
import os
from pathlib import Path
import shlex
import sys
import time
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
from dotenv import dotenv_values
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

import test_pr11_live_execution as normal
import test_execution_live as live
from app.agent_gateway.client import HttpAgentGateway
from app.agent_gateway.dispatch import AnalysisDispatcher, DispatchSettings
from app.agent_service.config import AgentServiceSettings
from app.agent_service.main import create_app as agent_app
from app.agent_service.runner import AnalysisRunner
from app.agent_service.graph import postgres_checkpointer
from app.context.config import ContextSettings
from app.context.collector import ContextCollector
from app.context.handler import FaultContextHandler
from app.db.models import WorkOrder, CommandPlan, AgentAnalysisRequest, AnalysisRun
from app.execution.config import ExecutionSettings
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.remote import HTTPSExecutor
from app.models.api import RootCauseEventCreate
from app.models.enums import WorkOrderStatus
from app.verification.models import VerificationRun
from app.verification.service import VerificationQueue
from app.work_orders.worker import ContextWorker
from app.work_orders.service import WorkOrderService

normal.PRIVATE=Path(os.environ.get('PR11_STAGE4_PRIVATE',str(normal.PRIVATE)))
database=normal.database
security=normal.security
pytestmark=[pytest.mark.postgres,pytest.mark.skipif(os.getenv('PR11_STAGE4_CASE')!='controlled_incident',
    reason='Explicit controlled incident operator required')]


async def test_controlled_incident(database,security,monkeypatch):
    sys.path.insert(0,str(Path.cwd()/'tools'))
    from pr11_live_operator import Operator, NS
    private=Path(os.environ['PR11_STAGE4_PRIVATE'])
    prefix=Path(os.environ['PR11_STAGE4_PREFIX'])
    sessions=database[0]
    op=Operator(os.environ['PR11_SSH_USER'],os.environ['PR11_SSH_PASSWORD'])
    report={'passed':False,'controlled_fault':True,'model_diagnosis_verified':False,
            'schema':database[2],'events':[],'candidate_source':'real model, unedited'}
    def event(name,**fields):
        item={'phase':name,'time':datetime.now(UTC).isoformat(),**fields}
        report['events'].append(item);print(json.dumps(item),flush=True)
        Path(str(prefix)+'.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    try:
        monkeypatch.setenv('OPERATION_POLICY_FILE',str(Path.cwd()/'deploy/pr8-operation-policy.json'))
        monkeypatch.setenv('APPROVAL_POLICY_FILE',str(private/'approval-policy.json'))
        monkeypatch.setenv('VALIDATION_CLUSTER_ID','cluster-192-168-3-221')
        monkeypatch.setenv('VALIDATION_ALLOWED_NAMESPACES',NS)
        for kind,port,path,folder in [('SANDBOX',9443,'sandbox','pr8-sandbox'),('DRY_RUN',30444,'dry-run','pr8-validator')]:
            monkeypatch.setenv('VALIDATION_'+kind+'_URL',f'https://192.168.3.221:{port}/v1/{path}/validate')
            monkeypatch.setenv('VALIDATION_'+kind+'_CERT_DIR',str(Path.home()/'.k8sagent'/folder))
        config=ContextSettings.from_environment()
        before=await live.target_document(config,NS,'pr10-test-web')
        # Runtime-only nginx fault. Probes stay healthy; serving /index.html fails.
        document=op.target()
        pods=json.loads(await asyncio.to_thread(op.remote,'kubectl get pods -n '+NS+' -l app=pr10-test-web -o json'))['items']
        assert len(pods)==4 and document['spec']['replicas']==4
        fault='server { listen 8080; location = / { return 200 "ready\\n"; } location / { root /usr/share/nginx/html; } location = /index.html { return 503; } }'
        for pod in pods:
            assert pod['metadata']['ownerReferences'][0]['kind']=='ReplicaSet'
            command='kubectl exec -n '+NS+' '+pod['metadata']['name']+' -- sh -c '+shlex.quote(
                'printf %s '+shlex.quote(fault)+' > /etc/nginx/conf.d/default.conf && nginx -t && nginx -s reload')
            await asyncio.to_thread(op.remote,command)
        event('fault_injected',pod_uids=[p['metadata']['uid'] for p in pods],path='/index.html')
        # Actual Prometheus alert and error-rate query, no fabricated samples.
        import ssl
        policy=json.loads(Path('deploy/pr11-metrics/health-policy.json').read_text())['services'][0]
        ctx=ssl.create_default_context(cafile='deploy/pr11-metrics/ca.crt')
        async with httpx.AsyncClient(verify=ctx,trust_env=False,timeout=10) as metrics:
            deadline=time.monotonic()+240
            while time.monotonic()<deadline:
                values={}
                for key in ('error_rate','alert_firing'):
                    query=policy['queries'].get(key)
                    if query:
                        rows=(await metrics.get(policy['prometheus_url']+'/api/v1/query',params={'query':query})).json()['data']['result']
                        if len(rows)==1:values[key]=float(rows[0]['value'][1])
                if values.get('error_rate',0)>.5 and values.get('alert_firing')==1:
                    report['fault_metrics']=values;break
                await asyncio.sleep(5)
            else:pytest.fail('Controlled failure not visible in actual metrics')
        event('fault_observed',**report['fault_metrics'])
        # Canonical ingress service: observed symptom only, no injected cause label.
        incident=RootCauseEventCreate(source='pr11-controlled-observer',external_event_id=uuid4().hex,
            occurred_at=datetime.now(UTC),automation_mode='auto_triage',
            scope={'cluster':config.cluster_id,'namespace':NS,'workload':{'kind':'Deployment','name':'pr10-test-web'}},
            root_cause={'summary':'HTTP requests to /index.html return 503; Service health probe / remains successful. Investigate service errors using collected evidence.'})
        async with sessions() as session:
            _,order,_=await WorkOrderService(session).ingest_event(incident)
            order_id=order.id
        event('event_ingested',work_order_id=str(order_id))
        worker=ContextWorker(sessions,owner='pr11-stage5',handler=FaultContextHandler(ContextCollector(config)))
        assert await worker.run_once()
        async with sessions() as session:
            outbox=await session.scalar(select(AgentAnalysisRequest).where(AgentAnalysisRequest.work_order_id==order_id))
            assert outbox is not None,'Context collection did not create real analysis outbox'
            run_id=outbox.run_id
        event('context_persisted',run_id=str(run_id))
        # Owner provisions only new Checkpoint tables; runtime uses restricted role.
        schema=database[2]
        admin_url=make_url(dotenv_values('.env')['MIGRATION_DATABASE_URL'])
        admin_dsn=admin_url.set(drivername='postgresql').render_as_string(hide_password=False)+'?options='+quote('-c search_path='+schema)
        async with postgres_checkpointer(admin_dsn)():pass
        admin=create_async_engine(admin_url,hide_parameters=True)
        try:
            async with admin.begin() as c:
                role=json.loads((private/'state.json').read_text())['roles']['api']
                for table in ('checkpoints','checkpoint_blobs','checkpoint_writes'):
                    await c.execute(text(f'GRANT SELECT,INSERT,UPDATE,DELETE ON "{schema}"."{table}" TO "{role}"'))
                await c.execute(text(f'GRANT SELECT ON "{schema}".checkpoint_migrations TO "{role}"'))
        finally:await admin.dispose()
        runtime=replace(AgentServiceSettings.from_environment(),database_url=(private/'api-url').read_text().strip(),
            internal_token=security.service_token,
            checkpoint_dsn=make_url((private/'api-url').read_text().strip()).set(drivername='postgresql').render_as_string(hide_password=False),
            engine='langgraph',model='openai')
        report['model']={'name':runtime.model_name,'prompt_version':'pr6a-1','sdk_max_retries':1,'output_repair_max':1}
        app=agent_app(runtime,security=security)
        app.state.agent_settings=runtime;app.state.session_factory=sessions
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://127.0.0.1:38900') as client:
            gateway=HttpAgentGateway('http://127.0.0.1:38900',token=security.service_token,client=client)
            dispatcher=AnalysisDispatcher(sessions,owner='pr11-stage5',settings=DispatchSettings(),gateway=gateway)
            assert await dispatcher.dispatch_once()
            async with sessions() as s:
                submitted=await s.get(AgentAnalysisRequest,outbox.id)
                assert submitted.status.value=='SUBMITTED',submitted.last_error_code
            event('model_started')
            runner=AnalysisRunner(sessions,owner='pr11-stage5-real-model',settings=runtime)
            assert await runner.run_once()
            async with sessions() as s:
                analysis=await s.get(AnalysisRun,run_id)
                report['analysis_status']=analysis.status.value
                report['analysis_result']=analysis.result
                assert analysis.status.value=='SUCCEEDED',analysis.error_code
            assert await dispatcher.reconcile_once()
        async with sessions() as s:
            plans=(await s.scalars(select(CommandPlan).where(CommandPlan.work_order_id==order_id))).all()
            report['plans']=[{'id':str(p.id),'accepted':p.accepted,'payload':p.payload} for p in plans]
            choices=[p for p in plans if p.accepted and p.payload['normalized']['subcommand']=='restart']
            assert choices,'Model did not produce an independently accepted restart candidate; no substitute authored'
            plan=choices[0];order=await s.get(WorkOrder,order_id)
        event('model_candidate_accepted',plan_id=str(plan.id))
        # Existing production approval APIs, actual sandbox/dry-run and mTLS executor.
        result=await live.execute_prepared_plan(database,security,config,before,order,plan,restart=True)
        event('applied',execution_id=str(result['execution_id']))
        queue=VerificationQueue(sessions,HTTPSExecutor(ExecutionSettings.from_environment()))
        deadline=time.monotonic()+900
        while time.monotonic()<deadline:
            await queue.run_once()
            async with sessions() as s:
                task=await s.scalar(select(VerificationRun))
                if task and task.status in {'COMPLETE','ESCALATED'}:
                    order=await s.get(WorkOrder,order_id)
                    report['health_result']=task.result
                    assert task.status=='COMPLETE' and order.status==WorkOrderStatus.RESOLVED
                    report.update(passed=True,model_diagnosis_verified=True,order_status='RESOLVED')
                    event('continuous_health_confirmed');break
            await asyncio.sleep(2)
        else:pytest.fail('Continuous health observation deadline')
    finally:
        # If model/validation fails, explicitly restore runtime nginx configuration
        # from the image's own pre-fault deployment by rolling target Pods as an
        # operator action in outer cleanup; never label that as model recovery.
        if not report['passed']:
            await asyncio.to_thread(op.remote,'kubectl rollout restart deployment/pr10-test-web -n '+NS)
            await asyncio.to_thread(op.remote,'kubectl rollout status deployment/pr10-test-web -n '+NS+' --timeout=120s',timeout=130)
            report['operator_fault_cleanup']=True
        event('finished',passed=report['passed'])
        op.close()
