from uuid import UUID, uuid4
from sqlalchemy import select
from app.agent_gateway.contracts import canonical_hash
from app.approvals import service as approvals
from app.approvals.models import ApprovalRequest, ApprovalState
from app.audit.service import append_audit_event
from app.db.models import WorkOrder
from app.execution.config import ExecutionSettings
from app.execution.models import ExecutionRun
from app.models.enums import AuditEventType, WorkOrderStatus
from app.rollouts.models import Rollout, RolloutMember
from app.verification.models import VerificationRun
from app.work_orders.service import WorkOrderService, WorkOrderStateError


def audit(session, order_id, rollout, actor, action, reason):
    append_audit_event(session, work_order_id=order_id, event_type=AuditEventType.STATUS_CHANGED,
        actor_type=actor["kind"], actor_id=actor["id"], details={"action": "rollout_" + action,
            "rollout_id": str(rollout.id), "revision": rollout.revision, "reason": reason})


async def create(session, payload, actor, *, settings=None, security=None):
    if actor.get("development") or actor["kind"] != "human":
        raise WorkOrderStateError("trusted_rollout_identity_required")
    fingerprint = canonical_hash({"payload": payload.model_dump(mode="json"), "actor": actor})
    # Same order-lock ordering as execution. Lock every member before creating its membership.
    orders = {}
    for order_id in sorted(payload.order_ids, key=str):
        orders[order_id] = await WorkOrderService(session)._get_work_order_for_update(order_id)
    old = await session.scalar(select(Rollout).where(Rollout.request_key == payload.request_id))
    if old:
        if old.input_hash != fingerprint:
            raise WorkOrderStateError("idempotency_conflict")
        return old
    config = settings or ExecutionSettings.from_environment()
    targets, members = set(), []
    for order_id in payload.order_ids:
        order = orders[order_id]
        if await session.get(RolloutMember, order_id) or await session.scalar(
            select(ExecutionRun.id).where(ExecutionRun.work_order_id == order_id)):
            raise WorkOrderStateError("rollout_member_already_assigned_or_executed")
        if order.status != WorkOrderStatus.PENDING_APPROVAL:
            raise WorkOrderStateError("rollout_requires_approved_plans")
        state = await session.scalar(select(ApprovalState).where(
            ApprovalState.work_order_id == order_id, ApprovalState.closed_at.is_(None)))
        approval = await session.get(ApprovalRequest, state.approval_id) if state else None
        if not approval:
            raise WorkOrderStateError("rollout_requires_approved_plans")
        approvals.authorize(actor, approval.binding, "submit")
        result = await approvals.evaluate(session, order, approval, state, config=security)
        if not result["binding_valid"] or result["effective_state"] != "APPROVED" or not config.permits(approval.binding):
            raise WorkOrderStateError("rollout_member_authorization_invalid")
        b = approval.binding["validation_binding"]
        target = (b["cluster"], b["command_spec"]["namespace"], b["command_spec"]["resource_name"])
        if target in targets:
            raise WorkOrderStateError("rollout_requires_distinct_services")
        targets.add(target)
        members.append({"order_id": str(order_id), "cluster": target[0], "namespace": target[1],
            "name": target[2], "uid": b["snapshot"]["target"]["uid"]})
    rollout = Rollout(id=uuid4(), request_key=payload.request_id, input_hash=fingerprint,
        binding={"members": members, "batch_size": payload.batch_size, "max_concurrent": payload.max_concurrent,
            "actor": actor, "reason": payload.reason}, status="RUNNING", revision=1)
    session.add(rollout)
    await session.flush()
    for position, order_id in enumerate(payload.order_ids):
        session.add(RolloutMember(work_order_id=order_id, rollout_id=rollout.id, position=position))
        audit(session, order_id, rollout, actor, "created", payload.reason)
    await session.flush()
    return rollout


