"""Read-only tool registry: namespace admission, MCP/Prometheus wiring, bounded output."""

import json

import pytest

from app.agent_service.config import AgentServiceSettings
from app.agent_service.tools import ReadOnlyTools
from app.context.mcp import McpResult


class FakeMcp:
    calls: list[tuple[str, dict]] = []

    def __init__(self, url, timeout=10):
        self.url = url

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def call_tool(self, name, arguments=None):
        type(self).calls.append((name, dict(arguments or {})))
        return McpResult(text=f"tool={name} ns={arguments.get('namespace')} kind={arguments.get('kind')}", is_error=False)


class FakePrometheus:
    def __init__(self, url, timeout=10):
        self.url = url

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def instant(self, query):
        return [{"metric": {"pod": "p1", "namespace": "social-network"}, "value": [1, "1"]}]


@pytest.fixture
def tools(monkeypatch):
    FakeMcp.calls = []
    monkeypatch.setattr("app.agent_service.tools.McpClient", FakeMcp)
    monkeypatch.setattr("app.agent_service.tools.PrometheusClient", FakePrometheus)
    settings = AgentServiceSettings(
        model="recorded",
        mcp_url="http://mcp.test/mcp",
        prometheus_url="http://prom.test",
        allowed_namespaces=("social-network",),
    )
    return ReadOnlyTools(settings)


async def test_list_pods_uses_namespace_scoped_tool(tools):
    output = await tools.execute("list_pods", {"namespace": "social-network"})
    assert "tool=pods_list_in_namespace" in output
    assert FakeMcp.calls == [("pods_list_in_namespace", {"namespace": "social-network"})]


async def test_namespace_outside_allowlist_is_denied(tools):
    assert (await tools.execute("list_pods", {"namespace": "kube-system"})) == "error: namespace_not_allowed"
    assert FakeMcp.calls == []


async def test_kind_outside_allowlist_is_denied(tools):
    assert (
        await tools.execute("get_resource", {"namespace": "social-network", "kind": "Secret", "name": "db"})
    ) == "error: resource_kind_not_allowed"
    assert FakeMcp.calls == []


async def test_resource_get_maps_kind_to_api_version(tools):
    await tools.execute(
        "get_resource", {"namespace": "social-network", "kind": "Deployment", "name": "compose-post-service"}
    )
    tool, arguments = FakeMcp.calls[0]
    assert tool == "resources_get"
    assert arguments["apiVersion"] == "apps/v1"
    assert arguments["kind"] == "Deployment"


async def test_pod_logs_clamps_tail(tools):
    await tools.execute("pod_logs", {"namespace": "social-network", "pod": "web-0", "tail": 9999})
    tool, arguments = FakeMcp.calls[0]
    assert tool == "pods_log" and arguments["tail"] == 500


async def test_metrics_return_compact_json(tools):
    payload = json.loads(await tools.execute("namespace_metrics", {"namespace": "social-network"}))
    assert set(payload) == {
        "pod_ready",
        "pod_restarts",
        "pod_memory",
        "pod_cpu",
        "deployment_replicas",
        "deployment_available",
    }
    assert payload["pod_ready"][0]["labels"]["pod"] == "p1"


async def test_unknown_tool_is_bounded(tools):
    assert (await tools.execute("delete_pod", {"namespace": "social-network"})) == "error: unknown_tool"


def test_tool_specs_only_expose_read_only_capabilities(tools):
    names = {spec["function"]["name"] for spec in tools.specs()}
    assert names == {
        "list_pods",
        "list_resources",
        "get_resource",
        "pod_logs",
        "list_events",
        "top_pods",
        "namespace_metrics",
    }
    for spec in tools.specs():
        assert spec["function"]["parameters"]["properties"]["namespace"]["type"] == "string"
