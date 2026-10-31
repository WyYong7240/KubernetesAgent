from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_session
from app.api.approvals import locked as approval_locked
from app.approvals.service import identity, evaluate
from app.approvals.models import ApprovalRequest, ApprovalState
from app.execution.models import ExecutionRun, ExecutionEvent
from app.execution.config import ExecutionSettings
from app.execution.service import start
from app.work_orders.service import WorkOrderService, WorkOrderNotFoundError, WorkOrderStateError

router = APIRouter(prefix="/api/v1/work-orders", tags=["execution"])


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    control_revision: int = Field(ge=1)
    approval_binding_hash: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


@router.get("/{order_id}/executions")
async def executions(order_id: UUID, request: Request, session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            order = await WorkOrderService(session).get_work_order(order_id)
            rows = (await session.scalars(select(ExecutionRun).where(ExecutionRun.work_order_id == order_id)
                .order_by(ExecutionRun.created_at.desc()).limit(50))).all()
            items = []
            for row in rows:
                events = (await session.scalars(select(ExecutionEvent).where(ExecutionEvent.execution_id == row.id)
                    .order_by(ExecutionEvent.sequence))).all()
                items.append({"id":str(row.id), "approval_id":str(row.approval_id), "status":row.status,
                    "error_code":row.error_code, "target":f"{row.cluster}/{row.namespace}/{row.target_name}",
                    "target_uid":row.target_uid, "created_at":row.created_at,
                    "events":[{"action":e.action,"payload":e.payload,"created_at":e.created_at} for e in events]})
            candidates = []
            config = ExecutionSettings.from_environment()
            stop_reason = "隔离测试执行开关关闭" if not config.enabled else "尚无有效的人类批准，或目标不在显式执行范围"
            if rows:
                stop_reason = "本审批已生成执行记录，不能重复执行；处理进度见下方时间线"
            approvals = (await session.scalars(select(ApprovalRequest).where(ApprovalRequest.work_order_id == order_id))).all()
            if "operator" in request.state.principal.roles and not request.state.principal.development:
                for approval in approvals:
                    if any(r.approval_id == approval.id for r in rows) or not config.permits(approval.binding):
                        continue
                    result = await evaluate(session, order, approval, await session.get(ApprovalState,approval.id), config=request.app.state.security)
                    if result["binding_valid"] and result["effective_state"] == "APPROVED":
                        candidates.append({"approval_id":str(approval.id),"approval_binding_hash":approval.binding_hash})
            return {"items":items,"start_candidates":candidates,"control_revision":order.control_revision,
                    "enabled":config.enabled,"stop_reason":None if candidates else stop_reason}
    except WorkOrderNotFoundError:
        raise HTTPException(404,"Work order not found") from None


@router.post("/{order_id}/approvals/{approval_id}/execute", status_code=201)
async def execute(order_id: UUID, approval_id: UUID, payload: Start, request: Request,
                  session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            order, approval, state = await approval_locked(session, order_id, approval_id)
            run = await start(session,order,approval,state,payload,identity(request.app.state.security),security=request.app.state.security)
            return {"id":str(run.id),"status":run.status}
    except WorkOrderNotFoundError:
        raise HTTPException(404,"Work order not found") from None
    except (WorkOrderStateError, IntegrityError) as error:
        raise HTTPException(409,str(error) if isinstance(error,WorkOrderStateError) else "execution_conflict") from None
