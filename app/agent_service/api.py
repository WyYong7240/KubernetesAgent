from __future__ import annotations

from datetime import datetime
import hmac
import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisReceipt,
    AnalysisRequest,
    AnalysisRunNotFoundError,
    AnalysisSnapshot,
)
from app.agent_service.chat import build_chat_agent
from app.agent_service.config import AgentServiceSettings
from app.agent_service.errors import ChatUnavailable
from app.agent_service.service import (
    SessionNotFoundError,
    cancel_run,
    chat_turn,
    get_run,
    load_session_view,
    queued_run_count,
    receipt_of,
    snapshot_of,
    submit_run,
)
from app.db.session import get_session
from app.security.identity import current_principal, require_scope
from app.models.api import FaultScope


class SessionMessageView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str
    content: str
    run_id: UUID | None
    sequence: int
    created_at: datetime


class SessionRunView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    status: str
    attempts: int
    context_version: int
    created_at: datetime
    finished_at: datetime | None
    result_version: int | None
    error_code: str | None


class SessionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    session_type: str
    work_order_id: UUID | None
    created_at: datetime
    messages: list[SessionMessageView]
    runs: list[SessionRunView]

router = APIRouter(prefix="/internal/v1", tags=["internal-analysis"])
chat_router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=10000)
    thread_id: str = Field(min_length=1, max_length=128)

    @field_validator("thread_id")
    @classmethod
    def normalize_thread_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("thread_id must not be blank")
        return value


class ChatResponse(BaseModel):
    reply: str


def service_settings(request: Request) -> AgentServiceSettings:
    settings = getattr(request.app.state, "agent_settings", None)
    if settings is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service is not configured.")
    return settings


def verify_internal_token(
    request: Request,
    x_internal_service_token: str | None = Header(default=None, alias="X-Internal-Service-Token"),
) -> None:
    """Legacy transport compatibility; PR7 middleware requires a service principal."""
    settings = service_settings(request)
    if settings.internal_token is None:
        return
    if not x_internal_service_token or not hmac.compare_digest(
        x_internal_service_token, settings.internal_token
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid internal service token.")


@router.post(
    "/analysis-runs",
    response_model=AnalysisReceipt,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_internal_token)],
)
async def submit_analysis_run(
    payload: AnalysisRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> AnalysisReceipt:
    settings = service_settings(request)
    require_scope(payload.authorized_scope.model_dump())
    encoded = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
    if len(encoded) > settings.max_input_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Analysis input exceeds the configured size limit.",
        )
    try:
        async with session.begin():
            from app.db.models import AnalysisRun

            existing = await session.get(AnalysisRun, payload.run_id)
            if existing is None and await queued_run_count(session) >= settings.max_queued_runs:
                # Idempotent replays of an accepted run are never rejected by the cap.
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Analysis queue is full; retry later.",
                    headers={"Retry-After": "5"},
                )
            run, agent_session = await submit_run(session, payload)
    except IntegrityError:
        # A concurrent submit may have created the work-order Session (or the Run) first.
        async with session.begin():
            run, agent_session = await submit_run(session, payload)
    except AnalysisConflictError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error
    return receipt_of(run, agent_session)


@router.get(
    "/analysis-runs/{run_id}",
    response_model=AnalysisSnapshot,
    dependencies=[Depends(verify_internal_token)],
)
async def get_analysis_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
) -> AnalysisSnapshot:
    try:
        parsed = UUID(run_id)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found.") from error
    try:
        async with session.begin():
            run = await get_run(session, parsed)
            require_scope(run.input_request.get("authorized_scope") or {})
    except AnalysisRunNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found.") from error
    return snapshot_of(run)


