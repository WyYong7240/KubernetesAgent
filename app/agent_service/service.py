from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.agent_gateway.contracts import (
    AnalysisConflictError,
    AnalysisReceipt,
    AnalysisRequest,
    AnalysisResult,
    AnalysisRunNotFoundError,
    AnalysisSnapshot,
    AnalysisState,
    RunBinding,
)
from app.agent_service.chat import ChatAgent
from app.agent_service.config import AgentServiceSettings
from app.db.models import AgentMessage, AgentSession, AnalysisRun
from app.models.enums import AgentMessageRole, AgentSessionType, AnalysisRunStatus

TERMINAL_STATES = frozenset(
    {AnalysisRunStatus.SUCCEEDED, AnalysisRunStatus.FAILED, AnalysisRunStatus.CANCELED}
)


class SessionNotFoundError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class RunClaim:
    run_id: UUID
    session_id: UUID
    settings: AgentServiceSettings
    input_request: dict[str, Any]
    attempts: int
    deadline_at: datetime


async def database_now(session: AsyncSession) -> datetime:
    if session.get_bind().dialect.name == "postgresql":
        return await session.scalar(select(func.clock_timestamp()))
    return datetime.now(UTC)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


async def _owned_run(session: AsyncSession, claim: RunClaim, owner: str) -> AnalysisRun | None:
    # attempts is the fencing generation, including when the same owner is reused.
    run = await session.scalar(
        select(AnalysisRun).where(
            AnalysisRun.id == claim.run_id,
            AnalysisRun.status == AnalysisRunStatus.RUNNING,
            AnalysisRun.lease_owner == owner,
            AnalysisRun.attempts == claim.attempts,
        ).with_for_update()
    )
    if run is None or run.lease_expires_at is None:
        return None
    if _utc(run.lease_expires_at) <= await database_now(session):
        return None
    return run


async def renew_run(session: AsyncSession, claim: RunClaim, *, owner: str) -> bool:
    run = await _owned_run(session, claim, owner)
    if run is None:
        return False
    run.lease_expires_at = await database_now(session) + timedelta(seconds=claim.settings.lease_seconds)
    await session.flush()
    return True


async def chat_turn(
    session: AsyncSession,
    agent: ChatAgent,
    *,
    thread_id: str,
    message: str,
    history_limit: int = 20,
    owner_id: str | None = None,
) -> tuple[str, AgentSession]:
    """One chat turn, serialized per thread by locking the Session row.

    The model runs inside that transaction so concurrent turns on the same thread
    cannot interleave messages; chat latency is bounded by the model timeout.
    """
    agent_session = await session.scalar(
        select(AgentSession)
        .where(
            AgentSession.session_type == AgentSessionType.CHAT,
            AgentSession.external_thread_id == thread_id,
            AgentSession.owner_id == owner_id,
        )
        .with_for_update()
    )
    if agent_session is None:
        agent_session = AgentSession(
            session_type=AgentSessionType.CHAT,
            external_thread_id=thread_id,
            owner_id=owner_id,
            title=f"Chat {thread_id[:24]}",
        )
        session.add(agent_session)
        await session.flush()

    history_rows = list(
        (
            await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.session_id == agent_session.id)
                .order_by(AgentMessage.sequence.desc())
                .limit(history_limit)
            )
        ).all()
    )
    history = [
        {"role": row.role.value, "content": row.content}
        for row in reversed(history_rows)
        if row.role in {AgentMessageRole.USER, AgentMessageRole.ASSISTANT}
    ]
    next_sequence = (
        await session.scalar(
            select(func.coalesce(func.max(AgentMessage.sequence), 0)).where(
                AgentMessage.session_id == agent_session.id
            )
        )
    ) + 1
    session.add(
        AgentMessage(
            session_id=agent_session.id,
            role=AgentMessageRole.USER,
            content=message[:8000],
            sequence=next_sequence,
        )
    )
    reply = await agent.respond(history, message)
    session.add(
        AgentMessage(
            session_id=agent_session.id,
            role=AgentMessageRole.ASSISTANT,
            content=reply[:8000],
            sequence=next_sequence + 1,
        )
    )
    await session.flush()
    return reply, agent_session


