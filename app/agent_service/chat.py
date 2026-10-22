from __future__ import annotations

from typing import Any, Protocol

from app.agent_service.config import AgentServiceSettings
from app.agent_service.errors import ChatUnavailable
from app.agent_service.llm_http import build_http_clients


class ChatModel(Protocol):
    """Conversational model boundary; returns plain text, never tool calls."""

    name: str
    simulated: bool

    async def reply(self, messages: list[dict[str, str]]) -> str: ...


class UnavailableChatModel:
    """Used when no real model credentials are configured.

    Returning a canned answer here would fake a capability, so chat fails closed
    with ``model_not_configured`` until a provider is configured.
    """

    name = "unavailable"
    simulated = False

    async def reply(self, messages: list[dict[str, str]]) -> str:
        raise ChatUnavailable("model_not_configured")


class OpenAIChatModel:
    simulated = False

    def __init__(self, *, model_name: str, base_url: str, api_key: str, timeout_seconds: float = 60):
        from langchain_openai import ChatOpenAI

        self.name = f"openai:{model_name}"
        http_client, http_async_client = build_http_clients(base_url, timeout_seconds)
        self._chat = ChatOpenAI(
            model=model_name,
            base_url=base_url,
            api_key=api_key,
            temperature=0.2,
            timeout=timeout_seconds,
            max_retries=1,
            http_client=http_client,
            http_async_client=http_async_client,
        )

    async def reply(self, messages: list[dict[str, str]]) -> str:
        try:
            result = await self._chat.ainvoke(messages)
        except Exception as error:  # noqa: BLE001 - classified into a bounded code
            if "timeout" in type(error).__name__.lower() or isinstance(error, TimeoutError):
                raise ChatUnavailable("model_timeout") from error
            raise ChatUnavailable("model_unavailable") from error
        content = result.content if isinstance(result.content, str) else str(result.content)
        return content[:8000]


SYSTEM_PROMPT = (
    "你是 Kubernetes 运维助手。只依据用户提供的信息和工具证据回答；"
    "不确定时明确说明缺少什么证据，不编造资源状态，也不执行写操作。"
)


def build_chat_model(settings: AgentServiceSettings) -> ChatModel:
    if settings.model == "openai" and settings.model_api_key and settings.model_base_url:
        return OpenAIChatModel(
            model_name=settings.model_name or "deepseek-chat",
            base_url=settings.model_base_url,
            api_key=settings.model_api_key,
            timeout_seconds=settings.model_timeout_seconds,
        )
    return UnavailableChatModel()


def chat_messages(history: list[dict[str, Any]], message: str) -> list[dict[str, str]]:
    """System prompt + bounded stored history + the new user message."""
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for item in history:
        role = item.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = str(item.get("content") or "").strip()
        if content:
            messages.append({"role": role, "content": content[:8000]})
    messages.append({"role": "user", "content": message})
    return messages
