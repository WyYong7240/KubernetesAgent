"""Opt-in PR6A five-process, real MCP/Prometheus/model acceptance (model usage).
Writes only a private schema and never executes candidate commands.
"""
from __future__ import annotations
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import UTC, datetime
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from alembic import command
from alembic.config import Config
import httpx
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from app.core.config import Settings
from app.context.config import ContextSettings
from app.agent_service.config import AgentServiceSettings
from pr5_process_smoke import free_port


async def acceptance():
    context=ContextSettings.from_environment()
    runtime=AgentServiceSettings.from_environment()
    if runtime.model!='openai' or not runtime.model_api_key or not context.enabled:
        raise RuntimeError('Real model and context endpoints must be configured')
    schema='pr5_smoke_'+uuid4().hex
    url=Settings.from_environment().database_url
    admin=create_async_engine(url)
    engine=create_async_engine(url,connect_args={'server_settings':{'search_path':schema}})
    processes=[];created=False
    control_port,agent_port=free_port(),free_port()
    try:
        async with admin.begin() as conn:
            await conn.execute(CreateSchema(schema));created=True
        def migrate(conn):
            config=Config(str(ROOT/'alembic.ini'));config.attributes['connection']=conn
            command.upgrade(config,'head')
        async with engine.begin() as conn:
            await conn.run_sync(migrate)
        env={**os.environ,'AGENT_SERVICE_URL':f'http://127.0.0.1:{agent_port}'}
        for role in ('control','agent','worker','runner','dispatcher'):
            processes.append(subprocess.Popen([sys.executable,str(ROOT/'tests/pr5_process_smoke.py'),'--role',role,'--schema',schema,'--port',str(control_port if role=='control' else agent_port)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0))
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{control_port}',trust_env=False,timeout=15) as client:
            async with asyncio.timeout(40):
                for port in (control_port,agent_port):
                    while True:
                        if any(p.poll() is not None for p in processes):raise RuntimeError('Smoke process exited')
                        try:
                            if (await client.get(f'http://127.0.0.1:{port}/healthz')).status_code==200:break
                        except httpx.TransportError:pass
                        await asyncio.sleep(.2)
            response=await client.post('/api/v1/root-cause-events',json={
                'source':'pr6a-interaction-smoke','external_event_id':uuid4().hex,'occurred_at':datetime.now(UTC).isoformat(),
                'automation_mode':'manual_only','scope':{'cluster':context.cluster_id,'namespace':context.allowed_namespaces[0],
                'workload':{'kind':'Deployment','name':'compose-post-service'}},
                'root_cause':{'summary':'PR6A 人工会话与草案协议验收：合成测试工单，不宣称真实服务故障；基于真实采集证据分析并提出候选，不执行任何命令。'}})
            response.raise_for_status();order_id=response.json()['work_order_id']
            endpoint=f'/api/v1/work-orders/{order_id}'
            async def detail():
                r=await client.get(endpoint);r.raise_for_status();return r.json()
            assert (await detail())['status']=='WAITING_MANUAL'
            r=await client.post(endpoint+'/trigger',headers={'X-Actor-Id':'pr6a-smoke'},json={'reason':'只读采集验收'});r.raise_for_status()
            async with asyncio.timeout(180):
                while True:
                    current=await detail()
                    if current['status']=='CONTEXT_READY':break
                    if current['status'] in ('FAILED','ESCALATED'):raise RuntimeError('Context failed: '+str(current.get('last_error_code')))
                    await asyncio.sleep(.5)
            await asyncio.sleep(1)
            current=await detail();assert current['status']=='CONTEXT_READY' and current['analysis_request'] is None
            empty=await client.get(endpoint+'/session');empty.raise_for_status();empty=empty.json()
            assert not empty['messages'] and not empty['runs']
            session_id=empty['agent_session_id']
            async def turn(message,initial=False):
                body={'request_id':str(uuid4()),'message':message,'kind':'plan' if initial else 'auto'}
                r=await client.post(endpoint+('/analyze' if initial else '/session/messages'),json=body);r.raise_for_status();accepted=r.json()
                async with asyncio.timeout(200):
                    while True:
                        current=await detail();request=current.get('analysis_request') or {}
                        if request.get('run_id')==accepted['run_id'] and request.get('status')=='CONFIRMED':break
                        if current['status'] in ('FAILED','ESCALATED') or request.get('status')=='FAILED':raise RuntimeError('Turn failed: '+str(request.get('last_error_code')))
                        await asyncio.sleep(.5)
                return current,accepted
            first,_=await turn('请基于已采集的证据完成首轮分析并生成首版自愈草案。明确这是规划验收，证据不足时不要编造故障。',True)
            assert first['analysis_request']['result']['diagnosis']['simulated'] is False
            first_generation=first['analysis_generation']
            discussion,accepted=await turn('请解释当前证据最支持哪些判断，还缺少哪些证据；不要生成新的自愈草案。')
            assert accepted['task_type']=='discussion'
            assert discussion['analysis_generation']==first_generation
            final,accepted=await turn('请结合本会话的讨论，再生成一版自愈草案。仅提出有证据支持的独立候选，不执行任何命令。')
            assert accepted['task_type']=='diagnose_and_plan' and final['analysis_generation']==first_generation+1
            r=await client.get(endpoint+'/session');r.raise_for_status();view=r.json()
            assert view['agent_session_id']==session_id and len(view['runs'])==3 and len(view['messages'])==9
            assert all(r['attempts']==1 for r in view['runs'])
            assert all(not p['payload']['execution_enabled'] for p in final['command_plans'])
            directory=(await client.get('/api/v1/work-order-sessions')).json()
            assert any(item['id']==order_id for item in directory['items'])
            print(json.dumps({'result':'ok','processes':5,'manual_gate':True,'real_model':True,'same_session':True,'turns':3,'messages':len(view['messages']),'candidate_versions':len(final['command_plans']),'status':final['status'],'cluster_writes':False}),flush=True)
    finally:
        for p in processes:
            if p.poll() is None:p.terminate()
        for p in processes:
            try:p.wait(timeout=10)
            except subprocess.TimeoutExpired:p.kill();p.wait(timeout=5)
        await engine.dispose()
        if created:
            async with admin.begin() as conn:await conn.execute(DropSchema(schema,cascade=True))
        await admin.dispose()

if __name__=='__main__':asyncio.run(acceptance())
