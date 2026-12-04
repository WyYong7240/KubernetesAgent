from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from sqlalchemy import select

from app.agent_gateway.contracts import canonical_hash
from app.audit.service import append_audit_event
from app.db.models import AgentAnalysisRequest, CommandPlan, FaultContext, ValidationRequest, ValidationReport
from app.models.enums import AnalysisRequestStatus, AuditEventType, AutomationMode, WorkOrderStatus
from app.policy.schemas import CommandPlanDraft, CommandSpec
from app.operations.policy import load_policy, binding_current
from app.policy.service import target_facts
from app.policy.validator import ScopePolicy, validate_plan
from app.context.config import ContextSettings
from app.validation.config import scope_allowed
from app.work_orders.service import WorkOrderService, WorkOrderStateError

ACTIVE = ("QUEUED", "RUNNING", "WAITING_DRY_RUN", "BLOCKED", "FAILED", "PASSED")
STAGES = {"sandbox": WorkOrderStatus.PLAN_READY, "dry_run": WorkOrderStatus.SANDBOX_PASSED}


def can_retry(row):
    from app.validation.remote import RETRYABLE_ERRORS
    return row.status == "WAITING_DRY_RUN" or (
        row.status in {"BLOCKED", "FAILED"} and row.error_code in RETRYABLE_ERRORS)


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def automatic(order):
    return order.control_mode == "automatic" and order.automation_mode in {AutomationMode.AUTO_VALIDATE, AutomationMode.APPROVAL_REQUIRED}


def audit(session, row, action, **details):
    from app.security.identity import current_principal
    identity = current_principal.get()
    append_audit_event(session, work_order_id=row.work_order_id, event_type=AuditEventType.STATUS_CHANGED,
        actor_type="human" if identity and identity.kind != "service" else "validation",
        actor_id=identity.id if identity else row.actor_id, details={"action": action,
        "validation_id": str(row.id), "plan_id": str(row.plan_id), "stage": row.stage, **details})


async def active_request(session, order_id):
    return await session.scalar(select(ValidationRequest).where(
        ValidationRequest.work_order_id == order_id, ValidationRequest.status.in_(ACTIVE)))


async def assert_no_validation(session, order_id):
    if await active_request(session, order_id):
        raise WorkOrderStateError("Withdraw the selected validation before changing the plan or context.")


async def invalidate(session, order_id, *, code):
    from app.approvals.service import close
    from app.db.models import WorkOrder
    await close(session, await session.get(WorkOrder, order_id), reason=code)
    rows = (await session.scalars(select(ValidationRequest).where(ValidationRequest.work_order_id == order_id,
        ValidationRequest.status.in_(ACTIVE)).with_for_update())).all()
    for row in rows:
        row.status, row.error_code, row.lease_token, row.lease_expires_at = "WITHDRAWN", code, None, None
        audit(session, row, "validation_invalidated", error_code=code)


def current_operation(binding, config, policy):
    try:
        spec = CommandSpec.model_validate(binding["command_spec"])
        return (binding_current(binding.get("operation_binding"), spec, cluster=binding["cluster"], policy=policy)
            and binding["cluster"] == config.cluster_id and config.namespace_allowed(spec.namespace)
            and scope_allowed(binding["cluster"], spec.namespace))
    except (ValueError, KeyError, TypeError):
        return False


async def check_binding(session, order, row, now, *, executing=False, recovery=False):
    plan = await session.get(CommandPlan, row.plan_id)
    latest = await session.scalar(select(FaultContext).where(FaultContext.work_order_id == order.id)
        .order_by(FaultContext.version.desc()).limit(1))
    b = row.binding
    config = ContextSettings.from_environment()
    try:
        policy = load_policy(config)
    except ValueError:
        return False
    return (b["binding_hash"] == canonical_hash({k:v for k,v in b.items() if k != "binding_hash"})
        and current_operation(b, config, policy)
        and utc(row.expires_at) > now and plan is not None and plan.plan_hash == b["plan_hash"]
        and order.analysis_generation == b["analysis_generation"] and order.attempt_count == b["attempt_count"]
        and latest is not None and latest.context_hash == b["context_hash"] and latest.version == b["context_version"]
        and (order.status in ({WorkOrderStatus.DRY_RUN_PASSED, WorkOrderStatus.PENDING_APPROVAL, WorkOrderStatus.EXECUTING} | ({WorkOrderStatus.VERIFYING} if recovery else set()) if executing else {WorkOrderStatus.DRY_RUN_PASSED, WorkOrderStatus.PENDING_APPROVAL})
             if row.status == "PASSED" else order.status == STAGES[row.stage]))


