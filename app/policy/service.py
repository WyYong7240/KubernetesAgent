from __future__ import annotations

from datetime import datetime
import math
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select

from app.agent_gateway.contracts import canonical_hash
from app.audit.service import append_audit_event
from app.context.config import ContextSettings
from app.context.redaction import redact_context_value
from app.db.models import AgentAnalysisRequest, CommandPlan, WorkOrder
from app.models.enums import AuditEventType, WorkOrderStatus
from app.policy.schemas import CommandPlanDraft
from app.operations.policy import load_policy, operation_binding
from app.policy.validator import POLICY_VERSION, ScopePolicy, TargetFacts, validate_plan
from app.work_orders.service import WorkOrderService


def plan_content_hash(candidate, normalized, risk, binding, policy_version, capability_version, operation):
    review = {k: v for k, v in candidate.items() if k not in {"display_command", "rationale"}}
    return canonical_hash({"candidate": review, "normalized": normalized, "risk": risk, "binding": binding,
        "policy_version": policy_version, "capability_version": capability_version, "operation_binding": operation})


def stored_plan_hash(plan):
    p = plan.payload
    draft = CommandPlanDraft.model_validate(p["candidate"])
    return plan_content_hash(draft.model_dump(mode="json"), p["normalized"], p["risk_level"], p["binding"],
        p["policy_version"], p["capability_version"], p["operation_binding"])


def target_facts(snapshot: dict[str, Any]) -> TargetFacts:
    target = snapshot.get("target") or {}
    safety = snapshot.get("policy_facts") or {}
    try:
        timestamp = datetime.fromisoformat(safety.get("collected_at", ""))
    except (ValueError, TypeError):
        timestamp = None
    replicas = (target.get("spec") or {}).get("replicas")
    hpa, enrolled, pdb = safety.get("hpa_enabled"), safety.get("enrolled"), safety.get("pdb_disruptions_allowed")
    return TargetFacts(
        kind=target.get("kind", ""), name=target.get("name", ""), namespace=target.get("namespace", ""),
        uid=target.get("uid"), resource_version=target.get("resource_version"),
        replicas=replicas if type(replicas) is int else None,
        enrolled=enrolled if type(enrolled) is bool else None, hpa_enabled=hpa if type(hpa) is bool else None,
        pdb_disruptions_allowed=pdb if type(pdb) is int and pdb >= 0 else None, collected_at=timestamp,
        deployment_strategy=((target.get("spec") or {}).get("strategy") or {}).get("type"),
        paused=(target.get("spec") or {}).get("paused"),
        containers=tuple((target.get("spec") or {}).get("containers") or ()),
        verified_revisions=tuple(target.get("verified_revisions") or ()),
        image_independent_hash=target.get("image_independent_hash"),
        evidence_ids=frozenset(i["id"] for i in snapshot.get("evidence", [])
                               if isinstance(i, dict) and i.get("id") and i.get("status") in {"ok", "empty"}),
    )