@router.post(
    "/analysis-runs/{run_id}/cancel",
    response_model=AnalysisSnapshot,
    dependencies=[Depends(verify_internal_token)],
)
async def cancel_analysis_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
) -> AnalysisSnapshot:
    try:
        parsed = UUID(run_id)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found.") from error
    try:
        async with session.begin():
            run = await get_run(session, parsed, for_update=True)
            require_scope(run.input_request.get("authorized_scope") or {})
            run = await cancel_run(session, parsed)
    except AnalysisRunNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found.") from error
    return snapshot_of(run)

@chat_router.post("/api/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ChatResponse:
    """Compatible with the legacy ``/api/chat`` request/response shape.

    Chat fails closed when no model is configured instead of returning canned text.
    """
    settings = service_settings(request)
    agent = getattr(request.app.state, "chat_agent", None)
    if agent is None:
        agent = build_chat_agent(settings)
    try:
        try:
            async with session.begin():
                reply, _ = await chat_turn(
                    session,
                    agent,
                    thread_id=payload.thread_id,
                    message=payload.message,
                    history_limit=settings.chat_history_limit,
                    owner_id=request.state.principal.id,
                )
        except IntegrityError:
            # Two first turns raced to create the same thread; retry once on the existing row.
            async with session.begin():
                reply, _ = await chat_turn(
                    session,
                    agent,
                    thread_id=payload.thread_id,
                    message=payload.message,
                    history_limit=settings.chat_history_limit,
                    owner_id=request.state.principal.id,
                )
    except ChatUnavailable as error:
        detail = (
            "Chat model is not configured."
            if error.code == "model_not_configured"
            else "Chat model is unavailable."
        )
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail) from error
    return ChatResponse(reply=reply)


@router.get(
    "/sessions/{session_id}",
    response_model=SessionView,
    dependencies=[Depends(verify_internal_token)],
)
async def get_session_view(
    session_id: str,
    before_sequence: int | None = Query(default=None, ge=1),
    session: AsyncSession = Depends(get_session),
) -> SessionView:
    try:
        parsed = UUID(session_id)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.") from error
    try:
        async with session.begin():
            agent_session, messages, runs = await load_session_view(session, parsed, before_sequence=before_sequence)
            identity = current_principal.get()
            if identity and not identity.development:
                if agent_session.session_type.value != "work_order":
                    raise HTTPException(403, "Service identity cannot read personal Chat sessions.")
                require_scope(agent_session.authorized_scope or {})
    except SessionNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.") from error
    return SessionView(
        session_id=agent_session.id,
        session_type=agent_session.session_type.value,
        work_order_id=agent_session.work_order_id,
        created_at=agent_session.created_at,
        messages=[
            SessionMessageView(
                role=message.role.value,
                content=message.content,
                run_id=message.run_id,
                sequence=message.sequence,
                created_at=message.created_at,
            )
            for message in messages
        ],
        runs=[
            SessionRunView(
                run_id=run.id,
                status=run.status.value,
                attempts=run.attempts,
                context_version=run.context_version,
                created_at=run.created_at,
                finished_at=run.finished_at,
                result_version=run.output_version,
                error_code=run.error_code,
            )
            for run in runs
        ],
    )


class EnsureSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_order_id: UUID
    authorized_scope: FaultScope | None = None


@router.post("/work-order-sessions/ensure", dependencies=[Depends(verify_internal_token)])
async def ensure_session(payload: EnsureSessionRequest, session: AsyncSession = Depends(get_session)):
    from app.agent_service.service import ensure_work_order_session
    scope = payload.authorized_scope.model_dump(mode="json") if payload.authorized_scope else None
    require_scope(scope or {})
    try:
        async with session.begin():
            row = await ensure_work_order_session(session, payload.work_order_id, authorized_scope=scope)
    except IntegrityError:
        async with session.begin():
            row = await ensure_work_order_session(session, payload.work_order_id, authorized_scope=scope)
    except AnalysisConflictError as error:
        raise HTTPException(409, str(error)) from error
    return {"session_id": str(row.id), "work_order_id": str(row.work_order_id), "session_type": "work_order"}
