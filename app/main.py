from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.work_orders import router as work_orders_router
from app.core.config import Settings
from app.db.session import create_session_factory
from app.security.config import SecuritySettings
from app.security.middleware import SecurityMiddleware
from app.security.auth import router as auth_router


def create_app(settings: Settings | None = None, *, security: SecuritySettings | None = None) -> FastAPI:
    runtime_settings = settings or Settings.from_environment()
    security = security or SecuritySettings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        security.validate()
        from app.operations.policy import load_policy
        load_policy()
        from app.approvals.policy import load_policy as load_approval_policy
        load_approval_policy()
        if security.mode == "local" and not runtime_settings.database_url:
            raise ValueError("DATABASE_URL is required for authenticated deployment")
        app.state.settings = runtime_settings
        app.state.engine = None
        app.state.session_factory = None
        if runtime_settings.database_url:
            engine, session_factory = create_session_factory(runtime_settings.database_url)
            if security.mode == "local":
                from app.security.database import validate_runtime_database
                try:
                    await validate_runtime_database(engine)
                except Exception:
                    await engine.dispose()
                    raise
            app.state.engine = engine
            app.state.session_factory = session_factory
        yield
        if app.state.engine is not None:
            await app.state.engine.dispose()

    app = FastAPI(
        title="KubernetesAgent Control Plane",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(work_orders_router)
    app.state.security = security
    app.include_router(auth_router)
    # Fixed /validations/{id}/approvals precedes PR8's /validations/{id}/{action}.
    from app.api.approvals import router as approvals_router
    from app.api.executions import router as executions_router
    app.include_router(executions_router)
    from app.api.runtime_metrics import router as runtime_metrics_router
    app.include_router(runtime_metrics_router)
    app.include_router(approvals_router)
    from app.api.interaction import router as interaction_router
    app.include_router(interaction_router)
    from app.api.operations import router as operations_router
    app.include_router(operations_router)
    from app.api.rollouts import router as rollouts_router
    from app.api.resource_advice import router as resource_advice_router
    app.include_router(rollouts_router)
    app.include_router(resource_advice_router)
    app.add_middleware(SecurityMiddleware, config=security)
    if runtime_settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(runtime_settings.cors_origins),
            allow_methods=["GET", "POST"],
            allow_credentials=True,
            allow_headers=["Content-Type", "X-CSRF-Token"],
        )

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
