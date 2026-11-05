from datetime import datetime, UTC
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import select

from app.agent_gateway.contracts import canonical_hash
from app.approvals.models import ApprovalRequest, ApprovalEvent, ApprovalState
from app.approvals.policy import load_policy
from app.approvals.binding import seal, report_pair, report_hash
from app.db.models import ValidationRequest, CommandPlan
from app.models.enums import WorkOrderStatus, AuditEventType
from app.security.auth import credential_version
from app.security.config import SecuritySettings
from app.security.identity import current_principal
from app.audit.service import append_audit_event
from app.policy.service import stored_plan_hash
from app.validation.service import check_binding, utc
from app.work_orders.service import WorkOrderService, WorkOrderStateError

OPEN = {"PENDING", "APPROVED"}
SYSTEM = {"id":"approval-reconciler", "kind":"system", "development":False}


def identity(config=None):
    principal = current_principal.get()
    if principal is None or principal.kind != "human":
        raise HTTPException(403, "Human identity required")
    return {"id":principal.id, "kind":"human", "roles":list(principal.roles), "cluster":principal.cluster,
        "namespaces":list(principal.namespaces), "development":principal.development,
        "credential_version":credential_version(config or SecuritySettings.from_environment())}


def authorize(actor, binding, action, requester=None):
    b = binding.get("validation_binding", binding)
    roles = actor.get("roles", [])
    permitted = ("approver" in roles if action in {"approve", "reject"} else
        ("approver" in roles or ("operator" in roles and actor["id"] == (requester or {}).get("id")))
        if action == "revoke" else "operator" in roles)
    if (actor["kind"] != "human" or not permitted or (not actor["development"] and
        (actor["cluster"] != b["cluster"] or b["command_spec"]["namespace"] not in actor["namespaces"]))):
        raise HTTPException(403, "Approval role or target scope is not authorized")


def input_hash(action, order_id, target_id, payload, actor):
    return canonical_hash({"action":action, "order_id":str(order_id), "target_id":str(target_id),
        "payload":payload.model_dump(mode="json"), "actor":actor})


async def event(session, order, request, state, action, actor, reason, *, key=None, digest=None, observation=None):
    previous = state.state if state.last_sequence else "NONE"
    effective = "PENDING" if action == "REQUESTED" else action
    state.last_sequence += 1
    state.state = effective
    order.control_revision += 1
    if effective not in OPEN:
        state.closed_at = await WorkOrderService(session)._database_now()
    session.add(ApprovalEvent(id=uuid4(), approval_id=request.id, sequence=state.last_sequence,
        request_key=key or uuid4(), action=action, actor=actor, reason=reason,
        input_hash=digest or canonical_hash({"action":action,"reason":reason}), previous_state=previous,
        effective_state=effective, resulting_control_revision=order.control_revision, observation=observation or {}))
    append_audit_event(session, work_order_id=order.id, event_type=AuditEventType.STATUS_CHANGED,
        actor_type=actor["kind"], actor_id=actor["id"], details={"action":"approval_"+action.lower(),
            "approval_id":str(request.id), "binding_hash":request.binding_hash, "reason":reason})
    await session.flush()


async def close(session, order, *, reason, action="INVALIDATED", actor=None, key=None, digest=None, request=None):
    # Caller holds WorkOrder then ValidationRequest locks. Re-entrant under the same transaction.
    validation = await session.scalar(select(ValidationRequest).where(ValidationRequest.work_order_id == order.id,
        ValidationRequest.status.notin_(["WITHDRAWN", "EXPIRED"])).with_for_update())
    state = await session.scalar(select(ApprovalState).where(ApprovalState.work_order_id == order.id,
        ApprovalState.closed_at.is_(None)).with_for_update())
    if not state:
        return False
    request = request or await session.get(ApprovalRequest, state.approval_id)
    await event(session, order, request, state, action, actor or SYSTEM, reason, key=key, digest=digest)
    if validation:
        validation.status = "EXPIRED" if action == "EXPIRED" else "WITHDRAWN"
        validation.error_code, validation.lease_token, validation.lease_expires_at = reason, None, None
    if order.status == WorkOrderStatus.PENDING_APPROVAL:
        WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PLAN_READY,
            event_type=AuditEventType.STATUS_CHANGED, actor_type=(actor or SYSTEM)["kind"],
            actor_id=(actor or SYSTEM)["id"], details={"action":"approval_closed", "reason":reason})
    return True


