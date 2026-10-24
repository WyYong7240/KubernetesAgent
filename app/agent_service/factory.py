from __future__ import annotations

from app.agent_service.config import AgentServiceSettings
from app.agent_service.engine import DiagnosisEngine, MockDiagnosisEngine
from app.agent_service.graph import LangGraphDiagnosisEngine, postgres_checkpointer
from app.agent_service.model import build_model


def build_engine(settings: AgentServiceSettings) -> DiagnosisEngine:
    """Select the mock or LangGraph engine from configuration."""
    if settings.engine == "mock":
        return MockDiagnosisEngine()
    if settings.engine != "langgraph":
        raise ValueError(f"Unknown agent engine: {settings.engine}")
    model = build_model(settings)
    from app.security.config import SecuritySettings
    checkpointer_factory = (
        postgres_checkpointer(settings.checkpoint_dsn, setup=SecuritySettings.from_environment().mode == "development")
        if settings.checkpoint_enabled and settings.checkpoint_dsn
        else None
    )
    return LangGraphDiagnosisEngine(model, checkpointer_factory=checkpointer_factory)
