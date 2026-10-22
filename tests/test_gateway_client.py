"""HTTP agent gateway client against deterministic transport doubles."""

import json
from uuid import uuid4

import httpx
import pytest

from app.agent_gateway.client import GatewayRejected, GatewayUnavailable, HttpAgentGateway
from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisRequest,
    AnalysisRunNotFoundError,
    AnalysisState,
    RunBinding,
)


def make_request() -> AnalysisRequest:
    return AnalysisRequest(
        work_order_id=uuid4(),
        run_id=uuid4(),
        attempt_count=0,
        analysis_generation=1,
        context_version=1,
        authorized_scope={"cluster": "cluster-test", "namespace": "social-network"},
        context_snapshot={"schema_version": "fault-context/1", "evidence": []},
    )


def receipt_payload(request: AnalysisRequest) -> dict:
    binding = RunBinding.from_request(request)
    return {
        "session_id": str(uuid4()),
        "binding": binding.model_dump(mode="json"),
        "state": "QUEUED",
    }


def gateway(handler, *, token=None) -> HttpAgentGateway:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://agent.test")
    return HttpAgentGateway("http://agent.test", token=token, timeout=2, client=client)


async def test_submit_parses_202_receipt_and_sends_token():
    request = make_request()
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"] = req.url.path
        seen["token"] = req.headers.get("x-internal-service-token")
        body = json.loads(req.content)
        seen["run_id"] = body["run_id"]
        return httpx.Response(202, json=receipt_payload(request))

    client = gateway(handler, token="secret")
    receipt = await client.submit(request)
    assert receipt.state is AnalysisState.QUEUED
    assert receipt.binding.run_id == request.run_id
    assert seen["path"] == "/internal/v1/analysis-runs"
    assert seen["token"] == "secret"
    assert seen["run_id"] == str(request.run_id)
    await client.close()


async def test_conflict_404_and_5xx_are_mapped():
    request = make_request()

    def conflict(req: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "different input"})

    client = gateway(conflict)
    with pytest.raises(AnalysisConflictError):
        await client.submit(request)
    await client.close()

    def missing(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "not found"})

    client = gateway(missing)
    with pytest.raises(AnalysisRunNotFoundError):
        await client.get(uuid4())
    await client.close()

    def bad_gateway(req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="upstream error")

    client = gateway(bad_gateway)
    with pytest.raises(GatewayUnavailable):
        await client.get(uuid4())
    await client.close()


async def test_transport_failure_and_rejection():
    def transport_error(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    client = gateway(transport_error)
    with pytest.raises(GatewayUnavailable) as error:
        await client.submit(make_request())
    assert str(error.value) == "agent_transport_error"
    await client.close()

    def rejected(req: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "invalid"})

    client = gateway(rejected)
    with pytest.raises(GatewayRejected):
        await client.submit(make_request())
    await client.close()


async def test_get_and_cancel_parse_snapshots():
    request = make_request()
    binding = RunBinding.from_request(request)
    snapshot = {
        "session_id": str(uuid4()),
        "binding": binding.model_dump(mode="json"),
        "state": "CANCELED",
        "result": None,
        "error_code": "canceled_before_start",
    }

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=snapshot)

    client = gateway(handler)
    fetched = await client.get(request.run_id)
    canceled = await client.cancel(request.run_id)
    assert fetched.state is AnalysisState.CANCELED
    assert canceled.error_code == "canceled_before_start"
    await client.close()

async def test_session_view_parses_history_and_maps_404():
    session_id = uuid4()
    payload = {
        "session_id": str(session_id),
        "session_type": "work_order",
        "work_order_id": str(uuid4()),
        "created_at": "2026-10-21T12:00:00Z",
        "messages": [
            {"role": "assistant", "content": "simulated summary", "run_id": None, "sequence": 1, "created_at": "2026-10-21T12:00:00Z"}
        ],
        "runs": [
            {"run_id": str(uuid4()), "status": "SUCCEEDED", "attempts": 1, "context_version": 1, "created_at": "2026-10-21T12:00:00Z", "finished_at": "2026-10-21T12:00:01Z", "result_version": 1, "error_code": None}
        ],
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == f"/internal/v1/sessions/{session_id}"
        return httpx.Response(200, json=payload)

    client = gateway(handler)
    view = await client.session_view(session_id)
    assert view["messages"][0]["content"] == "simulated summary"
    assert view["runs"][0]["status"] == "SUCCEEDED"
    await client.close()

    def missing(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "not found"})

    client = gateway(missing)
    with pytest.raises(AnalysisRunNotFoundError):
        await client.session_view(uuid4())
    await client.close()
