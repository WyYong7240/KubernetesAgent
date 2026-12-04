"""Proxy parsing and model client construction must survive malformed NO_PROXY."""

import httpx

from app.agent_service.chat import OpenAIToolCallingModel
from app.agent_service.config import AgentServiceSettings
from app.agent_service.llm_http import build_http_clients, proxy_for
from app.agent_service.model import OpenAIDiagnosisModel, build_model


def test_proxy_for_strips_bracketed_ipv6_entries(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1,[::1]")
    assert proxy_for("https://api.deepseek.com") == "http://127.0.0.1:10808"
    assert proxy_for("http://127.0.0.1:38900") is None

    monkeypatch.setenv("NO_PROXY", ".example.com,[::1]")
    assert proxy_for("https://api.example.com") is None
    assert proxy_for("https://api.deepseek.com") == "http://127.0.0.1:10808"


def test_build_http_clients_ignores_environment(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "[::1]")
    sync_client, async_client = build_http_clients("https://api.deepseek.com", 5)
    assert isinstance(sync_client, httpx.Client)
    assert isinstance(async_client, httpx.AsyncClient)


def test_model_construction_survives_bracketed_no_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1,[::1]")

    model = OpenAIDiagnosisModel(
        model_name="deepseek-chat",
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        timeout_seconds=5,
    )
    assert model.name == "openai:deepseek-chat"

    chat = OpenAIToolCallingModel(
        model_name="deepseek-chat",
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        timeout_seconds=5,
    )
    assert chat.name == "openai:deepseek-chat"


def test_openai_model_without_credentials_fails_closed():
    settings = AgentServiceSettings(model="openai", model_api_key=None, model_base_url=None)
    try:
        build_model(settings)
    except ValueError as error:
        assert "AGENT_MODEL_API_KEY" in str(error)
    else:  # pragma: no cover - the provider must not silently fall back
        raise AssertionError("build_model must reject openai without credentials")