async def load_session_view(
    session: AsyncSession, session_id: UUID, *, message_limit: int = 50, run_limit: int = 20, before_sequence: int | None = None
) -> tuple[AgentSession, list[AgentMessage], list[AnalysisRun]]:
    agent_session = await session.get(AgentSession, session_id)
    if agent_session is None:
        raise SessionNotFoundError(str(session_id))
    messages = list(
        (
            await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.session_id == session_id, AgentMessage.sequence < before_sequence if before_sequence is not None else True)
                .order_by(AgentMessage.sequence.desc())
                .limit(message_limit)
            )
        ).all()
    )
    runs = list(
        (
            await session.scalars(
                select(AnalysisRun)
                .where(AnalysisRun.session_id == session_id)
                .order_by(AnalysisRun.created_at.desc())
                .limit(run_limit)
            )
        ).all()
    )
    return agent_session, list(reversed(messages)), runs


async def queued_run_count(session: AsyncSession) -> int:
    return int(
        await session.scalar(
            select(func.count(AnalysisRun.id)).where(AnalysisRun.status == AnalysisRunStatus.QUEUED)
        )
        or 0
    )


async def running_run_count(session: AsyncSession) -> int:
    return int(
        await session.scalar(
            select(func.count(AnalysisRun.id)).where(AnalysisRun.status == AnalysisRunStatus.RUNNING)
        )
        or 0
    )


def binding_of(run: AnalysisRun) -> RunBinding:
    return RunBinding(
        work_order_id=run.work_order_id,
        run_id=run.id,
        attempt_count=run.attempt_count,
        analysis_generation=run.analysis_generation,
        context_version=run.context_version,
        context_hash=run.context_hash,
        input_hash=run.input_hash,
    )


def receipt_of(run: AnalysisRun, session: AgentSession) -> AnalysisReceipt:
    return AnalysisReceipt(
        session_id=session.id,
        binding=binding_of(run),
        state=AnalysisState(run.status.value),
    )


def snapshot_of(run: AnalysisRun) -> AnalysisSnapshot:
    result = AnalysisResult.model_validate(run.result) if run.result is not None else None
    return AnalysisSnapshot(
        session_id=run.session_id,
        binding=binding_of(run),
        state=AnalysisState(run.status.value),
        result=result,
        error_code=run.error_code,
    )


async def submit_run(session: AsyncSession, request: AnalysisRequest) -> tuple[AnalysisRun, AgentSession]:
    """Idempotent durable accept: same run/input returns the existing Session and Run."""
    existing = await session.get(AnalysisRun, request.run_id)
    if existing is not None:
        if existing.input_hash != request.input_hash:
            raise AnalysisConflictError("Same run_id was submitted with different canonical input")
        agent_session = await session.get(AgentSession, existing.session_id)
        assert agent_session is not None
        return existing, agent_session

    agent_session = await ensure_work_order_session(session, request.work_order_id,
        authorized_scope=request.authorized_scope.model_dump(mode="json"))
    await session.refresh(agent_session, with_for_update=True)

    run = AnalysisRun(
        id=request.run_id,
        session_id=agent_session.id,
        work_order_id=request.work_order_id,
        status=AnalysisRunStatus.QUEUED,
        attempt_count=request.attempt_count,
        analysis_generation=request.analysis_generation,
        context_version=request.context_version,
        context_hash=request.context_hash,
        input_hash=request.input_hash,
        input_request=request.model_dump(mode="json"),
    )
    session.add(run)
    await session.flush()
    target = request.context_snapshot.get("target") or {}
    await _append_message(session, session_id=agent_session.id, run_id=run.id,
        role=AgentMessageRole.SYSTEM,
        content=f"上下文 v{request.context_version} · {request.context_hash}\n目标 {target.get('kind', '')}/{target.get('name', '')}；证据 {len(request.context_snapshot.get('evidence') or [])} 项。完整证据见工单上下文。")
    latest = next((item.get("content") for item in reversed(request.supplementary_inputs)
                   if item.get("role") == "user"), None)
    await session.flush()
    await _append_message(session, session_id=agent_session.id, run_id=run.id,
        role=AgentMessageRole.USER, content=latest or "基于已采集上下文分析故障，并生成首版自愈草案。")
    await session.flush()
    return run, agent_session


