from datetime import datetime, timedelta
import json
from sqlalchemy import select
from app.agent_gateway.contracts import canonical_hash
from app.db.models import CommandPlan, ValidationReport
from app.policy.service import stored_plan_hash
from app.validation.contracts import StageResult, require_pass_evidence
from app.validation.remote import IDENTITIES, SANDBOX_IMAGE
from app.validation.service import check_binding, utc
from app.work_orders.service import WorkOrderStateError


def report_hash(report):
    return canonical_hash({"validation_id":str(report.validation_id), "attempt":report.attempt,
        "stage":report.stage, "outcome":report.outcome, "payload":report.payload})


async def report_pair(session, row):
    reports = (await session.scalars(select(ValidationReport).where(ValidationReport.validation_id == row.id)
        .order_by(ValidationReport.attempt))).all()
    sandbox = [r for r in reports if r.stage == "sandbox" and r.outcome == "passed"]
    dry = [r for r in reports if r.stage == "dry_run" and r.outcome == "passed"]
    if len(sandbox) != 1 or len(dry) != 1 or not sandbox[0].attempt < dry[0].attempt == row.attempts:
        raise WorkOrderStateError("report_pair_invalid")
    for report in (sandbox[0], dry[0]):
        payload = {k:v for k,v in report.payload.items() if k != "limitations"}
        result = StageResult.model_validate_json(json.dumps(payload,allow_nan=False),strict=True)
        require_pass_evidence(result)
        _, capability, tool = IDENTITIES[report.stage]
        if (result.validation_id != row.id or result.attempt != report.attempt or result.stage != report.stage
            or result.outcome != "passed" or result.binding_hash != row.binding["binding_hash"]
            or result.capability_version != capability or result.tool_version != tool
            or (report.stage == "sandbox" and (result.image_digest != SANDBOX_IMAGE
                or result.evidence.get("cleanup_confirmed") is not True))):
            raise WorkOrderStateError("report_identity_invalid")
    return sandbox[0], dry[0]


async def seal(session, order, row, payload, policy, now):
    if row.status != "PASSED" or not await check_binding(session, order, row, now):
        raise WorkOrderStateError("validation_not_current")
    plan = await session.get(CommandPlan, row.plan_id)
    if (not plan.accepted or plan.intent != "change" or stored_plan_hash(plan) != plan.plan_hash
        or (plan.version, plan.plan_hash) != (payload.plan_version, payload.plan_hash)):
        raise WorkOrderStateError("plan_changed")
    sandbox, dry = await report_pair(session, row)
    if (sandbox.id, dry.id) != (payload.sandbox_report_id, payload.dry_run_report_id):
        raise WorkOrderStateError("report_pair_changed")
    b = row.binding
    for key, source in (("command_spec","normalized"), ("snapshot","snapshot"),
                        ("expected_diff","expected_diff"), ("operation_binding","operation_binding")):
        if b[key] != plan.payload[source]:
            raise WorkOrderStateError("plan_binding_changed")
    expires = min(utc(row.expires_at), utc(payload.expires_at) if payload.expires_at else utc(row.expires_at),
        utc(datetime.fromisoformat(b["snapshot"]["policy_facts"]["collected_at"])) + timedelta(minutes=15))
    if expires <= now:
        raise WorkOrderStateError("report_expired")
    compensation = {"kind":"none"}
    if payload.compensation != "none":
        operation = b["operation_binding"]["operation_id"]
        allowed = ((payload.compensation == "restore_pre_execution_replicas" and policy.allow_restore_replicas and operation == "deployment.scale_up")
                   or (payload.compensation == "restore_pre_execution_resources" and policy.allow_restore_resources and operation == "deployment.resources"))
        if not allowed:
            raise WorkOrderStateError("compensation_not_allowed")
        compensation = {"kind":payload.compensation, "max_attempts":1,
            "expires_at":expires.isoformat()}
        if operation == "deployment.scale_up":
            compensation["baseline_replicas"] = b["snapshot"]["target"]["spec"]["replicas"]
        else:
            from app.operations.templates import baseline_resources
            compensation["baseline_resources"] = baseline_resources(b["snapshot"]["target"], b["command_spec"]["arguments"]["container"])
    return {"schema":"pr9-approval-1", "validation_binding":b,
        "sandbox_report":{"id":str(sandbox.id), "attempt":sandbox.attempt, "content_hash":report_hash(sandbox)},
        "dry_run_report":{"id":str(dry.id), "attempt":dry.attempt, "content_hash":report_hash(dry)},
        "risk_level":plan.payload["risk_level"], "verification":plan.payload["candidate"]["verification"],
        "recovery":b["operation_binding"]["recovery"], "compensation":compensation,
        "approval_policy_digest":policy.digest, "expires_at":expires.isoformat(),
        "submitted_control_revision":order.control_revision}