async def evaluate(session, order, request, state, *, config=None, execution=None, recovery=False):
    if execution is None and order.status == WorkOrderStatus.EXECUTING:
        from app.execution.models import ExecutionRun
        execution = await session.scalar(select(ExecutionRun).where(ExecutionRun.approval_id == request.id,
            ExecutionRun.status.in_(["QUEUED", "PRECHECK", "SUBMITTING"])))
    now = await WorkOrderService(session)._database_now()
    events = (await session.scalars(select(ApprovalEvent).where(ApprovalEvent.approval_id == request.id)
        .order_by(ApprovalEvent.sequence))).all()
    reason = None
    previous = "NONE"
    for index, item in enumerate(events, 1):
        allowed = {"NONE":{"REQUESTED"}, "PENDING":{"APPROVED","REJECTED","WITHDRAWN","EXPIRED","INVALIDATED"},
            "APPROVED":{"REVOKED","EXPIRED","INVALIDATED"}}.get(previous, set())
        if item.sequence != index or item.previous_state != previous or item.action not in allowed or item.effective_state != ("PENDING" if item.action == "REQUESTED" else item.action):
            reason = "history_inconsistent"
        previous = item.effective_state
    if not events or state.last_sequence != len(events) or state.state != previous:
        reason = "history_inconsistent"
    if reason:
        return {"effective_state":"INVALIDATED", "binding_valid":False, "invalid_reasons":[reason], "execution_enabled":False}
    if state.state not in OPEN:
        return {"effective_state":state.state, "binding_valid":False, "invalid_reasons":[events[-1].reason], "execution_enabled":False}
    try:
        b = request.binding
        row = await session.get(ValidationRequest, request.validation_id)
        plan = await session.get(CommandPlan, request.plan_id)
        if canonical_hash(b) != request.binding_hash:
            reason = "binding_changed"
        elif utc(request.expires_at) <= now:
            reason = "report_expired"
        elif order.status != WorkOrderStatus.PENDING_APPROVAL and not (execution and (
            order.status == WorkOrderStatus.EXECUTING or recovery and order.status == WorkOrderStatus.VERIFYING)):
            reason = "canceled" if order.status == WorkOrderStatus.CANCELED else "binding_changed"
        elif order.control_revision != events[-1].resulting_control_revision:
            reason = "control_changed"
        elif load_policy().digest != b["approval_policy_digest"]:
            reason = "policy_changed"
        elif (not row or row.status != "PASSED" or row.binding != b["validation_binding"]
            or not await check_binding(session, order, row, now, executing=execution is not None, recovery=recovery) or not plan or stored_plan_hash(plan) != plan.plan_hash):
            reason = "binding_changed"
        else:
            sandbox, dry = await report_pair(session, row)
            if any(b[name]["id"] != str(report.id) or b[name]["content_hash"] != report_hash(report)
                   for name, report in (("sandbox_report",sandbox),("dry_run_report",dry))):
                reason = "binding_changed"
        if state.state == "APPROVED" and not reason:
            approved = events[-1].actor
            config = config or SecuritySettings.from_environment()
            if (approved.get("development") or approved.get("kind") != "human" or config.mode != "local"
                or approved["id"] != config.user_id or "approver" not in config.roles
                or approved["credential_version"] != credential_version(config)
                or config.cluster != b["validation_binding"]["cluster"]
                or b["validation_binding"]["command_spec"]["namespace"] not in config.namespaces):
                reason = "identity_changed"
    except (ValueError, KeyError, TypeError, AttributeError):
        reason = "binding_changed"
    return {"effective_state":("EXPIRED" if reason == "report_expired" else "INVALIDATED") if reason else state.state,
        "binding_valid":reason is None, "invalid_reasons":[reason] if reason else [], "execution_enabled":False,
        "last_observation":next((e.observation for e in reversed(events) if e.observation), None)}