async def submit(session, order, plan_id, *, request_key, version, plan_hash, revision, actor, reason,
                 human=True, settings=None):
    """Caller holds the work-order lock and transaction (also used by auto scheduler)."""
    old = await session.scalar(select(ValidationRequest).where(ValidationRequest.request_key == request_key))
    if old:
        if (old.work_order_id, old.plan_id, old.binding["plan_version"], old.binding["plan_hash"], old.actor_id,
            old.reason, old.binding["submitted_control_revision"]) != (order.id, plan_id, version, plan_hash, actor, reason, revision):
            raise WorkOrderStateError("Request ID is already bound to different validation input.")
        return old
    if order.control_revision != revision:
        raise WorkOrderStateError("Control revision changed; refresh first.")
    if order.status != WorkOrderStatus.PLAN_READY:
        raise WorkOrderStateError("Validation requires PLAN_READY.")
    await assert_no_validation(session, order.id)
    busy = await session.scalar(select(AgentAnalysisRequest.id).where(AgentAnalysisRequest.work_order_id == order.id,
        AgentAnalysisRequest.status.in_([AnalysisRequestStatus.PENDING, AnalysisRequestStatus.SUBMITTED])))
    if busy:
        raise WorkOrderStateError("Wait for the active analysis turn.")
    plan = await session.get(CommandPlan, plan_id)
    if (not plan or plan.work_order_id != order.id or not plan.accepted or plan.intent != "change"
        or plan.version != version or plan.plan_hash != plan_hash or plan.analysis_generation != order.analysis_generation):
        raise WorkOrderStateError("Select a current, statically accepted change candidate.")
    now = await WorkOrderService(session)._database_now()
    config = settings or ContextSettings.from_environment()
    binding = plan.payload["binding"]
    latest = await session.scalar(select(FaultContext).where(FaultContext.work_order_id == order.id)
        .order_by(FaultContext.version.desc()).limit(1))
    if (not latest or latest.version != binding["context_version"] or latest.context_hash != binding["context_hash"]
        or latest.cluster != config.cluster_id or not config.namespace_allowed(latest.namespace)
        or not scope_allowed(latest.cluster, latest.namespace)
        or binding["attempt_count"] != order.attempt_count):
        raise WorkOrderStateError("Plan context is stale or outside the configured scope.")
    facts = target_facts({**latest.payload, "evidence": latest.evidence})
    policy = load_policy(config)
    draft = CommandPlanDraft.model_validate(plan.payload["candidate"])
    if not binding_current(plan.payload.get("operation_binding"), draft.command_spec,
                           cluster=latest.cluster, policy=policy):
        raise WorkOrderStateError("Operation or policy version changed; generate a new candidate.")
    verdict = validate_plan(CommandPlanDraft.model_validate(plan.payload["candidate"]),
        scope=ScopePolicy(frozenset(config.allowed_namespaces), operation_policy=policy,
            cluster_id=config.cluster_id), facts=facts, now=now)
    if not verdict.accepted or verdict.normalized.model_dump(mode="json") != plan.payload["normalized"]:
        raise WorkOrderStateError("Static preflight failed: " + ", ".join(verdict.reasons))
    sealed = {**binding, "plan_id": str(plan.id), "plan_version": version, "plan_hash": plan_hash,
        "submitted_control_revision": revision, "command_spec": plan.payload["normalized"],
        "snapshot": plan.payload["snapshot"], "expected_diff": plan.payload["expected_diff"],
        "policy_version": plan.payload["policy_version"], "capability_version": plan.payload["capability_version"],
        "operation_binding": plan.payload["operation_binding"]}
    from app.validation.operations import dry_run_request
    sealed["dry_run_request"] = dry_run_request(verdict.normalized, sealed["snapshot"]["target"], restart_at=now)
    sealed["binding_hash"] = canonical_hash(sealed)
    row = ValidationRequest(id=uuid4(), request_key=request_key, work_order_id=order.id, plan_id=plan.id,
        binding=sealed, actor_id=actor, reason=reason, status="QUEUED", stage="sandbox", human_requested=human,
        control_revision=revision, start_key=request_key, attempts=0,
        expires_at=min(now + timedelta(minutes=15), utc(facts.collected_at) + timedelta(minutes=15)))
    session.add(row)
    audit(session, row, "validation_submitted", reason=reason)
    await session.flush()
    return row


