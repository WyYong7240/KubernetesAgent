"""Opt-in PR7 HTTP/browser acceptance in a private schema and temporary LOGIN role.

Uses recorded diagnosis, synthetic context and a labelled Chat test double.
No model usage, cluster access, or changes to the configured application schema.
Requires pytest dependencies, Node/playwright and installed Chrome for --browser.
"""
from __future__ import annotations
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from alembic import command
from alembic.config import Config
import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from app.core.config import Settings
from app.security.passwords import hash_password


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def serve_agent(port):
    import uvicorn
    from app.agent_service.main import create_app
    from app.agent_service.config import AgentServiceSettings
    app = create_app(AgentServiceSettings.from_environment())
    original = app.router.lifespan_context
    class FixtureChat:
        async def respond(self, history, message):
            return "PR7 浏览器测试回复：真实认证，Chat 使用明确测试替身。"
    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            app.state.chat_agent = FixtureChat()
            yield
    app.router.lifespan_context = lifespan
    await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")).serve()


async def acceptance(browser):
    from test_postgres_dispatcher import seed_context
    from app.security.ingress import signature
    from app.security.database import validate_runtime_database
    url = os.getenv("TEST_DATABASE_URL") or Settings.from_environment().database_url
    admin = create_async_engine(url)
    schema = "pr7_smoke_" + uuid4().hex
    role = "pr7_smoke_" + uuid4().hex
    role_password = secrets.token_hex(32)
    password = secrets.token_urlsafe(24)
    service_token, dagger_secret = secrets.token_urlsafe(40), secrets.token_urlsafe(40)
    ports = {key: free_port() for key in ("control", "agent", "ui")}
    processes, logs = [], []
    schema_created = role_created = False
    engine = runtime_engine = None
    log_dir = ROOT / ".tmp" / ("pr7-" + uuid4().hex)
    log_dir.mkdir(parents=True)
    try:
        async with admin.begin() as connection:
            await connection.execute(CreateSchema(schema))
            schema_created = True
        engine = create_async_engine(url, connect_args={"server_settings":{"search_path":schema}})
        def migrate(connection):
            config=Config(str(ROOT/"alembic.ini"));config.attributes["connection"]=connection
            command.upgrade(config,"head");command.check(config)
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        order_id=await seed_context((sessions,engine,schema))
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE ROLE "{role}" LOGIN PASSWORD \'{role_password}\' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'))
            role_created=True
            await connection.execute(text(f'ALTER ROLE "{role}" SET search_path TO "{schema}"'))
            await connection.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
            await connection.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"'))
            await connection.execute(text(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{role}"'))
            await connection.execute(text(f'REVOKE ALL ON "{schema}".alembic_version FROM "{role}"'))
            for table in ("audit_events","security_events","command_plans","workflow_policies"):
                await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".{table} FROM "{role}"'))
        runtime_url=admin.url.set(username=role,password=role_password).render_as_string(hide_password=False)
        runtime_engine=create_async_engine(runtime_url)
        await validate_runtime_database(runtime_engine)
        env={**os.environ,"DATABASE_URL":runtime_url,"AGENT_DATABASE_URL":runtime_url,
            "AUTH_MODE":"local","AUTH_USER_ID":"local-owner","AUTH_PASSWORD_HASH":hash_password(password),
            "AUTH_ROLES":"viewer,operator,admin,approver","AUTH_COOKIE_SECURE":"false",
            "AUTH_CLUSTER_ID":"cluster-test","CONTEXT_CLUSTER_ID":"cluster-test",
            "AUTH_ALLOWED_NAMESPACES":"social-network","CONTEXT_ALLOWED_NAMESPACES":"social-network",
            "AUTH_ALLOWED_ORIGINS":f'http://127.0.0.1:{ports["ui"]}',
            "AGENT_SERVICE_INTERNAL_TOKEN":service_token,"DAGGER_SIGNING_KEYS":"smoke:"+dagger_secret,
            "AGENT_SERVICE_URL":f'http://127.0.0.1:{ports["agent"]}',
            "AGENT_SERVICE_ENGINE":"langgraph","AGENT_SERVICE_MODEL":"recorded",
            "AGENT_SERVICE_CHECKPOINT_ENABLED":"false","AGENT_SERVICE_POLL_SECONDS":"0.1",
            "DISPATCH_POLL_SECONDS":"0.1","PR7_PASSWORD":password,
            **{f"PR7_{key.upper()}_PORT":str(value) for key,value in ports.items()}}
        commands = [
            [sys.executable,"-m","uvicorn","app.main:app","--host","127.0.0.1","--port",str(ports["control"]),"--log-level","warning"],
            [sys.executable,str(Path(__file__).resolve()),"--serve-agent",str(ports["agent"])],
            [sys.executable,"-m","app.agent_service.runner"],
            [sys.executable,"-m","app.agent_gateway.dispatch"],
        ]
        for index, cmd in enumerate(commands):
            log=(log_dir/f"process-{index}.log").open("w",encoding="utf-8");logs.append(log)
            processes.append(subprocess.Popen(cmd,cwd=ROOT,env=env,stdout=log,stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0))
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{ports["control"]}',trust_env=False,timeout=15) as client:
            async with asyncio.timeout(35):
                for key in ("control","agent"):
                    while True:
                        if any(p.poll() is not None for p in processes):
                            raise RuntimeError("Acceptance child exited; inspect ignored private smoke logs")
                        try:
                            if (await client.get(f'http://127.0.0.1:{ports[key]}/healthz')).status_code==200: break
                        except httpx.TransportError: pass
                        await asyncio.sleep(.2)
            assert (await client.get("/api/v1/work-orders/search")).status_code==401
            origin=env["AUTH_ALLOWED_ORIGINS"]
            response=await client.post("/api/v1/auth/login",headers={"Origin":origin},json={"username":"local-owner","password":password})
            assert response.status_code==200,response.text
            client.headers.update({"Origin":origin,"X-CSRF-Token":response.json()["csrf_token"]})
            async with asyncio.timeout(30):
                while True:
                    detail=(await client.get(f"/api/v1/work-orders/{order_id}")).json()
                    if detail["status"]=="DIAGNOSED": break
                    await asyncio.sleep(.3)
            view=await client.get(f"/api/v1/work-orders/{order_id}/session")
            assert view.status_code==200,view.text
            assert view.json()["messages"]
            # Real signed HTTP ingress, same event ID / fresh request ID stays idempotent.
            payload={"source":"dagger","external_event_id":"pr7-http-test","occurred_at":"2026-10-24T00:00:00Z",
                "scope":{"cluster":"cluster-test","namespace":"social-network"},"root_cause":{"summary":"Synthetic PR7 ingress acceptance"}}
            body=json.dumps(payload).encode();stamp=str(int(time.time()))
            for expected in (201,200):
                nonce=str(uuid4());headers={"Content-Type":"application/json","X-Dagger-Key-Id":"smoke","X-Dagger-Timestamp":stamp,
                    "X-Dagger-Request-Id":nonce,"X-Dagger-Signature":signature(dagger_secret,"smoke",stamp,nonce,body)}
                result=await client.post("/api/v1/root-cause-events",content=body,headers=headers)
                assert result.status_code==expected,result.text
            assert (await client.post("/api/v1/root-cause-events",content=body,headers=headers)).status_code==409
            assert (await client.post("/api/v1/auth/logout")).status_code==200
            assert (await client.get("/api/v1/auth/me")).status_code==401
        if browser:
            result=await asyncio.to_thread(subprocess.run,["node",str(ROOT/"tests/pr7_ui_smoke.cjs")],cwd=ROOT,env=env,
                capture_output=True,text=True,timeout=90,creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
            print(result.stdout)
            if result.returncode:
                # Test code/stack only; never print process environment or credential files.
                print(result.stderr)
                raise RuntimeError("PR7 browser acceptance failed")
        print(json.dumps({"result":"ok","real_login":True,"runtime_login_role":True,"four_process_recorded_analysis":True,
            "signed_http_ingress":True,"browser":browser,"model":"recorded","cluster_access":False}))
    finally:
        for process in processes:
            if process.poll() is None: process.terminate()
        for process in processes:
            try: process.wait(timeout=8)
            except subprocess.TimeoutExpired: process.kill();process.wait(timeout=5)
        for log in logs: log.close()
        if runtime_engine: await runtime_engine.dispose()
        if engine: await engine.dispose()
        async with admin.begin() as connection:
            if schema_created: await connection.execute(DropSchema(schema,cascade=True))
            if role_created: await connection.execute(text(f'DROP ROLE "{role}"'))
        await admin.dispose()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve-agent",type=int)
    parser.add_argument("--browser",action="store_true")
    args=parser.parse_args()
    if sys.platform=="win32": asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(serve_agent(args.serve_agent) if args.serve_agent else acceptance(args.browser))
