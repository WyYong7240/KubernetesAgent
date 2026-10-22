"""Chat compatibility endpoint: thread-bound sessions, history bounds, fail-closed model."""

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agent_service.config import AgentServiceSettings
from app.agent_service.main import create_app
from app.db import models  # noqa: F401 - register mappings
from app.db.base import Base
from app.db.models import AgentMessage, AgentSession
from app.models.enums import AgentMessageRole


class StubChatModel:
    name = "stub"
    simulated = False

    def __init__(self):
        self.calls: list[list[dict[str, str]]] = []

    async def reply(self, messages):
        self.calls.append(messages)
        return f"stub reply {len(self.calls)}"


@pytest.fixture
async def chat_app():
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(database_url="sqlite+aiosqlite://", model="recorded")
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    model = StubChatModel()
    app.state.chat_model = model
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        yield client, sessions, model, app
    await engine.dispose()


async def test_first_turn_creates_chat_session(chat_app):
    client, sessions, model, _ = chat_app
    response = await client.post("/api/chat", json={"message": "hello", "thread_id": "thread-1"})
    assert response.status_code == 200
    assert response.json()["reply"] == "stub reply 1"

    async with sessions() as session:
        assert await session.scalar(select(func.count(AgentSession.id))) == 1
        stored = await session.scalar(select(AgentSession))
        assert stored.session_type.value == "chat"
        assert stored.external_thread_id == "thread-1"
        messages = list((await session.scalars(select(AgentMessage).order_by(AgentMessage.sequence))).all())
    assert [(m.role.value, m.content) for m in messages] == [("user", "hello"), ("assistant", "stub reply 1")]
    assert model.calls[0][0]["role"] == "system"
    assert model.calls[0][-1] == {"role": "user", "content": "hello"}


async def test_same_thread_reuses_session_and_history(chat_app):
    client, sessions, model, _ = chat_app
    await client.post("/api/chat", json={"message": "first", "thread_id": "thread-1"})
    await client.post("/api/chat", json={"message": "second", "thread_id": "thread-1"})
    async with sessions() as session:
        assert await session.scalar(select(func.count(AgentSession.id))) == 1
        messages = list((await session.scalars(select(AgentMessage).order_by(AgentMessage.sequence))).all())
    assert [m.content for m in messages] == ["first", "stub reply 1", "second", "stub reply 2"]
    # The second call sees the first exchange as bounded history.
    history = [item["content"] for item in model.calls[1]]
    assert "first" in history and "stub reply 1" in history


async def test_different_threads_get_separate_sessions(chat_app):
    client, sessions, _, _ = chat_app
    await client.post("/api/chat", json={"message": "a", "thread_id": "thread-a"})
    await client.post("/api/chat", json={"message": "b", "thread_id": "thread-b"})
    async with sessions() as session:
        assert await session.scalar(select(func.count(AgentSession.id))) == 2


async def test_missing_model_fails_closed(chat_app):
    client, _, _, app = chat_app
    app.state.chat_model = None
    response = await client.post("/api/chat", json={"message": "hello", "thread_id": "thread-1"})
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"]


async def test_history_is_bounded_by_setting():
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    settings = AgentServiceSettings(
        database_url="sqlite+aiosqlite://", model="recorded", chat_history_limit=2
    )
    app = create_app(settings)
    app.state.agent_settings = settings
    app.state.session_factory = sessions
    model = StubChatModel()
    app.state.chat_model = model

    async with sessions() as session:
        agent_session = AgentSession(
            session_type="chat", external_thread_id="bounded", title="bounded"
        )
        session.add(agent_session)
        await session.flush()
        for sequence in range(1, 7):
            role = AgentMessageRole.USER if sequence % 2 else AgentMessageRole.ASSISTANT
            session.add(
                AgentMessage(
                    session_id=agent_session.id,
                    role=role,
                    content=f"old-{sequence}",
                    sequence=sequence,
                )
            )
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        response = await client.post("/api/chat", json={"message": "new", "thread_id": "bounded"})
    assert response.status_code == 200
    # system + two bounded history messages + the new user message
    assert len(model.calls[0]) == 4
    assert [item["content"] for item in model.calls[0][1:]] == ["old-5", "old-6", "new"]
    await engine.dispose()


async def test_blank_thread_id_is_rejected(chat_app):
    client, _, _, _ = chat_app
    response = await client.post("/api/chat", json={"message": "hello", "thread_id": "   "})
    assert response.status_code == 422
