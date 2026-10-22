"""Standalone KubernetesAgent service entry point.

    python -m app.agent_service           # internal HTTP API on AGENT_SERVICE_PORT (38900)
    python -m app.agent_service.runner    # background analysis runner (separate process)

Chat and work-order analysis share this service and its Session store, but keep
separate Session types; the control plane never imports this package's runner.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agent_service.api import chat_router, router as internal_router
from app.agent_service.chat import build_chat_agent
from app.agent_service.config import AgentServiceSettings
from app.db.session import create_session_factory


def create_app(settings: AgentServiceSettings | None = None) -> FastAPI:
    runtime = settings or AgentServiceSettings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.agent_settings = runtime
        app.state.engine = None
        app.state.session_factory = None
        app.state.chat_agent = build_chat_agent(runtime)
        if runtime.database_url:
            engine, session_factory = create_session_factory(runtime.database_url)
            app.state.engine = engine
            app.state.session_factory = session_factory
        yield
        if app.state.engine is not None:
            await app.state.engine.dispose()

    app = FastAPI(
        title="KubernetesAgent Service",
        version="0.1.0",
        description="Session/Run store and internal analysis protocol; PR5 mock engine.",
        lifespan=lifespan,
    )
    app.include_router(internal_router)
    app.include_router(chat_router)

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "engine": runtime.engine}

    return app


def main() -> None:
    import uvicorn

    settings = AgentServiceSettings.from_environment()
    if not settings.database_url:
        raise SystemExit("DATABASE_URL or AGENT_DATABASE_URL is required for the agent service")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
