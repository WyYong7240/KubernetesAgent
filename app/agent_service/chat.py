from __future__ import annotations

import json
from typing import Any, Protocol

from app.agent_service.config import AgentServiceSettings
from app.agent_service.errors import ChatUnavailable
from app.agent_service.llm_http import build_http_clients
from app.agent_service.tools import ReadOnlyTools, ToolCall


SYSTEM_PROMPT = (
    "你是 Kubernetes 运维助手。只能使用提供的只读工具获取集群证据；不要声称执行了写操作。"
    "证据不足时明确说明缺少什么，不编造资源状态。回答使用简洁中文，必要时给出表格。"
)


class ToolCallingModel(Protocol):
    name: str
    simulated: bool

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> tuple[str | None, list[ToolCall]]: ...


class UnavailableToolCallingModel:
    name = "unavailable"
    simulated = False

    async def complete(self, messages, tools):
        raise ChatUnavailable("model_not_configured")


class OpenAIToolCallingModel:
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

    async def complete(self, messages, tools):
        bound = self._chat.bind_tools(tools) if tools else self._chat
        try:
            result = await bound.ainvoke(messages)
        except Exception as error:  # noqa: BLE001 - bounded codes only
            if "timeout" in type(error).__name__.lower() or isinstance(error, TimeoutError):
                raise ChatUnavailable("model_timeout") from error
            raise ChatUnavailable("model_unavailable") from error
        content = result.content if isinstance(result.content, str) else str(result.content or "")
        calls = []
        for index, call in enumerate(getattr(result, "tool_calls", []) or []):
            calls.append(
                ToolCall(
                    id=str(call.get("id") or f"call-{index}"),
                    name=str(call.get("name") or ""),
                    arguments=dict(call.get("args") or {}),
                )
            )
        return (content or None), calls


class ChatAgent:
    """Bounded tool loop over admitted read-only tools; writes are impossible here."""

    def __init__(
        self,
        model: ToolCallingModel,
        tools: ReadOnlyTools,
        *,
        max_steps: int = 4,
        max_tool_calls: int = 6,
    ):
        self.model = model
        self.tools = tools
        self.max_steps = max_steps
        self.max_tool_calls = max_tool_calls

    async def respond(self, history: list[dict[str, Any]], message: str) -> str:
        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(history)
        messages.append({"role": "user", "content": message})
        used_calls = 0
        for _ in range(self.max_steps):
            content, calls = await self.model.complete(messages, self.tools.specs())
            if not calls:
                return content or "（模型未返回内容）"
            messages.append(
                {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments, ensure_ascii=False),
                            },
                        }
                        for call in calls
                    ],
                }
            )
            for call in calls:
                if used_calls >= self.max_tool_calls:
                    return "工具调用次数已达上限，请缩小问题范围后重试。"
                used_calls += 1
                result = await self.tools.execute(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        return "已达到最大推理轮次，请缩小问题范围后重试。"


class UnavailableChatAgent:
    name = "unavailable"
    simulated = False

    async def respond(self, history, message):
        raise ChatUnavailable("model_not_configured")


def build_chat_agent(settings: AgentServiceSettings) -> ChatAgent | UnavailableChatAgent:
    if not settings.model_api_key or not settings.model_base_url:
        return UnavailableChatAgent()
    model = OpenAIToolCallingModel(
        model_name=settings.model_name or "deepseek-chat",
        base_url=settings.model_base_url,
        api_key=settings.model_api_key,
        timeout_seconds=settings.model_timeout_seconds,
    )
    return ChatAgent(
        model,
        ReadOnlyTools(settings),
        max_steps=settings.max_chat_steps,
        max_tool_calls=settings.max_chat_tool_calls,
    )
