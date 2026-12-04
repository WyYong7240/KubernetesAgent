from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_session
from app.db.models import ValidationRequest, ValidationReport
from app.approvals.models import ApprovalRequest, ApprovalState, ApprovalEvent
from app.approvals.schemas import Submit, Decision
from app.approvals import service
from app.approvals.observer import TargetObserver, ObservationUnavailable
from app.work_orders.service import WorkOrderService, WorkOrderNotFoundError, WorkOrderStateError
from app.validation.service import utc

router = APIRouter(prefix="/api/v1/work-orders", tags=["approvals"])


async def locked(session, order_id, approval_id):
    order = await WorkOrderService(session)._get_work_order_for_update(order_id)
    row = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.id == approval_id,
        ApprovalRequest.work_order_id == order_id))
    if row is None:
        raise HTTPException(404, "Approval not found")
    await session.scalar(select(ValidationRequest).where(ValidationRequest.id == row.validation_id).with_for_update())
    state = await session.scalar(select(ApprovalState).where(ApprovalState.approval_id == row.id).with_for_update())
    return order, row, state


async def presentation(session, order, row, state, config):
    result = await service.evaluate(session, order, row, state, config=config)
    from app.execution.models import ExecutionRun
    execution = await session.scalar(select(ExecutionRun).where(ExecutionRun.approval_id == row.id))
    if execution and execution.status not in {"QUEUED","PRECHECK","SUBMITTING"}:
        result = {**result,"effective_state":"CONSUMED","binding_valid":False,
                  "invalid_reasons":["execution_started"],"execution_id":str(execution.id)}
    actions = []
    actor = service.identity(config)
    if result["binding_valid"]:
        for action in (["approve","reject","withdraw"] if state.state == "PENDING" else ["revoke"]):
            try:
                service.authorize(actor, row.binding, action, row.requester)
                actions.append(action)
            except HTTPException:
                pass
    events = (await session.scalars(select(ApprovalEvent).where(ApprovalEvent.approval_id == row.id)
        .order_by(ApprovalEvent.sequence))).all()
    reports = (await session.scalars(select(ValidationReport).where(ValidationReport.validation_id == row.validation_id)
        .order_by(ValidationReport.attempt))).all()
    return {"id":str(row.id), "binding":row.binding, "binding_hash":row.binding_hash,
        "requester":{k:v for k,v in row.requester.items() if k != "credential_version"},
        "reason":row.reason,"expires_at":utc(row.expires_at),"created_at":utc(row.created_at),
        "reports":[{"id":str(r.id),"stage":r.stage,"attempt":r.attempt,"outcome":r.outcome,"payload":r.payload} for r in reports],
        "allowed_actions":actions, **result, "events":[{"action":e.action,"actor_id":e.actor["id"],
            "reason":e.reason,"created_at":utc(e.created_at)} for e in events]}


@router.get("/{order_id}/approvals")
async def approvals(order_id: UUID, request: Request, page: int = Query(1, ge=1),
                    page_size: int = Query(20, ge=1, le=100), session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            order = await WorkOrderService(session).get_work_order(order_id)
            rows = (await session.scalars(select(ApprovalRequest).where(ApprovalRequest.work_order_id == order_id)
                .order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id.desc())
                .offset((page-1)*page_size).limit(page_size))).all()
            items = [await presentation(session, order, row, await session.get(ApprovalState,row.id), request.app.state.security) for row in rows]
            candidates = []
            if order.status.value == "DRY_RUN_PASSED" and "operator" in request.state.principal.roles:
                from app.approvals.binding import report_pair
                from app.approvals.policy import load_policy
                from app.validation.service import check_binding
                validation = await session.scalar(select(ValidationRequest).where(ValidationRequest.work_order_id == order.id,
                    ValidationRequest.status == "PASSED"))
                try:
                    if validation and await check_binding(session,order,validation,await WorkOrderService(session)._database_now()):
                        sandbox,dry = await report_pair(session,validation)
                        candidates.append({"validation_id":str(validation.id),"plan_version":validation.binding["plan_version"],
                            "plan_hash":validation.binding["plan_hash"],"sandbox_report_id":str(sandbox.id),"dry_run_report_id":str(dry.id),
                            "binding":validation.binding,"expires_at":utc(validation.expires_at),
                            "allow_compensation": (load_policy().allow_restore_replicas and validation.binding["operation_binding"]["operation_id"] == "deployment.scale_up")
                                or (load_policy().allow_restore_resources and validation.binding["operation_binding"]["operation_id"] == "deployment.resources"),
                            "compensation_kind": "restore_pre_execution_resources" if validation.binding["operation_binding"]["operation_id"] == "deployment.resources" else "restore_pre_execution_replicas"})
                except (ValueError,WorkOrderStateError,KeyError):
                    pass
            return {"items":items, "control_revision":order.control_revision, "work_order_status":order.status,
                "request_candidates":candidates,
                "server_time":await WorkOrderService(session)._database_now(), "execution_enabled":False}
    except WorkOrderNotFoundError:
        raise HTTPException(404, "Work order not found") from None


@router.post("/{order_id}/validations/{validation_id}/approvals", status_code=201)
async def submit(order_id: UUID, validation_id: UUID, payload: Submit, request: Request,
                 session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            order = await WorkOrderService(session)._get_work_order_for_update(order_id)
            validation = await session.scalar(select(ValidationRequest).where(ValidationRequest.id == validation_id,
                ValidationRequest.work_order_id == order_id).with_for_update())
            if not validation:
                raise HTTPException(404,"Validation not found")
            row = await service.submit(session, order, validation, payload, service.identity(request.app.state.security))
            return await presentation(session, order, row, await session.get(ApprovalState,row.id), request.app.state.security)
    except WorkOrderNotFoundError:
        raise HTTPException(404,"Work order not found") from None
    except (WorkOrderStateError, IntegrityError, ValueError, KeyError) as error:
        raise HTTPException(409, str(error) if isinstance(error,WorkOrderStateError) else "Approval input changed or is invalid") from None


@router.post("/{order_id}/approvals/{approval_id}/{action}")
async def decide(order_id: UUID, approval_id: UUID, action: str, payload: Decision, request: Request,
                 session: AsyncSession = Depends(get_session)):
    if action not in {"approve","reject","withdraw","revoke"}:
        raise HTTPException(404,"Approval action not found")
    actor = service.identity(request.app.state.security)
    try:
        async with session.begin():
            order, row, state = await locked(session,order_id,approval_id)
            error = await service.decision(session,order,row,state,action,payload,actor,config=request.app.state.security)
            binding = row.binding
        if error == "observation_required":
            observer = getattr(request.app.state,"approval_observer",None) or TargetObserver()
            observation = await observer.observe(binding)  # no transaction held during MCP
            async with session.begin():
                order, row, state = await locked(session,order_id,approval_id)
                error = await service.decision(session,order,row,state,action,payload,actor,
                    config=request.app.state.security,observation=observation)
        if error:
            raise HTTPException(409,error)
        async with session.begin():
            order, row, state = await locked(session,order_id,approval_id)
            return await presentation(session,order,row,state,request.app.state.security)
    except ObservationUnavailable:
        raise HTTPException(503,"target_observation_unavailable") from None
    except WorkOrderNotFoundError:
        raise HTTPException(404,"Work order not found") from None
    except (WorkOrderStateError,IntegrityError,ValueError,KeyError) as error:
        raise HTTPException(409,str(error) if isinstance(error,WorkOrderStateError) else "Approval changed; refresh first") from None
