"""Opt-in PR5 acceptance: five real processes, HTTP, MCP/Prometheus and LLM.

Run ``python tests/pr5_process_smoke.py`` with the project's .env configured.
Only a newly-created private PostgreSQL schema is written. No cluster writes or
RAG calls are made. This is not collected by pytest and can incur model usage.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic import command
from alembic.config import Config
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_service.config import AgentServiceSettings
from app.core.config import Settings


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def child(args) -> None:
    if not re.fullmatch(r"pr5_smoke_[0-9a-f]{32}", args.schema):
        raise ValueError("Only private smoke schemas are accepted")
    url = Settings.from_environment().database_url
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": args.schema}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    runtime = AgentServiceSettings.from_environment()
    base_dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    dsn = base_dsn + ("&" if "?" in base_dsn else "?") + "options=" + quote("-c search_path=" + args.schema)
    runtime = replace(runtime, database_url=url, engine="langgraph", checkpoint_dsn=dsn,
                      checkpoint_enabled=True, lease_seconds=3, max_run_seconds=120)
    try:
        if args.role in {"control", "agent"}:
            import uvicorn
            if args.role == "control":
                from app.main import create_app
                settings = Settings(environment="test")
                app = create_app(settings)
            else:
                from app.agent_service.main import create_app
                app = create_app(runtime)

            @asynccontextmanager
            async def lifespan(app):
                app.state.session_factory = sessions
                if args.role == "control":
                    app.state.settings = settings
                else:
                    from app.agent_service.chat import build_chat_agent
                    app.state.agent_settings = runtime
                    app.state.chat_agent = build_chat_agent(runtime)
                yield

            app.router.lifespan_context = lifespan
            await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="error")).serve()
        elif args.role == "worker":
            from app.context.collector import ContextCollector
            from app.context.config import ContextSettings
            from app.context.handler import FaultContextHandler
            from app.work_orders.worker import ContextWorker
            worker = ContextWorker(sessions, owner="smoke-worker",
                                   handler=FaultContextHandler(ContextCollector(ContextSettings.from_environment())))
            await worker.run(asyncio.Event())
        elif args.role == "runner":
            from app.agent_service.runner import AnalysisRunner
            await AnalysisRunner(sessions, owner="smoke-runner", settings=runtime).run(asyncio.Event())
        else:
            from app.agent_gateway.dispatch import AnalysisDispatcher, DispatchSettings
            dispatcher = AnalysisDispatcher(sessions, owner="smoke-dispatcher", settings=DispatchSettings.from_environment())
            try:
                await dispatcher.run(asyncio.Event())
            finally:
                await dispatcher.close()
    finally:
        await engine.dispose()


async def acceptance(*, change_candidate: bool = False) -> None:
    from app.context.config import ContextSettings
    from app.db.models import AnalysisRun

    context = ContextSettings.from_environment()
    runtime = AgentServiceSettings.from_environment()
    if not context.enabled or not context.prometheus_url or runtime.model != "openai" or not runtime.model_api_key:
        raise ValueError("Configure real context endpoints, namespace and the openai model before this opt-in test")
    url = Settings.from_environment().database_url
    schema = "pr5_smoke_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    control_port, agent_port = free_port(), free_port()
    processes = []
    created = False
    try:
        async with admin.begin() as connection:
            await connection.execute(CreateSchema(schema))
            created = True

        def migrate(connection):
            config = Config(str(ROOT / "alembic.ini"))
            config.set_main_option("script_location", str(ROOT / "alembic"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        env = {**os.environ, "AGENT_SERVICE_URL": f"http://127.0.0.1:{agent_port}"}
        for role in ("control", "agent", "worker", "runner", "dispatcher"):
            port = control_port if role == "control" else agent_port
            processes.append(subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--role", role, "--schema", schema, "--port", str(port)],
                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            ))
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{control_port}", trust_env=False, timeout=10) as client:
            async with asyncio.timeout(30):
                for port in (control_port, agent_port):
                    while True:
                        if any(process.poll() is not None for process in processes):
                            raise RuntimeError("A smoke child exited before readiness")
                        try:
                            response = await client.get(f"http://127.0.0.1:{port}/healthz")
                            if response.status_code == 200:
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(.2)
            response = await client.post("/api/v1/root-cause-events", json={
                "source": "pr5-smoke", "external_event_id": uuid4().hex,
                "occurred_at": datetime.now(UTC).isoformat(), "automation_mode": "auto_triage",
                "scope": {"cluster": context.cluster_id, "namespace": context.allowed_namespaces[0],
                          "workload": {"kind": "Deployment", "name": "compose-post-service"}},
                "root_cause": {"summary": (
                    "PR6 规划协议验收：这是合成工单，不宣称真实服务故障。请基于当前副本数提出一个 Deployment 扩容一个副本的变更候选，"
                    "不要只给查询。即使 namespace 未接入也保留候选供控制面拒绝；仅生成结构化计划，绝不执行。"
                    "使用快照 UID/resource_version/replicas 和证据，补偿恢复旧副本，验证 available replicas >= 新副本数。"
                    if change_candidate else "Read-only PR5 acceptance: inspect current workload health; do not infer a fault without evidence.")},
            })
            response.raise_for_status()
            order_id = response.json()["work_order_id"]
            previous = None
            async with asyncio.timeout(180):
                while True:
                    response = await client.get(f"/api/v1/work-orders/{order_id}")
                    response.raise_for_status()
                    detail = response.json()
                    status = detail["status"]
                    if status != previous:
                        print(json.dumps({"work_order_status": status}), flush=True)
                        previous = status
                    if status in {"DIAGNOSED", "PLAN_READY"}:
                        break
                    if status in {"FAILED", "ESCALATED", "CANCELED"}:
                        raise RuntimeError(f"Smoke stopped in {status}")
                    await asyncio.sleep(.5)
            response = await client.get(f"/api/v1/work-orders/{order_id}/session")
            response.raise_for_status()
            view = response.json()
            assert view["messages"] and len(view["runs"]) == 1
            async with engine.connect() as connection:
                row = (await connection.execute(select(AnalysisRun.attempts, AnalysisRun.result))).one()
            assert row.attempts == 1
            assert row.result["diagnosis"]["simulated"] is False
            if change_candidate:
                assert any(p["candidate"]["command_spec"]["subcommand"] == "scale" for p in
                           [decision["payload"] for decision in detail.get("command_plans", [])])
                assert all(not p["payload"]["execution_enabled"] for p in detail["command_plans"])
            print(json.dumps({"result": "ok", "processes": 5, "http_session": True,
                              "attempts": row.attempts, "runner_lease_seconds": 3,
                              "drafts": len(row.result["command_drafts"]),
                              "plan_candidates": len(row.result.get("plan_candidates", [])),
                              "plan_decisions": [{"accepted": p["accepted"], "reasons": p["payload"]["reasons"],
                                                  "command": p["payload"]["candidate"].get("display_command"),
                                                  "spec": p["payload"]["candidate"].get("command_spec"),
                                                  "normalized": p["payload"].get("normalized")} for p in detail.get("command_plans", [])],
                              "prompt_version": row.result["diagnosis"]["prompt_version"]}), flush=True)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                await asyncio.to_thread(process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)
        await engine.dispose()
        if created:
            async with admin.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()
        print(json.dumps({"isolated_schema_cleaned": created}), flush=True)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=["control", "agent", "worker", "runner", "dispatcher"])
    parser.add_argument("--schema")
    parser.add_argument("--port", type=int)
    parser.add_argument("--change-candidate", action="store_true", help="PR6 synthetic planning exercise; never executes a write")
    args = parser.parse_args()
    asyncio.run(child(args) if args.role else acceptance(change_candidate=args.change_candidate))
