"""Bounded chat tool loop with a scripted tool-calling model."""

import pytest

from app.agent_service.chat import ChatAgent, UnavailableChatAgent
from app.agent_service.errors import ChatUnavailable
from app.agent_service.tools import ToolCall


class ScriptedModel:
    name = "scripted"
    simulated = False

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[list[dict]] = []

    async def complete(self, messages, tools):
        self.calls.append([dict(item) for item in messages])
        return self.script.pop(0)


class FakeTools:
    def __init__(self):
        self.executed: list[tuple[str, dict]] = []

    @staticmethod
    def specs():
        return []

    async def execute(self, name, arguments):
        self.executed.append((name, arguments))
        return f"result for {name}"


async def test_tool_call_is_executed_and_answer_returned():
    model = ScriptedModel(
        [
            ("", [ToolCall("c1", "list_pods", {"namespace": "social-network"})]),
            ("social-network 下有 3 个 Pod。", []),
        ]
    )
    tools = FakeTools()
    agent = ChatAgent(model, tools)

    reply = await agent.respond([], "看看 social-network 的 Pod")
    assert reply == "social-network 下有 3 个 Pod。"
    assert tools.executed == [("list_pods", {"namespace": "social-network"})]
    # The second model call sees the tool result.
    tool_messages = [item for item in model.calls[1] if item.get("role") == "tool"]
    assert tool_messages[0]["content"] == "result for list_pods"
    assert tool_messages[0]["tool_call_id"] == "c1"


async def test_tool_call_budget_stops_the_loop():
    class EndlessModel:
        name = "endless"
        simulated = False

        async def complete(self, messages, tools):
            return "", [ToolCall("c", "list_pods", {"namespace": "social-network"})]

    tools = FakeTools()
    agent = ChatAgent(EndlessModel(), tools, max_steps=5, max_tool_calls=1)
    reply = await agent.respond([], "loop")
    assert "工具调用次数已达上限" in reply
    assert len(tools.executed) == 1


async def test_step_budget_stops_the_loop():
    class EndlessModel:
        name = "endless"
        simulated = False

        async def complete(self, messages, tools):
            return "", [ToolCall("c", "list_pods", {"namespace": "social-network"})]

    agent = ChatAgent(EndlessModel(), FakeTools(), max_steps=2, max_tool_calls=10)
    reply = await agent.respond([], "loop")
    assert "最大推理轮次" in reply


async def test_empty_content_without_tools_is_bounded():
    model = ScriptedModel([(None, [])])
    reply = await ChatAgent(model, FakeTools()).respond([], "hi")
    assert reply == "（模型未返回内容）"


async def test_unavailable_agent_raises():
    with pytest.raises(ChatUnavailable) as error:
        await UnavailableChatAgent().respond([], "hi")
    assert error.value.code == "model_not_configured"
