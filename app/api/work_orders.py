from __future__ import annotations

from app.policy.views import plan_responses

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_gateway.client import GatewayUnavailable, HttpAgentGateway
from app.agent_gateway.contracts import AnalysisRunNotFoundError
from app.agent_gateway.dispatch import DispatchSettings
from app.api.dependencies import verify_dagger_signature
from app.db.models import WorkOrder
from app.db.session import get_session
from app.models.api import (
    AnalysisRequestResponse,
    AuditEventResponse,
    FaultContextEvidenceResponse,
    FaultContextResponse,
    RootCauseEventCreate,
    RootCauseEventDetailResponse,
    RootCauseEventReceipt,
    WorkOrderDetailResponse,
    WorkOrderResponse,
    WorkOrderActionRequest,
    WorkOrderPageResponse,
    WorkOrderReanalysisRequest,
    WorkOrderSessionResponse,
    WorkOrderSummaryResponse,
    SessionMessageResponse,
    SessionRunResponse,
)
from app.models.enums import WorkOrderStatus
from app.work_orders.transitions import allowed_manual_actions
from app.work_orders.service import WorkOrderNotFoundError, WorkOrderService, WorkOrderStateError
from app.work_orders.session_view import load_work_order_session
from app.security.identity import actor, current_principal

router = APIRouter(prefix="/api/v1", tags=["work-orders"])


def work_order_response(work_order: WorkOrder) -> WorkOrderResponse:
    return WorkOrderResponse(
        id=work_order.id,
        status=work_order.status,
        automation_mode=work_order.automation_mode,
        control_mode=work_order.control_mode or "manual",
        control_revision=work_order.control_revision or 1,
        mode_source=work_order.mode_source or "event",
        agent_session_id=work_order.agent_session_id,
        priority=work_order.priority,
        attempt_count=work_order.attempt_count,
        auto_retry_count=work_order.auto_retry_count,
        analysis_generation=work_order.analysis_generation,
        next_run_at=work_order.next_run_at,
        lease_owner=work_order.lease_owner,
        lease_expires_at=work_order.lease_expires_at,
        lease_generation=work_order.lease_generation,
        processing_deadline_at=work_order.processing_deadline_at,
        last_error_code=work_order.last_error_code,
        created_at=work_order.created_at,
        updated_at=work_order.updated_at,
        allowed_actions=(allowed_manual_actions(work_order.status) if current_principal.get() is None or "operator" in current_principal.get().roles else []),
        is_demo=work_order.queue_name.startswith("demo:"),
    )


def detail_response(work_order: WorkOrder) -> WorkOrderDetailResponse:
    base = work_order_response(work_order)
    return WorkOrderDetailResponse(
        **base.model_dump(),
        root_cause_events=[
            RootCauseEventDetailResponse(
                id=event.id,
                source=event.source,
                external_event_id=event.external_event_id,
                schema_version=event.schema_version,
                correlation_key=event.correlation_key,
                payload=event.payload,
                payload_hash=event.payload_hash,
                received_at=event.received_at,
            )
            for event in sorted(work_order.root_cause_events, key=lambda item: (item.received_at, item.id))
        ],
        audit_events=[
            AuditEventResponse(
                id=event.id,
                event_type=event.event_type,
                from_status=event.from_status,
                to_status=event.to_status,
                actor_type=event.actor_type,
                actor_id=event.actor_id,
                details=event.details,
                created_at=event.created_at,
            )
            for event in sorted(work_order.audit_events, key=lambda item: (item.created_at, item.id))
        ],
        context=context_response(work_order),
        analysis_request=analysis_request_response(work_order),
        command_plans=plan_responses(work_order),
    )


def context_response(work_order: WorkOrder) -> FaultContextResponse | None:
    contexts = sorted(work_order.fault_contexts, key=lambda item: item.version)
    if not contexts:
        return None
    context = contexts[-1]
    return FaultContextResponse(
        id=context.id,
        version=context.version,
        completeness=context.completeness,
        collector_version=context.collector_version,
        collected_at=context.collected_at,
        context_hash=context.context_hash,
        cluster=context.cluster,
        namespace=context.namespace,
        workload={
            "kind": context.workload_kind,
            "name": context.workload_name,
            "uid": context.workload_uid,
            "resource_version": context.workload_resource_version,
        },
        payload=context.payload,
        evidence=[FaultContextEvidenceResponse(**item) for item in context.evidence],
        errors=context.errors,
    )


def analysis_request_response(work_order: WorkOrder) -> AnalysisRequestResponse | None:
    requests = sorted(work_order.analysis_requests, key=lambda item: (item.created_at, item.id))
    if not requests:
        return None
    request = requests[-1]
    return AnalysisRequestResponse(
        id=request.id,
        run_id=request.run_id,
        status=request.status,
        attempt_count=request.attempt_count,
        analysis_generation=request.analysis_generation,
        context_version=request.context_version,
        context_hash=request.context_hash,
        input_hash=request.input_hash,
        dispatch_attempts=request.dispatch_attempts,
        last_error_code=request.last_error_code,
        agent_session_id=request.agent_session_id,
        result=request.result,
        result_version=request.result_version,
        imported_at=request.imported_at,
        created_at=request.created_at,
    )


