from __future__ import annotations

from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.agent_gateway.client import HttpAgentGateway, GatewayUnavailable, GatewayRejected
from app.agent_gateway.dispatch import DispatchSettings
from app.db.models import AgentAnalysisRequest, FaultContext, WorkflowPolicy, WorkOrder
from app.db.session import get_session
from app.models.api import WorkOrderActionRequest
from app.models.enums import AnalysisRequestStatus, WorkOrderStatus
from app.work_orders.interaction import policy_view, set_control, refresh_context, turn_kind
from app.work_orders.reanalysis import request_reanalysis
from app.work_orders.service import WorkOrderService, WorkOrderNotFoundError, WorkOrderStateError
from app.api.work_orders import work_order_response
from app.security.identity import actor, order_scope_condition

router = APIRouter(prefix="/api/v1", tags=["work-order-interaction"])


def local_only(request: Request):
    # All PR6A routes now use the same authenticated and scoped request context.
    return request.state.principal


class ControlRequest(WorkOrderActionRequest):
    automation_mode: Literal["manual_only", "auto_triage", "auto_validate", "approval_required"]
    control_mode: Literal["manual", "automatic"]
    control_revision: int = Field(ge=1)


class PolicyRequest(WorkOrderActionRequest):
    revision: int = Field(ge=0)
    default_mode: Literal["manual_only", "auto_triage"]
    sources: dict[str, Literal["manual_only", "auto_triage"]] = Field(default_factory=dict, max_length=100)

    @field_validator("sources")
    @classmethod
    def normalize_sources(cls, value):
        normalized = {key.strip().lower(): mode for key, mode in value.items()}
        if any(not key or len(key) > 64 for key in normalized) or len(normalized) != len(value):
            raise ValueError("Source names must be unique, nonblank and at most 64 characters")
        return normalized


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    message: str = Field(min_length=1, max_length=8000)
    kind: Literal["auto", "discussion", "plan"] = "auto"

    @field_validator("message")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Message cannot be blank")
        return value.strip()


def gateway():
    settings = DispatchSettings.from_environment()
    return HttpAgentGateway(settings.agent_service_url, token=settings.internal_token,
                            timeout=settings.request_timeout_seconds)


@router.get("/workflow-policy", dependencies=[Depends(local_only)])
async def get_policy(session: AsyncSession = Depends(get_session)):
    async with session.begin():
        return await policy_view(session)


