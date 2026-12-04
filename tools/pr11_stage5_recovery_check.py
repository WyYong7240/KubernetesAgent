"""Read restored ledgers with restricted roles; manual-release API on clone only."""
import asyncio
from datetime import datetime, UTC
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import httpx
from dotenv import dotenv_values
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from app.core.config import Settings
from app.main import create_app
from app.db.models import WorkOrder
from app.execution.models import ExecutionRun, ExecutionEvent
from app.security.config import SecuritySettings
from app.security.database import validate_runtime_database
from test_pr7_security import authenticate, PASSWORD
from app.security.passwords import hash_password


async def main(receipt):
    backup = json.loads(Path(receipt).read_text())
    assert backup['passed'] and backup['destination_database'].startswith('pr11_restore_')
    destination = backup['destination_database']
    report = {'database':destination,'passed':False,'original_ledgers_modified':False,
              'executor_started':False,'cluster_mutations':0,'checked_at':datetime.now(UTC).isoformat()}
    engines=[]
    try:
        # Validate both restricted identities and every ledger in representative
        # completed and uncertain sessions. No queue is run after restoring.
        for folder in ['pr11-acceptance','pr11-stage4-inverse_crash-3b9ad087',
                       'pr11-stage4-alert_persists-a4934772']:
            private=Path.home()/'.k8sagent'/folder
            for role in ['api','executor']:
                url=make_url((private/(role+'-url')).read_text().strip()).set(database=destination)
                e=create_async_engine(url,hide_parameters=True);engines.append(e)
                await validate_runtime_database(e)
                async with e.connect() as c:
                    count=await c.scalar(text('SELECT count(*) FROM execution_events'))
                report.setdefault('runtime_checks',[]).append({'session':folder,'role':role,'events':count,'passed':True})
        # Use the restored escalation; preserve original evidence on source DB.
        private=Path.home()/'.k8sagent/pr11-stage4-alert_persists-a4934772'
        v=dotenv_values(private/'control.env')
        for k,value in v.items():
            if value is not None:os.environ[k]=value
        security=SecuritySettings(password_hash=hash_password(PASSWORD),cluster=v['AUTH_CLUSTER_ID'],
            namespaces=('k8sagentsystem',),origins=('http://127.0.0.1:5173',),secure_cookie=False,
            service_token='s'*48,dagger_keys=(('key-1','d'*48),))
        e=engines[-2]
        sessions=async_sessionmaker(e,expire_on_commit=False)
        async with sessions() as s:
            run=await s.scalar(select(ExecutionRun))
            order=await s.get(WorkOrder,run.work_order_id)
            assert run.active and order.status.value=='ESCALATED'
            prefix=f'/api/v1/work-orders/{order.id}/executions/{run.id}'
            revision=order.control_revision
            execution_id=run.id
        app=create_app(Settings(environment='test'),security=security)
        app.state.session_factory=sessions
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://127.0.0.1') as client:
            await authenticate(client)
            observed=await client.get(prefix+'/recovery-observation')
            assert observed.status_code==200, 'Live MCP recovery observation failed: '+str(observed.status_code)
            observation=observed.json()
            body={'request_id':str(uuid4()),'control_revision':revision,
                'expected_uid':observation['uid'],'expected_resource_version':observation['resource_version'],
                'reason':'PR11 isolated restored-ledger drill; executor stopped, original audit retained, target reviewed',
                'evidence_reference':'artifact://'+Path(receipt).name}
            wrong=await client.post(prefix+'/release',json={**body,'expected_resource_version':'stale-drill'})
            assert wrong.status_code==409
            response=await client.post(prefix+'/release',json=body)
            assert response.status_code==200,'Release failed: '+str(response.status_code)
            retry=await client.post(prefix+'/release',json=body)
            assert retry.status_code==200
        async with sessions() as s:
            run=await s.get(ExecutionRun,execution_id)
            order=await s.get(WorkOrder,run.work_order_id)
            events=(await s.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id==run.id,
                ExecutionEvent.action=='MANUAL_RELEASE'))).all()
            assert not run.active and order.status.value=='ESCALATED' and len(events)==1
        report.update(passed=True,live_observation=observation,stale_observation_rejected=True,
            manual_release_recorded_once=True,order_status='ESCALATED',target_mutex_active=False,
            limitation='API exercise on restored clone; browser UI and checkpoint application resume still pending')
    except Exception as error:
        report['failure_type']=type(error).__name__
        raise
    finally:
        output=ROOT/'dist'/('pr11-stage5-recovery-check-'+destination+'.json')
        output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(output)
        for e in engines:await e.dispose()


if __name__=='__main__':asyncio.run(main(sys.argv[1]))