async def snapshot(session, rollout):
    rows = (await session.execute(select(RolloutMember, WorkOrder, ExecutionRun, VerificationRun)
        .join(WorkOrder, WorkOrder.id == RolloutMember.work_order_id)
        .outerjoin(ExecutionRun, ExecutionRun.id == RolloutMember.execution_id)
        .outerjoin(VerificationRun, VerificationRun.execution_id == ExecutionRun.id)
        .where(RolloutMember.rollout_id == rollout.id).order_by(RolloutMember.position))).all()
    items = []
    for member, order, run, health in rows:
        healthy = bool(run and not run.active and run.status == "APPLIED"
            and order.status == WorkOrderStatus.RESOLVED and health and health.status == "COMPLETE"
            and health.result.get("business_health") == "healthy")
        failed = bool(order.status in {WorkOrderStatus.CANCELED, WorkOrderStatus.CANCEL_REQUESTED,
            WorkOrderStatus.FAILED, WorkOrderStatus.ESCALATED, WorkOrderStatus.ROLLED_BACK}
            or run and run.status in {"UNKNOWN", "REJECTED", "CANCELED", "ESCALATED"}
            or health and health.status in {"COMPENSATING", "SUBMITTING", "ROLLBACK_OBSERVING", "ESCALATED"})
        # Changing an assigned order to another target cannot escape its original campaign scope.
        items.append({"order_id": str(order.id), "position": member.position,
            "batch": member.position // rollout.binding["batch_size"],
            "execution_id": str(run.id) if run else None, "order_status": order.status.value,
            "healthy": healthy, "failed": failed})
    return items


async def gate(session, order, approval):
    """Caller holds order lock. Campaign lock serializes slot reservations across Workers/APIs."""
    member = await session.get(RolloutMember, order.id)
    if not member:
        return None
    if member.execution_id is not None:
        raise WorkOrderStateError("rollout_member_already_started")
    rollout = await session.scalar(select(Rollout).where(Rollout.id == member.rollout_id).with_for_update())
    items = await snapshot(session, rollout)
    if rollout.status != "RUNNING":
        raise WorkOrderStateError("rollout_paused_or_complete")
    if any(item["failed"] for item in items):
        raise WorkOrderStateError("rollout_member_failed_manual_review_required")
    expected = rollout.binding["members"][member.position]
    b = approval.binding["validation_binding"]
    actual = (b["cluster"], b["command_spec"]["namespace"], b["command_spec"]["resource_name"], b["snapshot"]["target"]["uid"])
    if actual != tuple(expected[key] for key in ("cluster", "namespace", "name", "uid")):
        raise WorkOrderStateError("rollout_target_changed")
    batch = member.position // rollout.binding["batch_size"]
    if any(not item["healthy"] for item in items if item["batch"] < batch):
        raise WorkOrderStateError("rollout_previous_batch_not_healthy")
    in_flight = sum(bool(item["execution_id"]) and not item["healthy"] for item in items)
    if in_flight >= rollout.binding["max_concurrent"]:
        raise WorkOrderStateError("rollout_concurrency_limit")
    return member


async def view(session, rollout):
    items = await snapshot(session, rollout)
    # Derived completion/failure persists in member execution and health ledgers, even after restart.
    status = "COMPLETE" if items and all(i["healthy"] for i in items) else (
        "BLOCKED" if any(i["failed"] for i in items) else rollout.status)
    return {"id": str(rollout.id), "status": status, "revision": rollout.revision,
        "batch_size": rollout.binding["batch_size"], "max_concurrent": rollout.binding["max_concurrent"],
        "targets": rollout.binding["members"], "items": items, "created_at": rollout.created_at}


async def control(session, rollout, payload, actor):
    if actor.get("development") or actor["kind"] != "human":
        raise WorkOrderStateError("trusted_rollout_identity_required")
    if rollout.revision != payload.revision:
        raise WorkOrderStateError("rollout_revision_changed")
    items = await snapshot(session, rollout)
    if all(item["healthy"] for item in items) or payload.action == "resume" and any(i["failed"] for i in items):
        raise WorkOrderStateError("rollout_complete_or_failed")
    rollout.status = "PAUSED" if payload.action == "pause" else "RUNNING"
    rollout.revision += 1
    for item in items:
        audit(session, UUID(item["order_id"]), rollout, actor, payload.action, payload.reason)
