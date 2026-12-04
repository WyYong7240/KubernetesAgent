"""Local browser acceptance harness; never runs against existing work-order tables.

Run from the repo root with `python tests/workbench_server.py`. Close with Ctrl+C to drop
the private pr3_ui_* schema. Chat is an explicitly labelled HTTP test double.
"""
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alembic import command
from alembic.config import Config
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
import uvicorn

from app.core.config import PROJECT_ROOT, Settings
from app.main import create_app
from app.models.api import RootCauseEventCreate
from app.work_orders.handlers import DemoHandler
from app.work_orders.service import WorkOrderService
from app.work_orders.worker import ContextWorker


app = create_app(Settings(environment="test"))
original_lifespan = app.router.lifespan_context


@asynccontextmanager
async def acceptance_lifespan(app):
    url = Settings.from_environment().database_url
    if not url:
        raise RuntimeError("Configure a local PostgreSQL DATABASE_URL first")
    schema = "pr3_ui_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with admin.begin() as connection:
        await connection.execute(CreateSchema(schema))
    try:
        def migrate(connection):
            config = Config(str(PROJECT_ROOT / "alembic.ini"))
            config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        samples = [
            ("支付服务数据库连接池耗尽，接口响应延迟升高", "payments", "payment-api"),
            ("订单服务 Pod 反复重启，等待人工确认影响范围", "orders", "order-service"),
            ("入口网关 5xx 错误率升高", "gateway", "ingress-nginx"),
            ("库存服务可用副本数低于预期", "inventory", "stock-api"),
        ]
        for index in range(15):
            summary, namespace, workload = samples[index % len(samples)]
            payload = RootCauseEventCreate(
                source="dagger" if index % 3 else "monitor", external_event_id=f"browser-{index}",
                occurred_at=datetime.now(UTC), scope={"cluster": "local-acceptance", "namespace": namespace, "workload": {"kind": "Deployment", "name": workload}},
                root_cause={"summary": summary if index < 14 else "浏览器联调：等待人工确认后触发处理", "confidence": .87},
                labels={"test_only": "true", "api_key": "must-be-redacted"},
                automation_mode="auto_triage" if index in (12, 13) else "manual_only",
            )
            async with sessions() as session:
                await WorkOrderService(session).ingest_event(payload, queue_name="demo:browser" if index == 13 else "context")
        handler = DemoHandler()
        # Only the isolated demo queue is processed; the real context queue stays untouched.
        await ContextWorker(sessions, owner="browser-demo-worker", handler=handler, queue_name="demo:browser").run_once()
        async with original_lifespan(app):
            app.state.session_factory = sessions
            print(f"Browser acceptance ready: isolated schema {schema}; Chat uses a test double", flush=True)
            yield
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


app.router.lifespan_context = acceptance_lifespan


class ChatInput(BaseModel):
    message: str
    thread_id: str


@app.post("/api/chat")
async def chat_double(message: ChatInput):
    return {"reply": f"**浏览器联调测试替身**：已收到消息。线程 `{message.thread_id}`。\n\n此回复仅验证 Chat UI 的 HTTP 契约与展示。\n\n<img src=x onerror=\"alert('unsafe')\">"}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=38890)