async def ensure_work_order_session(session: AsyncSession, work_order_id: UUID, *, authorized_scope: dict | None = None) -> AgentSession:
    agent_session = await session.scalar(select(AgentSession).where(AgentSession.work_order_id == work_order_id).with_for_update())
    if agent_session is None:
        agent_session = AgentSession(session_type=AgentSessionType.WORK_ORDER, work_order_id=work_order_id,
                                     authorized_scope=authorized_scope,
                                     title=f"工单 {str(work_order_id)[:8]}")
        session.add(agent_session)
        await session.flush()
    elif authorized_scope:
        old = agent_session.authorized_scope
        if old and any(old.get(key) != authorized_scope.get(key) for key in ("cluster", "namespace")):
            raise AnalysisConflictError("Session scope cannot be changed")
        agent_session.authorized_scope = authorized_scope
    return agent_session


async def get_run(session: AsyncSession, run_id: UUID, *, for_update: bool = False) -> AnalysisRun:
    statement = select(AnalysisRun).where(AnalysisRun.id == run_id)
    if for_update:
        statement = statement.with_for_update()
    run = await session.scalar(statement)
    if run is None:
        raise AnalysisRunNotFoundError(str(run_id))
    return run


async def cancel_run(session: AsyncSession, run_id: UUID) -> AnalysisRun:
    run = await get_run(session, run_id, for_update=True)
    if run.status in TERMINAL_STATES:
        return run
    now = await database_now(session)
    run.cancel_requested_at = now
    if run.status is AnalysisRunStatus.QUEUED:
        run.status = AnalysisRunStatus.CANCELED
        run.error_code = "canceled_before_start"
        run.finished_at = now
    # A RUNNING run is canceled best-effort: the engine cannot be interrupted safely,
    # so the runner refuses to persist its result once the cancel flag is visible.
    await session.flush()
    return run


