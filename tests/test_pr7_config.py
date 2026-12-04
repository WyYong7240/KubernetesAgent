from dataclasses import replace
import logging

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from app.security.config import SecuritySettings
from app.security.identity import Principal, current_principal
from app.security.passwords import hash_password, verify_password
from app.agent_service.tools import ReadOnlyTools
from app.agent_service.config import AgentServiceSettings


def test_password_hash_validation_and_wrong_password():
    value = hash_password("test-password-long-enough")
    assert verify_password("test-password-long-enough", value)
    assert not verify_password("different", value)
    assert not verify_password("x", "scrypt$999999999999$8$1$bad$bad")
    with pytest.raises(ValueError): hash_password("short")


@pytest.mark.parametrize("change", [
    {"roles":("superuser",)}, {"service_actions":("execute",)},
    {"max_body_bytes":1}, {"session_seconds":999999},
    {"origins":("*",)}, {"origins":("http://192.168.0.3:5173",),"secure_cookie":False},
    {"dagger_keys":(("same","a"*40),("same","b"*40))},
])
def test_invalid_configuration_fails_closed(change):
    with pytest.raises(ValueError): replace(SecuritySettings(mode="development"),**change).validate()


async def test_default_requires_account_and_explicit_dev_is_loopback_only():
    app=create_app(Settings(),security=SecuritySettings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        assert (await client.get("/api/v1/auth/me")).status_code==503
    app=create_app(Settings(),security=SecuritySettings(mode="development"))
    for address, url in (("192.168.1.9","http://127.0.0.1"),("127.0.0.1","http://evil.test")):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=(address,1234)),base_url=url) as client:
            assert (await client.get("/api/v1/auth/me")).status_code==403
            assert (await client.post("/api/v1/root-cause-events",json={})).status_code==403


async def test_tools_enforce_user_namespace_before_remote_call():
    tools=ReadOnlyTools(AgentServiceSettings(allowed_namespaces=("default","private")))
    token=current_principal.set(Principal("viewer","human",("viewer",),"local-test",("default",)))
    try:
        assert await tools.execute("list_pods",{"namespace":"private"}) == "error: namespace_not_authorized"
    finally:
        current_principal.reset(token)


async def test_request_logs_do_not_include_credentials_or_message(caplog):
    caplog.set_level(logging.INFO,logger="app.requests")
    app=create_app(Settings(),security=SecuritySettings(mode="development"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        await client.post("/api/v1/unknown?secret=query-secret",headers={"Authorization":"Bearer private-token"},
                          json={"message":"private-message","password":"private-password"})
    assert '"request_id"' in caplog.text
    for secret in ("query-secret","private-token","private-message","private-password"):
        assert secret not in caplog.text
