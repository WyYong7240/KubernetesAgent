from uuid import UUID, uuid4
from copy import deepcopy
from sqlalchemy import select
from app.agent_gateway.contracts import canonical_hash
from app.approvals import service as approvals
from app.approvals.models import ApprovalRequest, ApprovalState
from app.db.models import WorkOrder
from app.execution.config import ExecutionSettings
from app.execution.models import ExecutionRun, ExecutionEvent
from app.models.enums import WorkOrderStatus, AuditEventType
from app.audit.service import append_audit_event
from app.work_orders.service import WorkOrderService, WorkOrderStateError


async def locked(session, execution_id):
    # Always WorkOrder -> ExecutionRun -> validation/approval, matching cancellation.
    order_id = await session.scalar(select(ExecutionRun.work_order_id).where(ExecutionRun.id == execution_id))
    if order_id is None:
        raise WorkOrderStateError("execution_not_found")
    order = await session.scalar(select(WorkOrder).where(WorkOrder.id == order_id).with_for_update())
    run = await session.scalar(select(ExecutionRun).where(ExecutionRun.id == execution_id).with_for_update())
    return order, run


async def record(session, order, run, action, *, actor=None, **payload):
    run.sequence += 1
    session.add(ExecutionEvent(execution_id=run.id, sequence=run.sequence, action=action, payload=payload))
    append_audit_event(session, work_order_id=order.id, event_type=AuditEventType.STATUS_CHANGED,
        actor_type=actor["kind"] if actor else "execution", actor_id=actor["id"] if actor else "controlled-executor", details={"action":"execution_" + action.lower(),
        "execution_id":str(run.id), "approval_id":str(run.approval_id), **payload})
    await session.flush()


def transition(session, order, status, reason):
    WorkOrderService(session)._transition_in_transaction(order, status, event_type=AuditEventType.STATUS_CHANGED,
        actor_type="execution", actor_id="controlled-executor", details={"action":"execution", "reason":reason})


async def start(session, order, approval, state, payload, actor, *, settings=None, security=None, automatic=False):
    if automatic:
        if actor["kind"] != "system" or order.control_mode != "automatic" or order.automation_mode.value != "approval_required":
            raise WorkOrderStateError("automatic_execution_not_authorized")
    else:
        approvals.authorize(actor, approval.binding, "submit")
    if actor.get("development"):
        raise WorkOrderStateError("trusted_execution_identity_required")
    digest = canonical_hash({"order":str(order.id), "approval":str(approval.id), "actor":actor,
                             "payload":payload.model_dump(mode="json")})
    old = await session.scalar(select(ExecutionRun).where(ExecutionRun.request_key == payload.request_id))
    if old:
        if old.input_hash != digest:
            raise WorkOrderStateError("idempotency_conflict")
        return old
    if order.status != WorkOrderStatus.PENDING_APPROVAL or await session.scalar(
        select(ExecutionRun.id).where(ExecutionRun.approval_id == approval.id)):
        raise WorkOrderStateError("execution_already_started_or_stage_changed")
    config = settings or ExecutionSettings.from_environment()
    if not config.permits(approval.binding):
        raise WorkOrderStateError("execution_scope_disabled")
    result = await approvals.evaluate(session, order, approval, state, config=security)
    if (result["effective_state"] != "APPROVED" or not result["binding_valid"]
        or payload.control_revision != order.control_revision or payload.approval_binding_hash != approval.binding_hash):
        raise WorkOrderStateError("execution_authorization_changed")
    from app.rollouts.service import gate
    rollout_member = await gate(session, order, approval)
    b = approval.binding["validation_binding"]
    request = deepcopy(b["dry_run_request"])
    request["query"] = {"fieldValidation":"Strict"}
    sealed = {"approval_binding":approval.binding, "approval_hash":approval.binding_hash,
              "control_revision":order.control_revision, "actor":actor, "reason":payload.reason,
              "request":request, "settings_scope":[config.cluster,list(config.namespaces),list(config.targets)]}
    run = ExecutionRun(id=uuid4(), request_key=payload.request_id, work_order_id=order.id, approval_id=approval.id,
        binding=sealed, input_hash=digest, cluster=b["cluster"], namespace=b["command_spec"]["namespace"],
        target_name=b["command_spec"]["resource_name"], target_uid=b["snapshot"]["target"]["uid"],
        status="QUEUED", active=True, generation=0, sequence=0)
    session.add(run)
    await session.flush()  # Persist parent before append-only events (also enforces target mutex).
    if rollout_member:
        rollout_member.execution_id = run.id
    transition(session, order, WorkOrderStatus.EXECUTING, "execution_queued")
    await record(session, order, run, "QUEUED", actor=actor, actor_id=actor["id"], reason=payload.reason)
    return run


async def eligible(session, order, run, *, settings=None):
    config = settings or ExecutionSettings.from_environment()
    approval = await session.get(ApprovalRequest, run.approval_id)
    state = await session.get(ApprovalState, run.approval_id)
    if (not config.permits(run.binding["approval_binding"]) or order.status != WorkOrderStatus.EXECUTING
        or order.control_revision != run.binding["control_revision"] or not approval or not state
        or canonical_hash(approval.binding) != run.binding["approval_hash"]
        or approval.binding != run.binding["approval_binding"]):
        return False
    result = await approvals.evaluate(session, order, approval, state, execution=run)
    return result["binding_valid"] and result["effective_state"] == "APPROVED"


async def finish(session, order, run, status, *, error=None, evidence=None):
    run.status, run.error_code = status, error
    run.lease_token, run.lease_expires_at = None, None
    run.active = status not in {"REJECTED", "CANCELED"}
    await record(session, order, run, status, error_code=error, evidence=evidence or {})
    if order.status == WorkOrderStatus.CANCEL_REQUESTED:
        target = WorkOrderStatus.CANCELED if status in {"REJECTED", "CANCELED"} else WorkOrderStatus.ESCALATED
    else:
        target = WorkOrderStatus.VERIFYING if status == "APPLIED" else WorkOrderStatus.ESCALATED
    transition(session, order, target, error or status.lower())
