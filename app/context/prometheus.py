from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import httpx

from app.context.errors import AdapterRejected, AdapterUnavailable


class PrometheusClient:
    """Instant and range queries against one Prometheus HTTP API endpoint.

    Queries come from collector code, never from events or model output, so the
    surface stays limited to the metric families this project understands.
    """

    def __init__(
        self,
        url: str,
        *,
        timeout: float,
        client: httpx.AsyncClient | None = None,
        max_series: int = 500,
        max_points: int = 500,
        max_query_chars: int = 2000,
    ):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._client = client or httpx.AsyncClient(timeout=timeout, trust_env=False)
        self._owns_client = client is None
        self._max_series = max_series
        self._max_points = max_points
        self._max_query_chars = max_query_chars

    async def __aenter__(self) -> "PrometheusClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.get(f"{self.url}{path}", params=params, timeout=self.timeout)
        except httpx.TimeoutException as error:
            raise AdapterUnavailable("prometheus_timeout") from error
        except httpx.HTTPError as error:
            raise AdapterUnavailable("prometheus_transport_error") from error
        if response.status_code >= 400:
            raise AdapterRejected(f"prometheus_http_{response.status_code}")
        try:
            payload = response.json()
        except ValueError as error:
            raise AdapterRejected("prometheus_invalid_json") from error
        if payload.get("status") != "success":
            error_type = str(payload.get("errorType", "unknown"))[:64]
            raise AdapterRejected(f"prometheus_{error_type}")
        return payload

    async def server_time(self) -> datetime:
        payload = await self._get("/api/v1/query", {"query": "time()"})
        result = payload["data"]["result"]
        timestamp = result[0] if isinstance(result, list) else result
        return datetime.fromtimestamp(float(timestamp), tz=UTC)

    @staticmethod
    def _validate_query(query: str, max_chars: int) -> None:
        if not query or len(query) > max_chars or "\x00" in query:
            raise AdapterRejected("prometheus_query_rejected")

    def _trim_series(self, series: list[dict[str, Any]], *, points: bool) -> list[dict[str, Any]]:
        trimmed = []
        for item in series[: self._max_series]:
            metric = {str(key): str(value) for key, value in (item.get("metric") or {}).items()}
            if points:
                values = item.get("values") or []
                if len(values) > self._max_points:
                    values = values[-self._max_points:]
                trimmed.append({"metric": metric, "values": [[float(ts), value] for ts, value in values]})
            else:
                value = item.get("value") or [0, "NaN"]
                trimmed.append({"metric": metric, "value": [float(value[0]), value[1]]})
        return trimmed

    async def instant(self, query: str) -> list[dict[str, Any]]:
        self._validate_query(query, self._max_query_chars)
        payload = await self._get("/api/v1/query", {"query": query})
        result = payload["data"]["result"]
        if not isinstance(result, list):
            raise AdapterRejected("prometheus_unexpected_result")
        return self._trim_series(result, points=False)

    async def query_range(
        self, query: str, *, start: datetime, end: datetime, step_seconds: int
    ) -> list[dict[str, Any]]:
        self._validate_query(query, self._max_query_chars)
        if not math.isfinite(start.timestamp()) or not math.isfinite(end.timestamp()) or end <= start:
            raise AdapterRejected("prometheus_invalid_window")
        payload = await self._get(
            "/api/v1/query_range",
            {
                "query": query,
                "start": int(start.timestamp()),
                "end": int(end.timestamp()),
                "step": max(1, int(step_seconds)),
            },
        )
        result = payload["data"]["result"]
        if not isinstance(result, list):
            raise AdapterRejected("prometheus_unexpected_result")
        return self._trim_series(result, points=True)