@router.post(
    "/root-cause-events",
    response_model=RootCauseEventReceipt,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_dagger_signature)],
)
async def receive_root_cause_event(
    event: RootCauseEventCreate,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> RootCauseEventReceipt:
    service = WorkOrderService(session)
    root_cause_event, work_order, deduplicated = await service.ingest_event(event)
    if deduplicated:
        response.status_code = status.HTTP_200_OK
    return RootCauseEventReceipt(
        event_id=root_cause_event.id,
        work_order_id=work_order.id,
        status=work_order.status,
        deduplicated=deduplicated,
    )


@router.get("/work-orders", response_model=list[WorkOrderResponse])
async def list_work_orders(
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
) -> list[WorkOrderResponse]:
    bounded_limit = min(max(limit, 1), 100)
    return [work_order_response(item) for item in await WorkOrderService(session).list_work_orders(bounded_limit)]


@router.get("/work-orders/search", response_model=WorkOrderPageResponse)
async def search_work_orders(
    page: int = Query(default=1, ge=1, le=1_000_000),
    page_size: int = Query(default=12, ge=1, le=100),
    status_filter: WorkOrderStatus | None = Query(default=None, alias="status"),
    source: str | None = Query(default=None, min_length=1, max_length=64),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderPageResponse:
    orders, total = await WorkOrderService(session).search_work_orders(
        page=page, page_size=page_size, status=status_filter, source=source
    )
    items = []
    for order in orders:
        events = sorted(order.root_cause_events, key=lambda item: (item.received_at, item.id))
        event = events[0] if events else None
        payload = event.payload if event else {}
        items.append(WorkOrderSummaryResponse(
            **work_order_response(order).model_dump(),
            source=event.source if event else None,
            root_cause_summary=payload.get("root_cause", {}).get("summary"),
            scope=payload.get("scope"),
        ))
    return WorkOrderPageResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/work-orders/{work_order_id}", response_model=WorkOrderDetailResponse)
async def get_work_order(
    work_order_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> WorkOrderDetailResponse:
    try:
        return detail_response(await WorkOrderService(session).get_work_order(work_order_id))
    except WorkOrderNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work order not found.") from error


async def change_state_response(
    operation: str,
    work_order_id: UUID,
    actor_id: str | None,
    session: AsyncSession,
    reason: str | None = None,
) -> WorkOrderResponse:
    service = WorkOrderService(session)
    try:
        if operation == "trigger":
            work_order = await service.trigger_manual(work_order_id, actor_id, reason)
        elif operation == "retry":
            work_order = await service.retry(work_order_id, actor_id, reason)
        else:
            work_order = await service.cancel(work_order_id, actor_id, reason)
        return work_order_response(work_order)
    except WorkOrderNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work order not found.") from error
    except WorkOrderStateError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error


@router.post("/work-orders/{work_order_id}/trigger", response_model=WorkOrderResponse)
async def trigger_work_order(
    work_order_id: UUID,
    x_actor_id: str = Depends(actor),
    action: WorkOrderActionRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderResponse:
    return await change_state_response("trigger", work_order_id, x_actor_id, session, action.reason if action else None)


@router.post("/work-orders/{work_order_id}/retry", response_model=WorkOrderResponse)
async def retry_work_order(
    work_order_id: UUID,
    x_actor_id: str = Depends(actor),
    action: WorkOrderActionRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderResponse:
    return await change_state_response("retry", work_order_id, x_actor_id, session, action.reason if action else None)


@router.get("/work-orders/{work_order_id}/session", response_model=WorkOrderSessionResponse)
async def get_work_order_session(
    work_order_id: UUID,
    before_sequence: int | None = Query(default=None, ge=1),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderSessionResponse:
    dispatch = DispatchSettings.from_environment()
    gateway = HttpAgentGateway(
        dispatch.agent_service_url,
        token=dispatch.internal_token,
        timeout=dispatch.request_timeout_seconds,
    )
    try:
        payload = await load_work_order_session(session, work_order_id, gateway, before_sequence=before_sequence)
    except WorkOrderNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work order not found.") from error
    except WorkOrderStateError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent session is not available yet."
        ) from error
    except AnalysisRunNotFoundError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent session not found at the service."
        ) from error
    except GatewayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Agent service is unavailable."
        ) from error
    finally:
        await gateway.close()
    return WorkOrderSessionResponse(
        work_order_id=payload["work_order_id"],
        agent_session_id=payload["agent_session_id"],
        run_id=payload["run_id"],
        messages=[SessionMessageResponse.model_validate(item) for item in payload["messages"]],
        runs=[SessionRunResponse.model_validate(item) for item in payload["runs"]],
        command_plans=payload["command_plans"],
    )


@router.post("/work-orders/{work_order_id}/reanalyze", response_model=WorkOrderResponse)
async def reanalyze_work_order(
    work_order_id: UUID,
    x_actor_id: str = Depends(actor),
    action: WorkOrderReanalysisRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderResponse:
    from app.work_orders.reanalysis import request_reanalysis

    try:
        work_order = await request_reanalysis(
            session,
            work_order_id,
            actor_id=x_actor_id,
            reason=action.reason if action else None,
            context_version=action.context_version if action else None,
        )
        return work_order_response(work_order)
    except WorkOrderNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Work order not found.") from error
    except WorkOrderStateError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error


@router.post("/work-orders/{work_order_id}/cancel", response_model=WorkOrderResponse)
async def cancel_work_order(
    work_order_id: UUID,
    x_actor_id: str = Depends(actor),
    action: WorkOrderActionRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
) -> WorkOrderResponse:
    return await change_state_response("cancel", work_order_id, x_actor_id, session, action.reason if action else None)
