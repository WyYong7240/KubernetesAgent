from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx

from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisReceipt,
    AnalysisRequest,
    AnalysisRunNotFoundError,
    AnalysisSnapshot,
)
from app.agent_gateway.contracts import CANCEL_PATH, RUN_PATH, SUBMIT_PATH, SESSION_PATH


class GatewayUnavailable(RuntimeError):
    """Transport error or 5xx: the control plane should retry with the same run_id."""


class GatewayRejected(RuntimeError):
    """The service refused the request; retrying the same input cannot succeed."""


class HttpAgentGateway:
    """HTTP implementation of the PR2 AgentGateway protocol.

    The service URL is transport configuration, never model output. Requests always
    carry the persisted run_id and canonical input so a retry is idempotent.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        timeout: float = 10,
        client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout, trust_env=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        if self.token is None:
            return {}
        return {"X-Internal-Service-Token": self.token}

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> httpx.Response:
        try:
            response = await self._client.request(
                method, f"{self.base_url}{path}", json=payload, headers=self._headers(), timeout=self.timeout
            )
        except httpx.TimeoutException as error:
            raise GatewayUnavailable("agent_timeout") from error
        except httpx.HTTPError as error:
            raise GatewayUnavailable("agent_transport_error") from error
        if response.status_code == 409:
            raise AnalysisConflictError("Agent service rejected a different input for the same run_id")
        if response.status_code == 404:
            raise AnalysisRunNotFoundError(path)
        if response.status_code >= 500:
            raise GatewayUnavailable(f"agent_http_{response.status_code}")
        if response.status_code >= 400:
            raise GatewayRejected(f"agent_http_{response.status_code}")
        return response

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as error:
            raise GatewayUnavailable("agent_invalid_json") from error
        if not isinstance(payload, dict):
            raise GatewayUnavailable("agent_invalid_json")
        return payload

    async def submit(self, request: AnalysisRequest) -> AnalysisReceipt:
        response = await self._request("POST", SUBMIT_PATH, request.model_dump(mode="json"))
        if response.status_code != 202:
            raise GatewayRejected(f"agent_unexpected_status_{response.status_code}")
        return AnalysisReceipt.model_validate(self._json(response))

    async def get(self, run_id: UUID) -> AnalysisSnapshot:
        response = await self._request("GET", RUN_PATH.format(run_id=run_id))
        return AnalysisSnapshot.model_validate(self._json(response))

    async def cancel(self, run_id: UUID) -> AnalysisSnapshot:
        response = await self._request("POST", CANCEL_PATH.format(run_id=run_id))
        return AnalysisSnapshot.model_validate(self._json(response))

    async def session_view(self, session_id: UUID, *, before_sequence: int | None = None) -> dict[str, Any]:
        path = SESSION_PATH.format(session_id=session_id)
        if before_sequence is not None:
            path += f"?before_sequence={before_sequence}"
        response = await self._request("GET", path)
        return self._json(response)

    async def ensure_session(self, work_order_id: UUID, *, authorized_scope: dict | None = None) -> dict[str, Any]:
        payload = {"work_order_id": str(work_order_id)}
        if authorized_scope is not None:
            payload["authorized_scope"] = authorized_scope
        response = await self._request("POST", "/internal/v1/work-order-sessions/ensure", payload)
        return self._json(response)
