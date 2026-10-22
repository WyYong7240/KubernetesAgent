"""Chat turns serialize per thread on real PostgreSQL."""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.agent_service.config import AgentServiceSettings
from app.agent_service.main import create_app
from app.db.models import AgentMessage, AgentSession
from test_agent_chat import StubAgent


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


class SlowStubAgent(StubAgent):
    async def respond(self, history, message):
        await asyncio.sleep(0.05)
        return await super().respond(history, message)


@pytest.fixture
async def chat_api(request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for chat concurrency tests")
    schema = "pr5_chat_" + uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))

    def migrate(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")

    async with admin.begin() as connection:
        await connection.execute(CreateSchema(schema))
    try:
        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        settings = AgentServiceSettings(database_url=url, model="recorded")
        app = create_app(settings)
        app.state.agent_settings = settings
        app.state.session_factory = sessions
        app.state.chat_agent = SlowStubAgent()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
            yield client, sessions
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


async def test_concurrent_turns_on_one_thread_are_serialized(chat_api):
    client, sessions = chat_api
    first = await client.post("/api/chat", json={"message": "hello", "thread_id": "shared"})
    assert first.status_code == 200

    responses = await asyncio.gather(
        client.post("/api/chat", json={"message": "one", "thread_id": "shared"}),
        client.post("/api/chat", json={"message": "two", "thread_id": "shared"}),
    )
    assert [response.status_code for response in responses] == [200, 200]
    async with sessions() as session:
        assert await session.scalar(select(func.count(AgentSession.id))) == 1
        messages = list(
            (await session.scalars(select(AgentMessage).order_by(AgentMessage.sequence))).all()
        )
    assert [message.sequence for message in messages] == [1, 2, 3, 4, 5, 6]
    assert [message.role.value for message in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]


async def test_chat_session_is_visible_through_the_session_view(chat_api):
    client, sessions = chat_api
    await client.post("/api/chat", json={"message": "hello", "thread_id": "visible"})
    async with sessions() as session:
        agent_session = await session.scalar(select(AgentSession))
    response = await client.get(f"/internal/v1/sessions/{agent_session.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["session_type"] == "chat"
    assert [message["role"] for message in body["messages"]] == ["user", "assistant"]
