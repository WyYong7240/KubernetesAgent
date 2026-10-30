"""Windows needs the selector loop for psycopg's async checkpointer."""

import asyncio
import sys
import pytest

if sys.platform == "win32":  # pragma: no cover - platform setup
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(autouse=True)
def explicit_development_identity(monkeypatch):
    """Legacy workflow tests opt into local test identity; PR7 tests pass explicit security."""
    monkeypatch.setenv("AUTH_MODE", "development")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "true")
    monkeypatch.setenv("AUTH_CLUSTER_ID", "")
    monkeypatch.setenv("AUTH_ALLOWED_ORIGINS", "http://test,http://testserver,http://control,http://agent,http://agent.test,http://localhost:5173")
