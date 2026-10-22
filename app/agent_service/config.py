from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path

from dotenv import dotenv_values

from app.core.config import PROJECT_ROOT


@dataclass(frozen=True, slots=True)
class AgentServiceSettings:
    """Standalone KubernetesAgent service settings.

    The service owns Sessions, Messages, AnalysisRuns and (later) Checkpoints; the
    control plane owns work orders, contexts and the Outbox. Both may point at the
    same PostgreSQL instance without sharing transactions.
    """

    database_url: str | None = None
    host: str = "127.0.0.1"
    port: int = 38900
    internal_token: str | None = None
    lease_seconds: float = 30
    max_run_seconds: float = 120
    poll_seconds: float = 1
    max_attempts: int = 3
    max_input_bytes: int = 262_144
    max_concurrent_runs: int = 4
    max_queued_runs: int = 100
    engine: str = "mock"

    def __post_init__(self) -> None:
        for name in ("lease_seconds", "max_run_seconds", "poll_seconds"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.lease_seconds >= self.max_run_seconds:
            raise ValueError("lease_seconds must be shorter than max_run_seconds")
        if not 0 <= self.max_attempts <= 10:
            raise ValueError("max_attempts must be between 0 and 10")
        if not 4096 <= self.max_input_bytes <= 4 * 1024 * 1024:
            raise ValueError("max_input_bytes must be between 4096 and 4 MiB")
        if not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if not 1 <= self.max_concurrent_runs <= 64:
            raise ValueError("max_concurrent_runs must be between 1 and 64")
        if not 1 <= self.max_queued_runs <= 10_000:
            raise ValueError("max_queued_runs must be between 1 and 10000")
        if self.engine not in {"mock"}:
            raise ValueError("Only the mock engine is available until PR5 wires the model provider")

    @classmethod
    def from_environment(cls, env_file: Path | None = None) -> "AgentServiceSettings":
        values = {**dotenv_values(env_file or PROJECT_ROOT / ".env"), **os.environ}
        defaults = cls()

        def number(name: str, default: float, *, integer: bool = False) -> float | int:
            raw = values.get("AGENT_SERVICE_" + name.upper())
            if raw is None or raw.strip() == "":
                return default
            try:
                return int(raw) if integer else float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"Invalid AGENT_SERVICE_{name.upper()}") from None

        return cls(
            database_url=(values.get("AGENT_DATABASE_URL") or values.get("DATABASE_URL") or None),
            host=(values.get("AGENT_SERVICE_HOST") or defaults.host).strip(),
            port=number("port", defaults.port, integer=True),
            internal_token=(values.get("AGENT_SERVICE_INTERNAL_TOKEN") or "").strip() or None,
            lease_seconds=number("lease_seconds", defaults.lease_seconds),
            max_run_seconds=number("max_run_seconds", defaults.max_run_seconds),
            poll_seconds=number("poll_seconds", defaults.poll_seconds),
            max_attempts=number("max_attempts", defaults.max_attempts, integer=True),
            max_input_bytes=number("max_input_bytes", defaults.max_input_bytes, integer=True),
            max_concurrent_runs=number(
                "max_concurrent_runs", defaults.max_concurrent_runs, integer=True
            ),
            max_queued_runs=number("max_queued_runs", defaults.max_queued_runs, integer=True),
            engine=(values.get("AGENT_SERVICE_ENGINE") or defaults.engine).strip(),
        )
