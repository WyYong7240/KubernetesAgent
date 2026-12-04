from datetime import UTC, datetime
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.models import FaultContext
from app.db.session import get_session
from app.operations.resource_advice import recommend
from app.work_orders.service import WorkOrderService, WorkOrderNotFoundError

router = APIRouter(prefix="/api/v1/work-orders", tags=["resource-advice"])


@router.get("/{order_id}/resource-advice")
async def resource_advice(order_id: UUID, session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            await WorkOrderService(session).get_work_order(order_id)
            context = await session.scalar(select(FaultContext).where(FaultContext.work_order_id == order_id)
                .order_by(FaultContext.version.desc()).limit(1))
            result = recommend(context.payload if context else {}, now=datetime.now(UTC))
            result["context"] = {"id": str(context.id), "version": context.version,
                "hash": context.context_hash, "collected_at": context.collected_at} if context else None
            return result
    except WorkOrderNotFoundError:
        raise HTTPException(404, "Work order not found") from None


@router.get("/{order_id}/verified-revisions")
async def revisions(order_id: UUID, session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            await WorkOrderService(session).get_work_order(order_id)
            context = await session.scalar(select(FaultContext).where(FaultContext.work_order_id == order_id)
                .order_by(FaultContext.version.desc()).limit(1))
            if not context or context.workload_kind != "Deployment" or not context.workload_uid:
                return {"items": [], "reason": "deployment_context_required"}
            from app.operations.revisions import verified_revisions
            items = await verified_revisions(session, cluster=context.cluster, namespace=context.namespace,
                name=context.workload_name, uid=context.workload_uid)
            return {"items": items, "reason": None if items else "no_verified_revision",
                    "notice": "仅显示本系统持续健康验证通过且镜像固定 digest 的历史版本。选择回退仍需刷新上下文、生成计划和人工审批。"}
    except WorkOrderNotFoundError:
        raise HTTPException(404, "Work order not found") from None
