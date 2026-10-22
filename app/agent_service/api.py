from __future__ import annotations

import hmac
import json
from uuid import UUID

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
from app.agent_service.service import cancel_run, get_run, receipt_of, snapshot_of, submit_run
from app.db.session import get_session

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