async def import_plans(session, order: WorkOrder, request: AgentAnalysisRequest, result,
                       *, now: datetime, actor_id: str, settings: ContextSettings | None = None):
    """Called under the import's work-order lock, in its existing short transaction.

    Candidates are independent alternatives. Any rejected change keeps the order
    DIAGNOSED; query-only results never enter the change validation workflow.
    """
    if result.schema_version != "2.0" or not result.plan_candidates:
        return
    config = settings or ContextSettings.from_environment()
    envelope = request.input_payload
    snapshot = envelope.get("context_snapshot") or {}
    facts = target_facts(snapshot)
    authorized = envelope.get("authorized_scope") or {}
    configured = (config.cluster_id == authorized.get("cluster") and facts.namespace == authorized.get("namespace")
                  and config.namespace_allowed(facts.namespace))
    policy = load_policy(config)
    scope = ScopePolicy(frozenset(config.allowed_namespaces), operation_policy=policy, cluster_id=config.cluster_id) if config.allowed_namespaces else None
    version = await session.scalar(select(func.coalesce(func.max(CommandPlan.version), 0)).where(CommandPlan.work_order_id == order.id))
    accepted_changes = 0
    rejected_changes = 0
    for index, candidate in enumerate(result.plan_candidates):
        exists = await session.scalar(select(CommandPlan.id).where(CommandPlan.run_id == request.run_id, CommandPlan.candidate_index == index))
        if exists:
            continue
        version += 1
        reasons = []
        # JSON dicts can arrive from an untrusted peer without the model schema.
        # Preserve invalid numeric input in a reviewable, JSON-safe form.
        def safe(value):
            if isinstance(value, float) and not math.isfinite(value):
                reasons.append("nonfinite_number")
                return str(value)
            if isinstance(value, dict):
                return {k: safe(v) for k, v in value.items()}
            if isinstance(value, list):
                return [safe(v) for v in value]
            return value
        candidate = safe(candidate)
        normalized = None
        draft = None
        risk = "high"
        intent = "unknown"
        try:
            draft = CommandPlanDraft.model_validate(candidate)
            intent = draft.intent
            if intent == "change" and result.diagnosis.get("simulated") is not False:
                reasons.append("simulated_or_unidentified_analysis")
            if scope:
                verdict = validate_plan(draft, scope=scope, facts=facts, now=now)
                reasons.extend(verdict.reasons)
                normalized = verdict.normalized.model_dump(mode="json") if verdict.normalized else None
                risk = verdict.risk_level
            if not configured or scope is None:
                reasons.append("scope_not_configured")
            workload = authorized.get("workload") or {}
            if intent == "change" and (facts.kind, facts.name) != (workload.get("kind"), workload.get("name")):
                reasons.append("authorized_target_mismatch")
        except (ValidationError, ValueError, TypeError):
            reasons.append("candidate_schema_invalid")
        accepted = not reasons
        binding = {"work_order_id": str(order.id), "session_id": request.agent_session_id,
                   "run_id": str(request.run_id), "attempt_count": request.attempt_count,
                   "analysis_generation": request.analysis_generation, "context_version": request.context_version,
                   "context_hash": request.context_hash, "input_hash": request.input_hash,
                   "cluster": authorized.get("cluster")}
        # Includes complete reviewable semantics, control-plane risk and trusted
        # input binding. Display formatting/rationale do not change authorization.
        canonical_candidate = draft.model_dump(mode="json") if draft else candidate
        review = {k: v for k, v in canonical_candidate.items() if k not in {"display_command", "rationale"}}
        operation = None
        if draft and intent == "change":
            try:
                operation = operation_binding(draft.command_spec, policy)
            except ValueError:
                pass
        digest = plan_content_hash(canonical_candidate, normalized, risk, binding, POLICY_VERSION,
            scope.capabilities.version if scope else None, operation)
        from app.operations.templates import expected_diff
        try:
            reviewed_diff = expected_diff(draft.command_spec, snapshot.get("target") or {}) if draft and normalized else {}
        except (ValueError, KeyError, TypeError):
            reviewed_diff = {}
        payload = redact_context_value({"candidate": candidate, "normalized": normalized, "binding": binding,
                   "risk_level": risk, "reasons": list(dict.fromkeys(reasons)), "policy_version": POLICY_VERSION,
                   "operation_binding": operation,
                   "capability_version": scope.capabilities.version if scope else None,
                   "route": scope.capabilities.route(draft.command_spec) if accepted and scope else "UNAVAILABLE",
                   "execution_enabled": False, "validated_at": now.isoformat(),
                   "expected_diff": reviewed_diff,
                   "snapshot": {"target": snapshot.get("target"), "policy_facts": snapshot.get("policy_facts")}})
        plan = CommandPlan(work_order_id=order.id, version=version, run_id=request.run_id,
                           candidate_index=index, analysis_generation=request.analysis_generation,
                           accepted=accepted, intent=intent, plan_hash=digest, payload=payload)
        session.add(plan)
        append_audit_event(session, work_order_id=order.id, event_type=AuditEventType.PLAN_VALIDATED,
                           actor_type="policy", actor_id=actor_id,
                           details={"version": version, "run_id": str(request.run_id), "accepted": accepted,
                                    "plan_hash": digest, "reasons": payload["reasons"]})
        if intent == "change" and accepted:
            accepted_changes += 1
        elif not accepted:
            rejected_changes += 1
    if accepted_changes and not rejected_changes:
        WorkOrderService(session)._transition_in_transaction(order, WorkOrderStatus.PLAN_READY,
            event_type=AuditEventType.PLAN_READY, actor_type="policy", actor_id=actor_id,
            details={"run_id": str(request.run_id), "accepted_change_candidates": accepted_changes,
                     "execution_enabled": False})