async def start(session, order, row, *, key, revision, reason):
    if row.start_key == key:
        return row
    if order.control_revision != revision:
        raise WorkOrderStateError("Control revision changed; refresh first.")
    now = await WorkOrderService(session)._database_now()
    if row.status not in {"WAITING_DRY_RUN", "BLOCKED", "FAILED"} or not await check_binding(session, order, row, now):
        raise WorkOrderStateError("This validation cannot be started; withdraw and refresh expired plans.")
    if not can_retry(row):
        raise WorkOrderStateError("Remote results are immutable; withdraw and submit a new validation.")
    if row.stage == "dry_run":
        passed = await session.scalar(select(ValidationReport.id).where(ValidationReport.validation_id == row.id,
            ValidationReport.stage == "sandbox", ValidationReport.outcome == "passed"))
        if not passed:
            raise WorkOrderStateError("Sandbox must pass before cluster dry-run.")
    row.status, row.start_key, row.error_code = "QUEUED", key, None
    row.control_revision, row.human_requested = revision, True
    audit(session, row, "validation_stage_started", reason=reason)
    return row


async def withdraw(session, order, row, *, revision, reason):
    if row.status == "WITHDRAWN":
        return row
    if revision != order.control_revision or row.status not in ACTIVE:
        raise WorkOrderStateError("Validation/control revision changed.")
    if order.status not in {WorkOrderStatus.PLAN_READY, WorkOrderStatus.SANDBOX_PASSED, WorkOrderStatus.DRY_RUN_PASSED, WorkOrderStatus.PENDING_APPROVAL}:
        raise WorkOrderStateError("Cannot withdraw validation in this stage.")
    from app.approvals.service import close
    if await close(session, order, reason="validation_withdrawn"):
        return row
    row.status, row.lease_token, row.lease_expires_at = "WITHDRAWN", None, None
    order.control_revision += 1
    if order.status != WorkOrderStatus.PLAN_READY:
        WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PLAN_READY,
            event_type=AuditEventType.STATUS_CHANGED, actor_type="human", actor_id=row.actor_id,
            details={"action": "validation_withdrawn", "validation_id": str(row.id), "reason": reason})
    audit(session, row, "validation_withdrawn", reason=reason)
    return row


async def view(session, order_id):
    config = ContextSettings.from_environment()
    try:
        policy = load_policy(config)
    except ValueError:
        policy = None
    rows = (await session.scalars(select(ValidationRequest).where(ValidationRequest.work_order_id == order_id)
        .order_by(ValidationRequest.created_at.desc(), ValidationRequest.id.desc()).limit(50))).all()
    reports = (await session.scalars(select(ValidationReport).where(
        ValidationReport.validation_id.in_([r.id for r in rows])).order_by(ValidationReport.attempt))).all() if rows else []
    now = await WorkOrderService(session)._database_now()
    return [{"id": str(r.id), "plan_id": str(r.plan_id), "status": r.status, "stage": r.stage,
        "attempts": r.attempts, "binding": r.binding, "error_code": r.error_code, "can_retry": can_retry(r),
        "expires_at": r.expires_at, "expired": utc(r.expires_at) <= now or policy is None
            or not current_operation(r.binding, config, policy), "created_at": r.created_at,
        "reports": [{"id": str(p.id), "attempt": p.attempt, "stage": p.stage, "outcome": p.outcome,
            "payload": p.payload, "created_at": p.created_at} for p in reports if p.validation_id == r.id]} for r in rows]
