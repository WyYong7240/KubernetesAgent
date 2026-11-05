"""Authenticated, scope-filtered queue gauges; no credentials or target names."""
from fastapi import APIRouter, Depends, Request, HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_session
from app.db.models import WorkOrder, AgentAnalysisRequest, AnalysisRun
from app.execution.models import ExecutionRun
from app.approvals.models import ApprovalState
from app.verification.models import VerificationRun
from app.security.identity import order_scope_condition
from app.work_orders.service import WorkOrderService
from app.validation.service import utc

router=APIRouter(prefix="/api/v1",tags=["operations"])


@router.get("/runtime-metrics")
async def runtime_metrics(request:Request,session:AsyncSession=Depends(get_session)):
    if not set(request.state.principal.roles)&{"operator","admin"}:
        raise HTTPException(403,"Operator metrics permission required")
    async with session.begin():
        now=await WorkOrderService(session)._database_now()
        scope=select(WorkOrder.id).where(order_scope_condition())
        queues={}
        for name,model,state,condition in (
            ("context",WorkOrder,WorkOrder.status,WorkOrder.id.in_(scope)),
            ("analysis_outbox",AgentAnalysisRequest,AgentAnalysisRequest.status,AgentAnalysisRequest.work_order_id.in_(scope)),
            ("agent_runs",AnalysisRun,AnalysisRun.status,AnalysisRun.work_order_id.in_(scope)),
            ("execution",ExecutionRun,ExecutionRun.status,ExecutionRun.work_order_id.in_(scope)),
            ("verification",VerificationRun,VerificationRun.status,VerificationRun.execution_id.in_(
                select(ExecutionRun.id).where(ExecutionRun.work_order_id.in_(scope))))):
            rows=(await session.execute(select(state,func.count(),func.min(model.created_at)).where(condition).group_by(state))).all()
            queues[name]={getattr(status,"value",status):{"count":count,"oldest_age_seconds":max(0,(now-utc(oldest)).total_seconds())}
                          for status,count,oldest in rows}
            if hasattr(model,"lease_expires_at"):
                queues[name+"_expired_leases"]=await session.scalar(select(func.count()).select_from(model)
                    .where(condition,model.lease_expires_at<now))
        queues["approval_pending"]=await session.scalar(select(func.count()).select_from(ApprovalState).where(
            ApprovalState.work_order_id.in_(scope),ApprovalState.state=="PENDING"))
        count,oldest=(await session.execute(select(func.count(),func.min(AgentAnalysisRequest.updated_at)).where(
            AgentAnalysisRequest.work_order_id.in_(scope),AgentAnalysisRequest.result.is_not(None),
            AgentAnalysisRequest.imported_at.is_(None)))).one()
        queues["result_import_pending"]={"count":count,"oldest_age_seconds":max(0,(now-utc(oldest)).total_seconds()) if oldest else 0}
        return {"observed_at":now,"gauges":queues,"source":"control-plane PostgreSQL"}
