"""PR7 authentication, scope isolation and signed ingress against real PostgreSQL."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import time
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.main import create_app
from app.agent_service.main import create_app as agent_app
from app.agent_service.config import AgentServiceSettings
from app.db.models import AgentSession, AuditEvent, WorkOrder
from app.models.api import RootCauseEventCreate
from app.security.config import SecuritySettings
from app.security.database import validate_runtime_database
from app.security.ingress import signature
from app.security.models import AuthSession, LoginThrottle, SecurityEvent
from app.security.passwords import hash_password
from app.work_orders.service import WorkOrderService
from test_postgres_dispatcher import database
from test_postgres_api import event
from test_agent_service_api import make_request
from test_postgres_plans import migration_database

pytestmark = pytest.mark.postgres
PASSWORD = "test-password-for-local-only"
ORIGIN = "http://127.0.0.1:5173"


@pytest.fixture
def security():
    return SecuritySettings(password_hash=hash_password(PASSWORD), cluster="local-test", namespaces=("default",),
        origins=(ORIGIN,), secure_cookie=False, service_token="s" * 48, dagger_keys=(("key-1", "d" * 48),))


@pytest.fixture
async def secured(database, security):
    app = create_app(Settings(), security=security)
    app.state.settings = Settings()
    app.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:38889") as client:
        yield client, app


async def authenticate(client):
    response = await client.post("/api/v1/auth/login", headers={"Origin": ORIGIN},
        json={"username": "local-owner", "password": PASSWORD})
    assert response.status_code == 200, response.text
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]})
    return response


async def seed(factory, *, namespace="default", cluster="local-test", identifier=None):
    payload = event(identifier or str(uuid4()))
    payload["scope"] = {"cluster": cluster, "namespace": namespace}
    async with factory() as session:
        _, order, _ = await WorkOrderService(session).ingest_event(RootCauseEventCreate(**payload))
        return order.id


def signed(config, payload=None, *, nonce=None, timestamp=None, key_id=None, secret=None):
    body = json.dumps(payload or event(str(uuid4())), separators=(",", ":")).encode()
    timestamp, nonce = timestamp or str(int(time.time())), nonce or str(uuid4())
    key_id = key_id or config.dagger_keys[0][0]
    secret = secret or config.dagger_keys[0][1]
    return body, {"Content-Type": "application/json", "X-Dagger-Key-Id": key_id,
        "X-Dagger-Timestamp": timestamp, "X-Dagger-Request-Id": nonce,
        "X-Dagger-Signature": signature(secret, key_id, timestamp, nonce, body)}


async def test_login_cookie_rotation_restart_logout_and_actor(secured, database, security):
    client, _ = secured
    assert (await client.get("/api/v1/work-orders/search")).status_code == 401
    order_id = await seed(database[0])
    logged_in = await authenticate(client)
    cookie = logged_in.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie
    cookie_value = client.cookies.get("k8s_session")
    async with database[0]() as session:
        records = (await session.scalars(select(AuthSession))).all()
        assert records[0].token_hash != cookie_value
    # Restart uses the same stored session; no in-process token cache is required.
    restarted = create_app(Settings(), security=security)
    restarted.state.settings = Settings()
    restarted.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url=str(client.base_url),
            cookies=client.cookies, headers=client.headers) as second:
        assert (await second.get("/api/v1/auth/me")).status_code == 200
        changed = await second.post(f"/api/v1/work-orders/{order_id}/trigger", headers={"X-Actor-Id": "forged-admin"},
                                    json={"reason": "verified local action"})
        assert changed.status_code == 200, changed.text
        detail = (await second.get(f"/api/v1/work-orders/{order_id}")).json()
        audit = [a for a in detail["audit_events"] if a["event_type"] == "work_order.manual_triggered"][0]
        assert audit["actor_id"] == "local-owner"
        assert audit["details"]["request_id"] == changed.headers["x-request-id"]
        assert (await second.post("/api/v1/auth/logout")).status_code == 200
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_csrf_expiry_and_password_rotation(secured, database, security):
    client, _ = secured
    assert (await client.post("/api/v1/auth/login", json={"username": "local-owner", "password": PASSWORD})).status_code == 403
    await authenticate(client)
    order_id = await seed(database[0])
    for headers in ({"Origin": "http://evil.test"}, {"X-CSRF-Token": "forged"}):
        assert (await client.post(f"/api/v1/work-orders/{order_id}/trigger", headers=headers)).status_code == 403
    # Changing configured password invalidates a session even before its TTL.
    rotated = create_app(Settings(), security=replace(security, password_hash=hash_password("replacement-password")))
    rotated.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rotated), base_url=str(client.base_url), cookies=client.cookies) as other:
        assert (await other.get("/api/v1/auth/me")).status_code == 401
    async with database[0]() as session, session.begin():
        await session.execute(update(AuthSession).values(expires_at=datetime.now(UTC)-timedelta(seconds=1)))
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_global_login_throttle_persists_failures(secured, database):
    client, _ = secured
    for _ in range(5):
        response = await client.post("/api/v1/auth/login", headers={"Origin": ORIGIN},
            json={"username": "forged-user", "password": "incorrect"})
        assert response.status_code == 401
    assert (await client.post("/api/v1/auth/login", headers={"Origin": ORIGIN},
        json={"username": "local-owner", "password": PASSWORD})).status_code == 429
    async with database[0]() as session:
        assert (await session.get(LoginThrottle, "local")).blocked_until is not None
        assert len((await session.scalars(select(SecurityEvent).where(SecurityEvent.action=="login_failed"))).all()) == 5


async def test_scope_applied_before_paging_count_and_id_access(secured, database):
    client, _ = secured
    allowed = await seed(database[0])
    denied = await seed(database[0], namespace="private")
    other_cluster = await seed(database[0], cluster="other-cluster")
    await authenticate(client)
    page = (await client.get("/api/v1/work-orders/search?page_size=1")).json()
    assert page["total"] == 1 and page["items"][0]["id"] == str(allowed)
    assert (await client.get("/api/v1/work-orders/search?page=2")).json()["total"] == 1
    assert [o["id"] for o in (await client.get("/api/v1/work-orders")).json()] == [str(allowed)]
    assert (await client.get("/api/v1/work-order-sessions")).json()["total"] == 0
    for order_id in (denied, other_cluster, uuid4()):
        for suffix in ("", "/session"):
            assert (await client.get(f"/api/v1/work-orders/{order_id}{suffix}")).status_code == 404
        for suffix in ("control", "analyze", "session/messages", "refresh-context", "cancel", "retry", "reanalyze"):
            assert (await client.post(f"/api/v1/work-orders/{order_id}/{suffix}", json={})).status_code == 404


async def test_viewer_cannot_mutate_or_manage_workflow(database, security):
    config = replace(security, roles=("viewer",))
    app = create_app(Settings(), security=config)
    app.state.settings = Settings()
    app.state.session_factory = database[0]
    order_id = await seed(database[0])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:38889") as client:
        await authenticate(client)
        assert (await client.get(f"/api/v1/work-orders/{order_id}")).json()["allowed_actions"] == []
        assert (await client.post(f"/api/v1/work-orders/{order_id}/cancel")).status_code == 403
        assert (await client.get("/api/v1/workflow-policy")).status_code == 403
        assert (await client.post("/api/v1/workflow-policy", json={})).status_code == 403


async def test_ingress_signature_scope_replay_and_legal_retry(secured, security):
    client, _ = secured
    payload = event(str(uuid4()))
    body, headers = signed(security, payload)
    assert (await client.post("/api/v1/root-cause-events", content=body)).status_code == 401
    assert (await client.post("/api/v1/root-cause-events", content=body+b" ", headers=headers)).status_code == 401
    first = await client.post("/api/v1/root-cause-events", content=body, headers=headers)
    assert first.status_code == 201, first.text
    assert (await client.post("/api/v1/root-cause-events", content=body, headers=headers)).status_code == 409
    retry_body, retry_headers = signed(security, payload)
    retry = await client.post("/api/v1/root-cause-events", content=retry_body, headers=retry_headers)
    assert retry.status_code == 200 and retry.json()["deduplicated"]
    assert retry.json()["work_order_id"] == first.json()["work_order_id"]
    for changed, timestamp in (({**payload,"source":"other"},None), ({**payload,"scope":{"cluster":"local-test","namespace":"private"}},None), (payload,str(int(time.time())-1000))):
        body, headers = signed(security, changed, timestamp=timestamp)
        assert (await client.post("/api/v1/root-cause-events", content=body, headers=headers)).status_code in (401,403)


async def test_key_rotation(database, security):
    config = replace(security, dagger_keys=(("new", "n"*48), *security.dagger_keys))
    app = create_app(Settings(), security=config)
    app.state.settings = Settings()
    app.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        for key_id, secret in config.dagger_keys:
            body, headers = signed(config, key_id=key_id, secret=secret)
            assert (await client.post("/api/v1/root-cause-events", content=body, headers=headers)).status_code == 201
        body, headers = signed(config, key_id="retired", secret="r"*48)
        assert (await client.post("/api/v1/root-cause-events", content=body, headers=headers)).status_code == 401


async def test_internal_identity_scope_and_chat_ownership(secured, database, security):
    user_client, _ = secured
    await authenticate(user_client)
    app = agent_app(AgentServiceSettings(), security=security)
    app.state.agent_settings = AgentServiceSettings()
    app.state.session_factory = database[0]
    class Chat:
        async def respond(self, history, message): return f"history={len(history)}"
    app.state.chat_agent = Chat()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:38900") as client:
        payload = make_request(authorized_scope={"cluster":"local-test","namespace":"default"})
        path = "/internal/v1/analysis-runs"
        assert (await client.post(path, json=payload.model_dump(mode="json"))).status_code == 401
        headers = {"X-Internal-Service-Token": security.service_token}
        denied = make_request(authorized_scope={"cluster":"local-test","namespace":"private"})
        assert (await client.post(path, json=denied.model_dump(mode="json"),headers=headers)).status_code == 403
        accepted = await client.post(path, json=payload.model_dump(mode="json"),headers=headers)
        assert accepted.status_code == 202, accepted.text
        session_id = accepted.json()["session_id"]
        assert (await client.get(f"/internal/v1/sessions/{session_id}", headers=headers)).status_code == 200
        # Service token cannot substitute for a human login on Chat.
        assert (await client.post("/api/chat",headers=headers,json={"thread_id":"same","message":"x"})).status_code == 401
        client.cookies.update(user_client.cookies)
        client.headers.update(user_client.headers)
        first = await client.post("/api/chat",json={"thread_id":"same","message":"hello"})
        assert first.status_code == 200 and first.json()["reply"] == "history=0"
        async with database[0]() as session:
            owned = await session.scalar(select(AgentSession).where(AgentSession.external_thread_id=="same"))
            assert owned.owner_id == security.user_id
            personal_id = owned.id
        assert (await client.get(f"/internal/v1/sessions/{personal_id}",headers=headers)).status_code == 403
    # A different configured local owner with the same client thread cannot read the first owner's history.
    other_config = replace(security, user_id="another-owner")
    other_control = create_app(Settings(), security=other_config)
    other_control.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other_control), base_url="http://127.0.0.1") as login_client:
        result = await login_client.post("/api/v1/auth/login",headers={"Origin":ORIGIN},json={"username":"another-owner","password":PASSWORD})
        other_agent = agent_app(AgentServiceSettings(),security=other_config)
        other_agent.state.agent_settings = AgentServiceSettings()
        other_agent.state.session_factory = database[0]
        other_agent.state.chat_agent = Chat()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other_agent),base_url="http://127.0.0.1", cookies=login_client.cookies,
                headers={"Origin":ORIGIN,"X-CSRF-Token":result.json()["csrf_token"]}) as second:
            result = await second.post("/api/chat",json={"thread_id":"same","message":"hello"})
            assert result.status_code == 200 and result.json()["reply"] == "history=0"


async def test_size_limit_and_service_action_grant(database, security):
    config = replace(security,max_body_bytes=1024, service_actions=("read",))
    app = agent_app(AgentServiceSettings(),security=config)
    app.state.agent_settings = AgentServiceSettings()
    app.state.session_factory = database[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        assert (await client.post("/api/chat",content=b"x"*1025)).status_code == 413
        assert (await client.post("/internal/v1/work-order-sessions/ensure",headers={"X-Internal-Service-Token":config.service_token},json={})).status_code == 403


async def test_append_only_triggers_and_owner_runtime_rejection(database):
    await seed(database[0])
    for statement in ("UPDATE audit_events SET actor_id='tampered'", "DELETE FROM audit_events", "TRUNCATE audit_events"):
        with pytest.raises(DBAPIError):
            async with database[1].begin() as connection:
                await connection.execute(text(statement))
    with pytest.raises(ValueError,match="Unsafe runtime"):
        await validate_runtime_database(database[1])


async def test_real_runtime_role_cannot_mutate_audit_but_can_append(database):
    admin_engine, schema = database[1], database[2]
    role = "pr7_runtime_" + uuid4().hex
    password = uuid4().hex + uuid4().hex
    runtime_engine = None
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE ROLE "{role}" LOGIN PASSWORD \'{password}\' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'))
        await connection.execute(text(f'ALTER ROLE "{role}" SET search_path TO "{schema}"'))
    try:
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
            await connection.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"'))
            await connection.execute(text(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{role}"'))
            for table in ("audit_events","security_events","workflow_policies","command_plans","validation_reports","approval_requests","approval_events","execution_events"):
                await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".{table} FROM "{role}"'))
            await connection.execute(text(f'REVOKE DELETE, TRUNCATE, TRIGGER ON "{schema}".validation_requests FROM "{role}"'))
            await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".approval_states FROM "{role}"'))
            await connection.execute(text(f'GRANT UPDATE (state,last_sequence,closed_at) ON "{schema}".approval_states TO "{role}"'))
            await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".execution_runs FROM "{role}"'))
            await connection.execute(text(f'GRANT UPDATE (status,active,generation,sequence,lease_token,lease_expires_at,error_code) ON "{schema}".execution_runs TO "{role}"'))
            await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".verification_runs FROM "{role}"'))
            await connection.execute(text(f'GRANT UPDATE (status,next_sample_at,deadline,started_at,lease_token,lease_expires_at,generation,compensation_attempts,recovery,result) ON "{schema}".verification_runs TO "{role}"'))
            await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON "{schema}".rollouts, "{schema}".rollout_members FROM "{role}"'))
            await connection.execute(text(f'GRANT UPDATE (status,revision) ON "{schema}".rollouts TO "{role}"'))
            await connection.execute(text(f'GRANT UPDATE (execution_id) ON "{schema}".rollout_members TO "{role}"'))
        runtime_engine = create_async_engine(admin_engine.url.set(username=role,password=password), connect_args={"server_settings":{"search_path":schema}})
        await validate_runtime_database(runtime_engine)
        from app.agent_service.graph import postgres_checkpointer
        runtime_dsn = runtime_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        async with postgres_checkpointer(runtime_dsn, setup=False)():
            pass  # Checks identity without attempting schema DDL.
        admin_dsn = admin_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        with pytest.raises(ValueError,match="restricted runtime"):
            async with postgres_checkpointer(admin_dsn, setup=False)():
                pass
        async with runtime_engine.begin() as connection:
            await connection.execute(text("INSERT INTO security_events (id,action,actor_id,details) VALUES (:id,'runtime_append','local-owner','{}')"),{"id":uuid4()})
        for statement in ("UPDATE security_events SET actor_id='forged'", "DELETE FROM security_events", "TRUNCATE security_events"):
            with pytest.raises(DBAPIError):
                async with runtime_engine.begin() as connection:
                    await connection.execute(text(statement))
        # Membership in the table owner's role must also fail validation.
        async with admin_engine.begin() as connection:
            owner = await connection.scalar(text("SELECT current_user"))
            await connection.execute(text(f'GRANT "{owner}" TO "{role}"'))
        with pytest.raises(ValueError,match="Unsafe runtime"):
            await validate_runtime_database(runtime_engine)
    finally:
        if runtime_engine:
            await runtime_engine.dispose()
        async with admin_engine.begin() as connection:
            owner = await connection.scalar(text("SELECT current_user"))
            await connection.execute(text(f'REVOKE "{owner}" FROM "{role}"'))
            await connection.execute(text(f'DROP OWNED BY "{role}"'))
            await connection.execute(text(f'DROP ROLE "{role}"'))


async def test_legacy_chat_not_claimed_by_guessed_thread(secured, database, security):
    client, _ = secured
    await authenticate(client)
    async with database[0]() as session, session.begin():
        session.add(AgentSession(session_type="chat",external_thread_id="legacy",title="private",owner_id=None))
    app = agent_app(AgentServiceSettings(),security=security)
    app.state.session_factory=database[0]
    app.state.agent_settings=AgentServiceSettings()
    class Chat:
        async def respond(self,history,message): return str(len(history))
    app.state.chat_agent=Chat()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1",cookies=client.cookies,headers=client.headers) as agent:
        assert (await agent.post("/api/chat",json={"thread_id":"legacy","message":"x"})).status_code==200
    async with database[0]() as session:
        rows=(await session.scalars(select(AgentSession).where(AgentSession.external_thread_id=="legacy"))).all()
        assert len(rows)==2 and {r.owner_id for r in rows}=={None,"local-owner"}


@pytest.mark.parametrize("migration_database", ["20261024_0009"], indirect=True)
async def test_upgrade_from_pr6a_preserves_unowned_chat_and_messages(migration_database):
    from alembic import command
    sessions, engine, _, config = migration_database
    session_id, message_id = uuid4(), uuid4()
    async with engine.begin() as connection:
        await connection.execute(text("INSERT INTO agent_sessions (id,session_type,external_thread_id,title) VALUES (:id,'chat','legacy-thread','Original title')"),{"id":session_id})
        await connection.execute(text("INSERT INTO agent_messages (id,session_id,role,content,sequence) VALUES (:id,:sid,'user','Original private content',1)"),{"id":message_id,"sid":session_id})
    def migrate(connection):
        config.attributes["connection"]=connection
        command.upgrade(config,"head")
        command.check(config)
    async with engine.begin() as connection:
        await connection.run_sync(migrate)
    async with sessions() as session:
        row=await session.get(AgentSession,session_id)
        assert row.title=="Original title" and row.owner_id is None
        from app.db.models import AgentMessage
        assert (await session.get(AgentMessage,message_id)).content=="Original private content"
