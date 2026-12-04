from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx

from app.context.admission import require_tool
from app.context.errors import AdapterRejected, AdapterUnavailable
from app.context.redaction import redact_text


PROTOCOL_VERSION = "2025-06-18"


@dataclass(frozen=True, slots=True)
class McpResult:
    text: str
    is_error: bool
    truncated: bool = False


class McpToolRejected(AdapterRejected):
    """A tool call reached the server but returned an error result."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    @property
    def not_found(self) -> bool:
        lowered = self.message.lower()
        return "not found" in lowered or "notfound" in lowered


class McpClient:
    """Minimal Streamable-HTTP MCP client for one pre-configured read-only server.

    The tool whitelist lives in :mod:`app.context.admission`; this class refuses to
    build a request for any other tool so model output or event text can never widen
    the tool surface.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout: float,
        client: httpx.AsyncClient | None = None,
        max_response_chars: int = 200_000,
    ):
        self.url = url
        self.timeout = timeout
        # In-cluster endpoints must not be routed through an operator workstation proxy,
        # and malformed NO_PROXY entries must not break collection.
        self._client = client or httpx.AsyncClient(timeout=timeout, trust_env=False)
        self._owns_client = client is None
        self._session_id: str | None = None
        self._initialized = False
        self._request_id = 0
        self._lock = asyncio.Lock()
        self._max_response_chars = max_response_chars

    async def __aenter__(self) -> "McpClient":
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _post(self, payload: dict[str, Any], timeout: float | None = None) -> httpx.Response:
        try:
            response = await self._client.post(
                self.url, json=payload, headers=self._headers(), timeout=timeout or self.timeout
            )
        except httpx.TimeoutException as error:
            raise AdapterUnavailable("mcp_timeout") from error
        except httpx.HTTPError as error:
            raise AdapterUnavailable("mcp_transport_error") from error
        if response.status_code >= 400:
            raise AdapterRejected(f"mcp_http_{response.status_code}")
        session = response.headers.get("mcp-session-id")
        if session:
            self._session_id = session
        return response

    @staticmethod
    def _decode(response: httpx.Response) -> dict[str, Any]:
        body = response.text
        if not body.strip():
            return {}
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages: list[dict[str, Any]] = []
            for line in body.splitlines():
                if line.startswith("data: "):
                    raw = line[len("data: "):].strip()
                    if raw.startswith("{"):
                        try:
                            messages.append(json.loads(raw))
                        except json.JSONDecodeError:
                            continue
            if not messages:
                raise AdapterRejected("mcp_invalid_event_stream")
            return messages[-1]
        try:
            decoded = json.loads(body)
        except json.JSONDecodeError as error:
            raise AdapterRejected("mcp_invalid_json") from error
        if not isinstance(decoded, dict):
            raise AdapterRejected("mcp_invalid_json")
        return decoded

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    async def connect(self) -> None:
        async with self._lock:
            if self._initialized:
                return
            response = await self._post(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "kubernetes-agent-control-plane", "version": "pr4"},
                    },
                }
            )
            message = self._decode(response)
            if "error" in message or "result" not in message:
                raise AdapterRejected("mcp_initialize_failed")
            await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = True

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> McpResult:
        require_tool(name)
        await self.connect()
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        try:
            response = await self._post(payload)
        except AdapterRejected as error:
            # An expired session answers 400; re-initialize once and retry the same call.
            if "mcp_http_400" not in str(error):
                raise
            async with self._lock:
                self._initialized = False
                self._session_id = None
            await self.connect()
            response = await self._post(payload)
        message = self._decode(response)
        if "error" in message:
            raise McpToolRejected(redact_text(str(message["error"].get("message", "mcp_error")), max_chars=500))
        result = message.get("result") or {}
        content = result.get("content") or []
        text = "".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
        truncated = len(text) > self._max_response_chars
        if truncated:
            text = text[: self._max_response_chars]
        if result.get("isError"):
            raise McpToolRejected(redact_text(text, max_chars=500))
        return McpResult(text=text, is_error=False, truncated=truncated)
