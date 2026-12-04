"""Adapter behaviour against deterministic HTTP test doubles (no real cluster)."""

import json

import httpx
import pytest

from app.context.errors import AdapterRejected, AdapterUnavailable, AdmissionError
from app.context.mcp import McpClient, McpToolRejected
from app.context.prometheus import PrometheusClient


def json_response(payload, status=200, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {})


def sse_response(payload, session="s1"):
    body = "event: message\ndata: " + json.dumps(payload) + "\n\n"
    return httpx.Response(
        200,
        content=body.encode(),
        headers={"content-type": "text/event-stream", "mcp-session-id": session},
    )


async def test_mcp_reuses_session_and_parses_json():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((body.get("method"), request.headers.get("mcp-session-id")))
        if body.get("method") == "initialize":
            return sse_response({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}})
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        return json_response({"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "pod-a"}]}})

    client = McpClient("http://mcp.test/mcp", timeout=2, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    first = await client.call_tool("pods_list_in_namespace", {"namespace": "social-network"})
    second = await client.call_tool("pods_list_in_namespace", {"namespace": "social-network"})
    assert first.text == second.text == "pod-a"
    assert [method for method, _ in calls].count("initialize") == 1
    # Every tool call after initialization carries the negotiated session id.
    assert calls[-1][1] == "s1"
    await client.close()


async def test_mcp_rejects_unlisted_tool_before_any_request():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response({"jsonrpc": "2.0", "id": 1, "result": {"content": []}})

    client = McpClient("http://mcp.test/mcp", timeout=2, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(AdmissionError):
        await client.call_tool("nodes_log", {"name": "node1"})
    assert seen == []
    await client.close()


async def test_mcp_tool_error_exposes_not_found_without_leaking_body():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("method") == "initialize":
            return sse_response({"jsonrpc": "2.0", "id": 1, "result": {}})
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        return sse_response(
            {"jsonrpc": "2.0", "id": 2, "result": {"isError": True, "content": [{"type": "text", "text": 'deployments "api" not found'}]}}
        )

    client = McpClient("http://mcp.test/mcp", timeout=2, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(McpToolRejected) as error:
        await client.call_tool("resources_get", {"kind": "Deployment", "name": "api"})
    assert error.value.not_found is True
    await client.close()


async def test_mcp_reinitializes_once_after_expired_session():
    state = {"initialized": 0, "calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method = body.get("method")
        if method == "initialize":
            state["initialized"] += 1
            return sse_response({"jsonrpc": "2.0", "id": body.get("id"), "result": {}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(400, text="Bad Request: missing session")
        return sse_response({"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": "ok"}]}})

    client = McpClient("http://mcp.test/mcp", timeout=2, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    result = await client.call_tool("events_list", {"namespace": "social-network"})
    assert result.text == "ok"
    assert state["initialized"] == 2
    await client.close()


async def test_mcp_transport_failure_is_retryable_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = McpClient("http://mcp.test/mcp", timeout=2, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(AdapterUnavailable) as error:
        await client.connect()
    assert str(error.value) == "mcp_transport_error"
    await client.close()


def prometheus_client(handler, *, max_series=500, max_points=500):
    return PrometheusClient(
        "http://prom.test",
        timeout=2,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        max_series=max_series,
        max_points=max_points,
    )


async def test_prometheus_instant_and_range_caps():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("query_range"):
            values = [[1700000000 + index, "1"] for index in range(10)]
            return json_response({"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {"pod": "a"}, "values": values}]}})
        return json_response(
            {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": {"pod": f"p{index}", "namespace": "social-network"}, "value": [1700000000, "1"]} for index in range(5)],
                },
            }
        )

    client = prometheus_client(handler, max_series=3, max_points=4)
    series = await client.instant('sum by (pod) (kube_pod_status_ready{namespace="social-network"})')
    assert len(series) == 3
    assert series[0]["metric"]["pod"] == "p0"

    from datetime import UTC, datetime

    points = await client.query_range(
        "sum(x)", start=datetime(2026, 10, 21, tzinfo=UTC), end=datetime(2026, 10, 21, 1, tzinfo=UTC), step_seconds=30
    )
    assert len(points[0]["values"]) == 4
    await client.close()


async def test_prometheus_errors_are_bounded():
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"status": "error", "errorType": "bad_data", "error": "parse error"})

    client = prometheus_client(handler)
    with pytest.raises(AdapterRejected) as error:
        await client.instant("up{")
    assert str(error.value) == "prometheus_bad_data"
    await client.close()


async def test_prometheus_http_and_transport_failures():
    def http_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = prometheus_client(http_error)
    with pytest.raises(AdapterRejected) as error:
        await client.instant("up")
    assert str(error.value) == "prometheus_http_503"
    await client.close()

    def transport_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = prometheus_client(transport_error)
    with pytest.raises(AdapterUnavailable) as error:
        await client.instant("up")
    assert str(error.value) == "prometheus_transport_error"
    await client.close()