async def claim_next_run(
    session: AsyncSession, *, owner: str, settings: AgentServiceSettings, now: datetime
) -> RunClaim | None:
    """Lock one eligible queued run; the partial unique index serializes each session."""
    running = aliased(AnalysisRun)
    busy = (
        select(running.id)
        .where(running.session_id == AnalysisRun.session_id, running.status == AnalysisRunStatus.RUNNING)
        .exists()
    )
    run = await session.scalar(
        select(AnalysisRun)
        .where(AnalysisRun.status == AnalysisRunStatus.QUEUED, ~busy)
        .order_by(AnalysisRun.created_at, AnalysisRun.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if run is None:
        return None
    run.status = AnalysisRunStatus.RUNNING
    run.attempts += 1
    run.lease_owner = owner
    run.lease_expires_at = now + timedelta(seconds=settings.lease_seconds)
    run.deadline_at = now + timedelta(seconds=settings.max_run_seconds)
    run.started_at = run.started_at or now
    await session.flush()
    return RunClaim(
        run_id=run.id,
        session_id=run.session_id,
        settings=settings,
        input_request=dict(run.input_request),
        attempts=run.attempts,
        deadline_at=run.deadline_at,
    )


async def _append_message(
    session: AsyncSession, *, session_id: UUID, run_id: UUID, role: AgentMessageRole, content: str
) -> None:
    await session.scalar(select(AgentSession.id).where(AgentSession.id == session_id).with_for_update())
    sequence = (
        await session.scalar(
            select(func.coalesce(func.max(AgentMessage.sequence), 0)).where(AgentMessage.session_id == session_id)
        )
    ) + 1
    session.add(
        AgentMessage(
            session_id=session_id, run_id=run_id, role=role, content=content, sequence=sequence
        )
    )


async def complete_run(
    session: AsyncSession,
    claim: RunClaim,
    *,
    owner: str,
    result: AnalysisResult | None,
    error_code: str | None = None,
) -> bool:
    run = await _owned_run(session, claim, owner)
    if run is None:
        return False
    now = await database_now(session)
    if run.cancel_requested_at is not None:
        run.status = AnalysisRunStatus.CANCELED
        run.error_code = "canceled_during_run"
        run.finished_at = now
        run.lease_owner = None
        run.lease_expires_at = None
        await session.flush()
        return True
    if result is not None and run.deadline_at is not None and _utc(run.deadline_at) <= now:
        error_code = "run_timeout"
    if error_code is not None:
        run.status = AnalysisRunStatus.FAILED
        run.error_code = error_code
        run.finished_at = now
        run.lease_owner = None
        run.lease_expires_at = None
        await session.flush()
        return True
    assert result is not None
    run.status = AnalysisRunStatus.SUCCEEDED
    run.result = result.model_dump(mode="json")
    run.output_version = result.output_version
    run.finished_at = now
    run.lease_owner = None
    run.lease_expires_at = None
    run.deadline_at = None
    await _append_message(
        session,
        session_id=run.session_id,
        run_id=run.id,
        role=AgentMessageRole.ASSISTANT,
        content=format_analysis_reply(run.result),
    )
    await session.flush()
    return True


async def recover_expired_runs(
    session: AsyncSession, *, now: datetime, max_attempts: int
) -> int:
    runs = (
        await session.scalars(
            select(AnalysisRun)
            .where(
                AnalysisRun.status == AnalysisRunStatus.RUNNING,
                AnalysisRun.lease_expires_at <= now,
            )
            .order_by(AnalysisRun.lease_expires_at)
            .with_for_update(skip_locked=True)
            .limit(50)
        )
    ).all()
    for run in runs:
        if run.cancel_requested_at is not None:
            run.status = AnalysisRunStatus.CANCELED
            run.error_code = "canceled_during_run"
            run.finished_at = now
            run.lease_owner = None
            run.lease_expires_at = None
            run.deadline_at = None
        elif run.attempts < max_attempts:
            run.status = AnalysisRunStatus.QUEUED
            run.lease_owner = None
            run.lease_expires_at = None
            run.deadline_at = None
        else:
            run.status = AnalysisRunStatus.FAILED
            run.error_code = "lease_expired"
            run.finished_at = now
            run.lease_owner = None
            run.lease_expires_at = None
    return len(runs)


def format_analysis_reply(result: dict) -> str:
    from app.context.redaction import redact_text
    diagnosis = result.get("diagnosis") or {}
    simulated = diagnosis.get("simulated", False)
    parts = [f"模型：{diagnosis.get('model', diagnosis.get('engine', 'unknown'))} · "
             + ("录制／模拟结果" if simulated else "真实模型结果"), str(diagnosis.get("summary", "analysis completed"))]
    for hypothesis in diagnosis.get("hypotheses") or []:
        parts.append(f"- {hypothesis.get('statement', '')}（置信度 {hypothesis.get('confidence', '')}）")
    if diagnosis.get("missing_information"):
        parts.append("待补充信息：\n" + "\n".join(str(v) for v in diagnosis["missing_information"]))
    if diagnosis.get("observations"):
        parts.append("观察结果：\n```json\n" + json.dumps(diagnosis["observations"], ensure_ascii=False, indent=2) + "\n```")
    for index, candidate in enumerate(result.get("plan_candidates") or [], 1):
        parts.append(f"### 自愈候选 {index}\n```json\n" + json.dumps(candidate, ensure_ascii=False, indent=2) + "\n```")
    for draft in result.get("command_drafts") or []:
        parts.append("```\n" + draft.get("display_command", "") + "\n```\n" + draft.get("rationale", ""))
    return redact_text("\n\n".join(parts))
