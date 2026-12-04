from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path

from dotenv import dotenv_values

from app.core.config import PROJECT_ROOT


def _namespaces(raw: str | None) -> tuple[str, ...]:
    values = tuple(item.strip() for item in (raw or "").split(",") if item.strip())
    for value in values:
        # Kubernetes namespace names are DNS-1123 labels; wildcards are never accepted.
        if not value or len(value) > 63 or value != value.lower():
            raise ValueError("CONTEXT_ALLOWED_NAMESPACES must contain lowercase DNS-1123 namespaces")
        if any(not (character.isalnum() or character == "-") for character in value) or value[0] == "-" or value[-1] == "-":
            raise ValueError("CONTEXT_ALLOWED_NAMESPACES must contain valid namespace names")
    if len(values) > 20:
        raise ValueError("CONTEXT_ALLOWED_NAMESPACES accepts at most 20 namespaces")
    if len(set(values)) != len(values):
        raise ValueError("CONTEXT_ALLOWED_NAMESPACES must not repeat a namespace")
    return values


def _url(raw: str | None, name: str, *, allow_http: bool) -> str | None:
    if not raw:
        return None
    value = raw.strip().rstrip("/")
    if not value.startswith(("http://", "https://")):
        raise ValueError(f"{name} must be an http(s) URL")
    if value.startswith("http://") and not allow_http:
        raise ValueError(f"{name} requires https outside development and test environments")
    return value


@dataclass(frozen=True, slots=True)
class ContextSettings:
    """Read-only collection configuration; every field is optional until PR4 is enabled."""

    mcp_url: str | None = None
    prometheus_url: str | None = None
    cluster_id: str | None = None
    allowed_namespaces: tuple[str, ...] = ()
    collector_version: str = "pr4-1"
    mcp_timeout_seconds: float = 10
    prometheus_timeout_seconds: float = 10
    collect_timeout_seconds: float = 25
    max_pods: int = 60
    max_workloads: int = 30
    max_events: int = 100
    max_log_lines: int = 200
    max_evidence_text: int = 8000
    metric_window_seconds: int = 3600
    metric_step_seconds: int = 30
    max_payload_bytes: int = 262_144

    def __post_init__(self) -> None:
        for name in (
            "mcp_timeout_seconds", "prometheus_timeout_seconds", "collect_timeout_seconds",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not 1 <= self.max_pods <= 500:
            raise ValueError("max_pods must be between 1 and 500")
        if not 1 <= self.max_workloads <= 500:
            raise ValueError("max_workloads must be between 1 and 500")
        if not 1 <= self.max_events <= 1000:
            raise ValueError("max_events must be between 1 and 1000")
        if not 1 <= self.max_log_lines <= 5000:
            raise ValueError("max_log_lines must be between 1 and 5000")
        if not 1024 <= self.max_payload_bytes <= 4 * 1024 * 1024:
            raise ValueError("max_payload_bytes must be between 1024 and 4 MiB")
        if not 60 <= self.metric_window_seconds <= 7 * 24 * 3600:
            raise ValueError("metric_window_seconds must be between 60 and 7 days")
        if not 5 <= self.metric_step_seconds <= 3600:
            raise ValueError("metric_step_seconds must be between 5 and 3600")
        if not 1 <= len(self.collector_version) <= 32:
            raise ValueError("collector_version must contain 1-32 characters")

    @property
    def enabled(self) -> bool:
        """Real collection requires an endpoint, a cluster identity and an allowlist."""
        return bool(self.mcp_url and self.cluster_id and self.allowed_namespaces)

    @property
    def has_prometheus(self) -> bool:
        return bool(self.prometheus_url)

    def namespace_allowed(self, namespace: str | None) -> bool:
        return namespace is not None and namespace in self.allowed_namespaces

    @classmethod
    def from_environment(cls, env_file: Path | None = None) -> "ContextSettings":
        values = {**dotenv_values(env_file or PROJECT_ROOT / ".env"), **os.environ}
        environment = (values.get("APP_ENV") or "development").lower()
        allow_http = environment in {"development", "dev", "test"}
        defaults = cls()

        def number(name: str, default: float, *, integer: bool = False) -> float | int:
            raw = values.get("CONTEXT_" + name.upper())
            if raw is None or raw.strip() == "":
                return default
            try:
                return int(raw) if integer else float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"Invalid CONTEXT_{name.upper()}") from None

        return cls(
            mcp_url=_url(values.get("CONTEXT_MCP_URL"), "CONTEXT_MCP_URL", allow_http=allow_http),
            prometheus_url=_url(
                values.get("CONTEXT_PROMETHEUS_URL"), "CONTEXT_PROMETHEUS_URL", allow_http=allow_http
            ),
            cluster_id=(values.get("CONTEXT_CLUSTER_ID") or "").strip() or None,
            allowed_namespaces=_namespaces(values.get("CONTEXT_ALLOWED_NAMESPACES")),
            mcp_timeout_seconds=number("mcp_timeout_seconds", defaults.mcp_timeout_seconds),
            prometheus_timeout_seconds=number(
                "prometheus_timeout_seconds", defaults.prometheus_timeout_seconds
            ),
            collect_timeout_seconds=number("collect_timeout_seconds", defaults.collect_timeout_seconds),
            max_pods=number("max_pods", defaults.max_pods, integer=True),
            max_workloads=number("max_workloads", defaults.max_workloads, integer=True),
            max_events=number("max_events", defaults.max_events, integer=True),
            max_log_lines=number("max_log_lines", defaults.max_log_lines, integer=True),
            max_evidence_text=number("max_evidence_text", defaults.max_evidence_text, integer=True),
            metric_window_seconds=number(
                "metric_window_seconds", defaults.metric_window_seconds, integer=True
            ),
            metric_step_seconds=number("metric_step_seconds", defaults.metric_step_seconds, integer=True),
            max_payload_bytes=number("max_payload_bytes", defaults.max_payload_bytes, integer=True),
        )
