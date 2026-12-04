from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.approvals.service import identity, authorize
from app.db.session import get_session
from app.rollouts.models import Rollout, RolloutMember
from app.rollouts import service
from app.work_orders.service import WorkOrderNotFoundError, WorkOrderStateError

router = APIRouter(prefix="/api/v1/work-orders", tags=["rollouts"])


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    order_ids: list[UUID] = Field(min_length=1, max_length=50)
    batch_size: StrictInt = Field(default=1, ge=1, le=10)
    max_concurrent: StrictInt = Field(default=1, ge=1, le=10)
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")

    @model_validator(mode="after")
    def limits(self):
        if len(set(self.order_ids)) != len(self.order_ids) or self.max_concurrent > self.batch_size:
            raise ValueError("Use distinct orders and concurrency no greater than batch size")
        return self


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    action: Literal["pause", "resume"]
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


async def accessible(session, order_id, principal, *, lock=False):
    member = await session.get(RolloutMember, order_id)
    if not member:
        return None
    statement = select(Rollout).where(Rollout.id == member.rollout_id)
    rollout = await session.scalar(statement)
    # A campaign is visible/controllable only when every member is within the caller's scope.
    if any(not principal.permits_scope(target) for target in rollout.binding["members"]):
        raise HTTPException(404, "Rollout not found")
    from app.db.models import WorkOrder
    from app.security.identity import order_scope_condition
    ids = {UUID(target["order_id"]) for target in rollout.binding["members"]}
    visible = set((await session.scalars(select(WorkOrder.id).where(WorkOrder.id.in_(ids), order_scope_condition()))).all())
    if visible != ids:
        raise HTTPException(404, "Rollout not found")
    if lock:
        from app.work_orders.service import WorkOrderService
        for target in sorted(rollout.binding["members"], key=lambda item: item["order_id"]):
            await WorkOrderService(session)._get_work_order_for_update(UUID(target["order_id"]))
        rollout = await session.scalar(statement.with_for_update().execution_options(populate_existing=True))
    return rollout


@router.get("/{order_id}/rollout")
async def get_rollout(order_id: UUID, request: Request, session: AsyncSession = Depends(get_session)):
    async with session.begin():
        rollout = await accessible(session, order_id, request.state.principal)
        return {"rollout": await service.view(session, rollout) if rollout else None}


@router.post("/{order_id}/rollout", status_code=201)
async def create_rollout(order_id: UUID, payload: Create, request: Request, session: AsyncSession = Depends(get_session)):
    if order_id not in payload.order_ids:
        raise HTTPException(422, "Current order must be a member")
    try:
        async with session.begin():
            rollout = await service.create(session, payload, identity(request.app.state.security), security=request.app.state.security)
            return await service.view(session, rollout)
    except WorkOrderNotFoundError:
        raise HTTPException(404, "Work order not found") from None
    except (WorkOrderStateError, IntegrityError) as error:
        raise HTTPException(409, str(error) if isinstance(error, WorkOrderStateError) else "rollout_conflict") from None


@router.post("/{order_id}/rollout/control")
async def control_rollout(order_id: UUID, payload: Control, request: Request, session: AsyncSession = Depends(get_session)):
    try:
        async with session.begin():
            rollout = await accessible(session, order_id, request.state.principal, lock=True)
            if not rollout:
                raise HTTPException(404, "Rollout not found")
            actor = identity(request.app.state.security)
            for target in rollout.binding["members"]:
                authorize(actor, {"cluster": target["cluster"], "command_spec": {"namespace": target["namespace"]}}, "submit")
            await service.control(session, rollout, payload, actor)
            return await service.view(session, rollout)
    except WorkOrderStateError as error:
        raise HTTPException(409, str(error)) from None