@router.post("/workflow-policy", dependencies=[Depends(local_only)])
async def save_policy(payload: PolicyRequest, x_actor_id: str = Depends(actor), session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            current = await policy_view(session)
            if current["revision"] != payload.revision:
                raise HTTPException(409, "Policy revision changed; refresh first.")
            row = WorkflowPolicy(revision=payload.revision + 1, default_mode=payload.default_mode,
                sources=payload.sources, actor_id=x_actor_id, reason=payload.reason)
            session.add(row)
            from app.security.models import record_security_event
            record_security_event(session, "workflow_policy_changed", x_actor_id,
                                  {"revision": row.revision, "reason": payload.reason})
            await session.flush()
    except IntegrityError as error:
        raise HTTPException(409, "Policy revision changed; refresh first.") from error
    return {"revision": row.revision, "default_mode": row.default_mode, "sources": row.sources}


@router.post("/work-orders/{order_id}/control", dependencies=[Depends(local_only)])
async def control(order_id: UUID, payload: ControlRequest, x_actor_id: str = Depends(actor), session: AsyncSession = Depends(get_session)):
    try:
        order = await set_control(session, order_id, mode=payload.automation_mode, control_mode=payload.control_mode,
            revision=payload.control_revision, actor=x_actor_id, reason=payload.reason)
        return work_order_response(order)
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error
    except WorkOrderStateError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/work-orders/{order_id}/refresh-context", dependencies=[Depends(local_only)])
async def recollect(order_id: UUID, payload: WorkOrderActionRequest, x_actor_id: str = Depends(actor), session: AsyncSession = Depends(get_session)):
    try:
        return work_order_response(await refresh_context(session, order_id, actor=x_actor_id, reason=payload.reason))
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error
    except WorkOrderStateError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/work-orders/{order_id}/analyze", dependencies=[Depends(local_only)], status_code=202)
async def analyze(order_id: UUID, payload: TurnRequest, session: AsyncSession = Depends(get_session)):
    return await enqueue_turn(order_id, payload.model_copy(update={"kind": "plan"}), session, initial=True)


async def enqueue_turn(order_id: UUID, payload: TurnRequest, session: AsyncSession = Depends(get_session), *, initial: bool = False):
    from app.context.redaction import redact_text
    task = "diagnose_and_plan" if payload.kind == "plan" else "discussion" if payload.kind == "discussion" else turn_kind(payload.message)
    message = redact_text(payload.message)
    client = gateway()
    try:
        # Snapshot history before enqueuing, then fence against concurrent active turns
        # inside request_reanalysis's order transaction.
        async with session.begin():
            order = await WorkOrderService(session).get_work_order(order_id)
            if not order.fault_contexts:
                raise WorkOrderStateError("Collect context before starting analysis.")
            existing = await session.scalar(select(AgentAnalysisRequest).where(AgentAnalysisRequest.run_id == payload.request_id))
            if existing is not None:
                previous = next((v.get("content") for v in reversed(existing.input_payload.get("supplementary_inputs", [])) if v.get("role") == "user"), None)
                if existing.work_order_id != order_id or previous != message or existing.input_payload.get("task_type") != task:
                    raise WorkOrderStateError("Request ID is already bound to different input.")
                return {"run_id": str(existing.run_id), "task_type": task, "status": existing.status.value}
        from app.security.identity import current_principal
        identity = current_principal.get()
        if identity and not identity.development:
            context = max(order.fault_contexts, key=lambda c: c.version)
            ensured = await client.ensure_session(order_id, authorized_scope={"cluster": context.cluster, "namespace": context.namespace})
        else:
            ensured = await client.ensure_session(order_id)
        if ensured.get("work_order_id") != str(order_id) or ensured.get("session_type") != "work_order":
            raise WorkOrderStateError("Agent returned an invalid Session binding.")
        view = await client.session_view(UUID(ensured["session_id"]))
        if view.get("work_order_id") != str(order_id) or view.get("session_type") != "work_order":
            raise WorkOrderStateError("Agent returned another work order's history.")
        history = [{"role": m["role"], "content": m["content"], "sequence": m["sequence"]}
                   for m in view.get("messages", []) if m["role"] in {"user", "assistant"}][-12:]
        # Prompt has a finite history budget, while persisted history remains complete.
        remaining = 24000
        selected = []
        for item in reversed(history):
            if len(item["content"]) > remaining:
                break
            selected.insert(0, item)
            remaining -= len(item["content"])
        await request_reanalysis(session, order_id, supplementary_inputs=[*selected, {"role": "user", "content": message}],
                                 task_type=task, run_id=payload.request_id, allow_initial=initial)
        return {"run_id": str(payload.request_id), "task_type": task, "status": "PENDING"}
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error
    except WorkOrderStateError as error:
        raise HTTPException(409, str(error)) from error
    except (GatewayUnavailable, GatewayRejected) as error:
        raise HTTPException(502, "Agent service unavailable") from error
    finally:
        await client.close()


@router.get("/work-order-sessions", dependencies=[Depends(local_only)])
async def session_directory(page: int = Query(1, ge=1, le=1000000), page_size: int = Query(20, ge=1, le=100), session: AsyncSession = Depends(get_session)):
    condition = WorkOrder.fault_contexts.any() & order_scope_condition()
    async with session.begin():
        total = await session.scalar(select(func.count(WorkOrder.id)).where(condition))
        latest_result = select(AgentAnalysisRequest.result).where(AgentAnalysisRequest.work_order_id == WorkOrder.id).order_by(
            AgentAnalysisRequest.created_at.desc(), AgentAnalysisRequest.id.desc()).limit(1).correlate(WorkOrder).scalar_subquery()
        latest_status = select(AgentAnalysisRequest.status).where(AgentAnalysisRequest.work_order_id == WorkOrder.id).order_by(
            AgentAnalysisRequest.created_at.desc(), AgentAnalysisRequest.id.desc()).limit(1).correlate(WorkOrder).scalar_subquery()
        rows = (await session.execute(select(WorkOrder, latest_result, latest_status).where(condition)
            .order_by(WorkOrder.updated_at.desc(), WorkOrder.id.desc()).offset((page-1)*page_size).limit(page_size))).all()
        items = []
        for row, result, run_status in rows:
            items.append({**work_order_response(row).model_dump(mode="json"),
                "session_preview": str(((result or {}).get("diagnosis") or {}).get("summary") or "上下文已就绪，等待分析结果。")[:160],
                "run_status": run_status})
        return {"items": items, "total": total, "page": page, "page_size": page_size}


class ValidationSubmit(WorkOrderActionRequest):
    request_id: UUID
    plan_version: int = Field(ge=1)
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    control_revision: int = Field(ge=1)


class ValidationAction(WorkOrderActionRequest):
    request_id: UUID
    control_revision: int = Field(ge=1)


@router.post("/work-orders/{order_id}/plans/{plan_id}/validate", dependencies=[Depends(local_only)], status_code=202)
async def validate_plan(order_id: UUID, plan_id: UUID, payload: ValidationSubmit,
                        actor_id: str = Depends(actor), session: AsyncSession = Depends(get_session)):
    from app.validation.service import submit
    try:
        async with session.begin():
            order = await WorkOrderService(session)._get_work_order_for_update(order_id)
            row = await submit(session, order, plan_id, request_key=payload.request_id, version=payload.plan_version,
                plan_hash=payload.plan_hash, revision=payload.control_revision, actor=actor_id, reason=payload.reason)
            return {"id": str(row.id), "status": row.status, "stage": row.stage}
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error
    except (WorkOrderStateError, IntegrityError, ValueError) as error:
        raise HTTPException(409, str(error) if isinstance(error, WorkOrderStateError) else "Validation input changed or is invalid; refresh first.") from error


@router.get("/work-orders/{order_id}/validations", dependencies=[Depends(local_only)])
async def validations(order_id: UUID, session: AsyncSession = Depends(get_session)):
    from app.validation.service import view
    try:
        async with session.begin():
            await WorkOrderService(session).get_work_order(order_id)
            from app.validation.config import ValidationSettings
            try:
                config = ValidationSettings.from_environment()
                adapters = {stage: "configured" if getattr(config, stage) else "not_configured"
                            for stage in ("sandbox", "dry_run")}
            except ValueError:
                adapters = {stage: "configuration_invalid" for stage in ("sandbox", "dry_run")}
            return {"items": await view(session, order_id), "adapters": adapters, "execution_enabled": False}
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error


@router.post("/work-orders/{order_id}/validations/{validation_id}/{action}", dependencies=[Depends(local_only)])
async def validation_action(order_id: UUID, validation_id: UUID, action: Literal["start", "withdraw"],
                            payload: ValidationAction, actor_id: str = Depends(actor), session: AsyncSession = Depends(get_session)):
    from app.db.models import ValidationRequest
    from app.validation.service import start, withdraw, audit
    try:
        async with session.begin():
            order = await WorkOrderService(session)._get_work_order_for_update(order_id)
            row = await session.scalar(select(ValidationRequest).where(ValidationRequest.id == validation_id,
                ValidationRequest.work_order_id == order_id).with_for_update())
            if row is None:
                raise HTTPException(404, "Validation not found")
            if action == "start":
                await start(session, order, row, key=payload.request_id, revision=payload.control_revision, reason=payload.reason)
            else:
                await withdraw(session, order, row, revision=payload.control_revision, reason=payload.reason)
            audit(session, row, "validation_human_action", actor_id=actor_id, reason=payload.reason, requested_action=action)
            return {"id": str(row.id), "status": row.status, "stage": row.stage}
    except WorkOrderNotFoundError as error:
        raise HTTPException(404, "Work order not found") from error
    except (WorkOrderStateError, IntegrityError) as error:
        raise HTTPException(409, str(error) if isinstance(error, WorkOrderStateError) else "Validation changed; refresh first.") from error


@router.post("/work-orders/{order_id}/session/messages", dependencies=[Depends(local_only)], status_code=202)
async def message_turn(order_id: UUID, payload: TurnRequest, session: AsyncSession = Depends(get_session)):
    return await enqueue_turn(order_id, payload, session)
