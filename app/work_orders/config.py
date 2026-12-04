from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path

from dotenv import dotenv_values

from app.core.config import PROJECT_ROOT


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    lease_seconds: float = 30
    heartbeat_seconds: float = 5
    max_processing_seconds: float = 300
    poll_seconds: float = 1
    shutdown_seconds: float = 10
    max_auto_retries: int = 3
    retry_base_seconds: float = 1
    retry_max_seconds: float = 60

    def __post_init__(self) -> None:
        for name in (
            "lease_seconds", "heartbeat_seconds", "max_processing_seconds", "poll_seconds",
            "shutdown_seconds", "retry_base_seconds", "retry_max_seconds",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError("heartbeat_seconds must be shorter than lease_seconds")
        if not 0 <= self.max_auto_retries <= 100:
            raise ValueError("max_auto_retries must be between 0 and 100")
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry_max_seconds must be at least retry_base_seconds")

    def retry_delay(self, retry_count: int) -> float:
        return min(self.retry_max_seconds, self.retry_base_seconds * (2 ** min(retry_count, 100)))

    @classmethod
    def from_environment(cls, env_file: Path | None = None) -> "WorkerSettings":
        values = {**dotenv_values(env_file or PROJECT_ROOT / ".env"), **os.environ}
        defaults = cls()
        overrides = {}
        for name in cls.__dataclass_fields__:
            raw = values.get("WORKER_" + name.upper())
            if raw is not None:
                converter = int if name == "max_auto_retries" else float
                try:
                    overrides[name] = converter(raw)
                except (ValueError, TypeError):
                    raise ValueError(f"Invalid WORKER_{name.upper()}") from None
            else:
                overrides[name] = getattr(defaults, name)
        return cls(**overrides)
