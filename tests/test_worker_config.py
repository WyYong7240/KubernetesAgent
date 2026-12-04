from dataclasses import replace
import os

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import DemoHandler
from app.work_orders.queue import ContextQueue
from app.work_orders.worker import ContextWorker


@pytest.mark.parametrize("overrides", [
    {"lease_seconds": 0}, {"poll_seconds": float("nan")}, {"max_processing_seconds": -1},
    {"heartbeat_seconds": 31}, {"max_auto_retries": -1}, {"retry_max_seconds": 0.5},
])
def test_invalid_worker_limits_are_rejected(overrides):
    with pytest.raises(ValueError):
        replace(WorkerSettings(), **overrides)


def test_worker_dotenv_overrides_and_backoff_are_bounded(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("WORKER_LEASE_SECONDS=8\nWORKER_HEARTBEAT_SECONDS=2\nWORKER_MAX_AUTO_RETRIES=2\n")
    for key in list(os.environ):
        if key.startswith("WORKER_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("WORKER_LEASE_SECONDS", "12")
    settings = WorkerSettings.from_environment(env_file)
    assert settings.lease_seconds == 12 and settings.max_auto_retries == 2
    assert settings.retry_delay(1000) == settings.retry_max_seconds
    monkeypatch.setenv("WORKER_POLL_SECONDS", "")
    with pytest.raises(ValueError, match="WORKER_POLL_SECONDS"):
        WorkerSettings.from_environment(env_file)


def test_sqlite_cannot_claim_worker_leases_and_unsafe_handlers_are_rejected():
    sessions = async_sessionmaker(create_async_engine("sqlite+aiosqlite:///:memory:"))
    with pytest.raises(ValueError, match="PostgreSQL"):
        ContextQueue(sessions, owner="test", handler_key="test")

    class UnsafeHandler(DemoHandler):
        readonly = False

    with pytest.raises(ValueError, match="readonly"):
        ContextWorker(sessions, owner="test", handler=UnsafeHandler())
    with pytest.raises(ValueError, match="isolated demo:"):
        ContextWorker(sessions, owner="test", handler=DemoHandler(), queue_name="context")