async def submit(session, order, row, payload, actor):
    authorize(actor, row.binding, "submit") if actor["kind"] == "human" else None
    digest = input_hash("submit", order.id, row.id, payload, actor)
    old = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.request_key == payload.request_id))
    if old:
        if old.input_hash != digest:
            raise WorkOrderStateError("idempotency_conflict")
        return old
    if order.control_revision != payload.control_revision or order.status != WorkOrderStatus.DRY_RUN_PASSED:
        raise WorkOrderStateError("control_or_stage_changed")
    if await session.scalar(select(ApprovalRequest.id).where(ApprovalRequest.validation_id == row.id)):
        raise WorkOrderStateError("validation_already_requested")
    now = await WorkOrderService(session)._database_now()
    b = await seal(session, order, row, payload, load_policy(), now)
    request = ApprovalRequest(id=uuid4(), request_key=payload.request_id, work_order_id=order.id, plan_id=row.plan_id,
        validation_id=row.id, binding=b, binding_hash=canonical_hash(b), requester=actor, reason=payload.reason,
        input_hash=digest, expires_at=datetime.fromisoformat(b["expires_at"]))
    session.add(request)
    await session.flush()
    state = ApprovalState(approval_id=request.id, work_order_id=order.id, state="PENDING", last_sequence=0)
    session.add(state)
    WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PENDING_APPROVAL,
        event_type=AuditEventType.STATUS_CHANGED, actor_type=actor["kind"], actor_id=actor["id"], details={"action":"approval_requested"})
    await event(session, order, request, state, "REQUESTED", actor, payload.reason, key=payload.request_id, digest=digest)
    return request


async def decision(session, order, request, state, action, payload, actor, *, config=None, observation=None):
    authorize(actor, request.binding, action, request.requester)
    digest = input_hash(action, order.id, request.id, payload, actor)
    old = await session.scalar(select(ApprovalEvent).where(ApprovalEvent.request_key == payload.request_id))
    if old:
        if old.input_hash != digest or old.approval_id != request.id:
            raise WorkOrderStateError("idempotency_conflict")
        return None  # historical replay, never reapplies approval
    result = await evaluate(session, order, request, state, config=config)
    if not result["binding_valid"]:
        if state.state in OPEN:
            await close(session, order, reason=result["invalid_reasons"][0], action=result["effective_state"])
        return result["invalid_reasons"][0]
    if order.control_revision != payload.control_revision or request.binding_hash != payload.approval_binding_hash:
        raise WorkOrderStateError("review_changed")
    if state.state != ("APPROVED" if action == "revoke" else "PENDING"):
        raise WorkOrderStateError("decision_already_recorded")
    if action in {"approve", "reject"}:
        b = request.binding["validation_binding"]
        if (payload.plan_version, payload.plan_hash) != (b["plan_version"], b["plan_hash"]):
            raise WorkOrderStateError("review_changed")
    if action == "approve":
        policy = load_policy()
        if policy.require_distinct_approver and (request.requester["kind"] != "human" or request.requester["id"] == actor["id"]):
            raise WorkOrderStateError("distinct_approver_required")
        if observation is None:
            return "observation_required"
        now = datetime.now(UTC)
        age = (now - datetime.fromisoformat(observation["started_at"])).total_seconds()
        if not 0 <= age <= 30:
            return "target_observation_expired"
        target = request.binding["validation_binding"]["snapshot"]["target"]
        if (observation.get("uid"), observation.get("resource_version")) != (target["uid"], target["resource_version"]):
            await close(session, order, reason="target_drift")
            return "target_drift"
        await event(session, order, request, state, "APPROVED", actor, payload.reason,
            key=payload.request_id, digest=digest, observation=observation)
    else:
        await close(session, order, request=request, action={"reject":"REJECTED","withdraw":"WITHDRAWN","revoke":"REVOKED"}[action],
            actor=actor, reason=payload.reason, key=payload.request_id, digest=digest)
    return None
