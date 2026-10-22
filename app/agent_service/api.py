from __future__ import annotations

from datetime import datetime
import hmac
import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisReceipt,
    AnalysisRequest,
    AnalysisRunNotFoundError,
    AnalysisSnapshot,
)
from app.agent_service.config import AgentServiceSettings
from app.agent_service.service import (
    SessionNotFoundError,
    cancel_run,
    get_run,
    load_session_view,
    queued_run_count,
    receipt_of,
    snapshot_of,
    submit_run,
)
from app.db.session import get_session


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


def service_settings(request: Request) -> AgentServiceSettings:
    settings = getattr(request.app.state, "agent_settings", None)
    if settings is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service is not configured.")
    return settings


def verify_internal_token(
    request: Request,
    x_internal_service_token: str | None = Header(default=None, alias="X-Internal-Service-Token"),
) -> None:
    """Optional shared service token until PR7 adds trusted service identity."""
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
            run = await cancel_run(session, parsed)
    except AnalysisRunNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found.") from error
    return snapshot_of(run)

@router.get(
    "/sessions/{session_id}",
    response_model=SessionView,
    dependencies=[Depends(verify_internal_token)],
)
async def get_session_view(
    session_id: str,
    session: AsyncSession = Depends(get_session),
) -> SessionView:
    try:
        parsed = UUID(session_id)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.") from error
    try:
        async with session.begin():
            agent_session, messages, runs = await load_session_view(session, parsed)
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
