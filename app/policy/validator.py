from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.policy.capabilities import PlanCapabilities
from app.policy.parser import CommandParseError, MAX_REPLICAS, parse_command
from app.policy.schemas import CommandPlanDraft, CommandSpec, canonical_plan_hash, plan_intent_for

POLICY_VERSION = "pr6-1"


@dataclass(frozen=True, slots=True)
class ScopePolicy:
    allowed_namespaces: frozenset[str]
    max_replicas: int = MAX_REPLICAS
    max_scale_increment: int = 5
    max_snapshot_age_seconds: int = 900
    capabilities: PlanCapabilities = field(default_factory=PlanCapabilities)

    def __post_init__(self):
        if not self.allowed_namespaces or not 1 <= self.max_replicas <= MAX_REPLICAS:
            raise ValueError("A namespace allowlist and bounded replica limit are required")
        if not 1 <= self.max_scale_increment <= MAX_REPLICAS or self.max_snapshot_age_seconds <= 0:
            raise ValueError("Policy limits must be positive")


@dataclass(frozen=True, slots=True)
class TargetFacts:
    """Collector snapshot, never model assertions. None means unknown."""
    kind: str
    name: str
    namespace: str
    uid: str | None = None
    resource_version: str | None = None
    replicas: int | None = None
    hpa_enabled: bool | None = None
    pdb_disruptions_allowed: int | None = None
    enrolled: bool | None = None
    collected_at: datetime | None = None
    evidence_ids: frozenset[str] = frozenset()
    deployment_strategy: str | None = None
    paused: bool | None = None


@dataclass(frozen=True, slots=True)
class PlanValidation:
    accepted: bool
    reasons: tuple[str, ...]
    plan_hash: str
    intent: str
    risk_level: str
    normalized: CommandSpec | None = None
    requires_manual_rollback: bool = False


def validate_plan(draft: CommandPlanDraft, *, scope: ScopePolicy, facts: TargetFacts | None = None,
                  now: datetime | None = None) -> PlanValidation:
    reasons: list[str] = []
    normalized = None
    risk = "low"

    def outcome():
        return PlanValidation(not reasons, tuple(dict.fromkeys(reasons)), canonical_plan_hash(draft),
                              draft.intent, risk, normalized, draft.command_spec.subcommand == "restart")

    try:
        normalized = parse_command(draft.display_command)
    except CommandParseError as error:
        reasons.append("parse_" + error.code)
        return outcome()
    if normalized != draft.command_spec:
        reasons.append("display_spec_mismatch")
    if plan_intent_for(normalized) != draft.intent:
        reasons.append("intent_mismatch")
    if normalized.namespace not in scope.allowed_namespaces:
        reasons.append("namespace_not_allowed")
    if not scope.capabilities.supports(normalized):
        reasons.append("capability_unavailable")
    if facts is None:
        reasons.append("target_facts_required")
        return outcome()
    if not draft.evidence_refs or not set(draft.evidence_refs) <= facts.evidence_ids:
        reasons.append("evidence_missing_or_unknown")
    if facts.namespace != normalized.namespace:
        reasons.append("target_mismatch")
    if draft.intent == "query":
        if draft.rollback or draft.expected_change or draft.preconditions or draft.failure_action:
            reasons.append("query_plan_must_be_read_only")
        return outcome()

    risk = "medium"
    if (facts.kind, facts.name) != (normalized.resource_kind, normalized.resource_name):
        reasons.append("target_mismatch")
    if not facts.uid or not facts.resource_version:
        reasons.append("target_identity_required")
    if facts.enrolled is not True:
        reasons.append("target_not_enrolled")
    if facts.hpa_enabled is None or facts.pdb_disruptions_allowed is None:
        reasons.append("safety_facts_unknown")
    if not facts.collected_at or facts.collected_at.tzinfo is None:
        reasons.append("snapshot_time_required")
    else:
        age = ((now or datetime.now(UTC)) - facts.collected_at).total_seconds()
        if age < -30 or age > scope.max_snapshot_age_seconds:
            reasons.append("snapshot_expired")
    matches = [p for p in draft.preconditions if (p.kind, p.name) == (facts.kind, facts.name)]
    if len(matches) != 1 or len(draft.preconditions) != 1:
        reasons.append("single_target_precondition_required")
    else:
        pre = matches[0]
        if not pre.uid or pre.uid != facts.uid:
            reasons.append("target_uid_mismatch")
        if not pre.resource_version or pre.resource_version != facts.resource_version:
            reasons.append("target_resource_version_mismatch")
        if pre.replicas is None or pre.replicas != facts.replicas:
            reasons.append("replica_precondition_mismatch")
    if not draft.expected_change or not draft.expected_change.strip():
        reasons.append("expected_change_required")
    if not draft.verification:
        reasons.append("verification_required")
    if any(v.threshold < 0 or (v.metric in {"pod_ready_ratio", "error_rate"} and v.threshold > 1)
           for v in draft.verification):
        reasons.append("verification_threshold_invalid")
    required_replicas = normalized.arguments.get("replicas") if normalized.subcommand == "scale" else facts.replicas
    if required_replicas is not None and not any(
        v.metric == "deployment_available_replicas" and v.operator in {">=", "=="}
        and v.threshold == required_replicas for v in draft.verification
    ):
        reasons.append("workload_readiness_verification_required")
    if normalized.subcommand == "scale":
        desired = normalized.arguments.get("replicas")
        if facts.hpa_enabled is True:
            reasons.append("hpa_managed")
        if facts.replicas is None or facts.replicas < 1:
            reasons.append("replica_snapshot_required")
        elif type(desired) is not int or not facts.replicas < desired <= min(scope.max_replicas, facts.replicas + scope.max_scale_increment):
            reasons.append("scale_up_bounds_exceeded")
        expected = (CommandSpec(subcommand="scale", namespace=facts.namespace, resource_kind="Deployment",
                                resource_name=facts.name, arguments={"replicas": facts.replicas})
                    if type(facts.replicas) is int else None)
        if not draft.rollback or draft.rollback.command_spec != expected:
            reasons.append("rollback_mismatch")
        if draft.failure_action != "restore_replicas":
            reasons.append("scale_compensation_required")
    elif normalized.subcommand == "restart":
        if facts.deployment_strategy != "RollingUpdate" or facts.paused is not False:
            reasons.append("restart_requires_active_rolling_update")
        if facts.pdb_disruptions_allowed is not None and facts.pdb_disruptions_allowed <= 0:
            reasons.append("pdb_blocks_restart")
        if not facts.replicas or facts.replicas < 2:
            reasons.append("restart_requires_multiple_replicas")
        if draft.rollback is not None or draft.failure_action != "escalate_manual":
            reasons.append("restart_requires_manual_escalation")
    else:
        reasons.append("unsupported_change")
    if draft.risk_level == "high":
        risk = "high"
    return outcome()
