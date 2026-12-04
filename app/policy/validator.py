from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.policy.capabilities import PlanCapabilities
from app.policy.parser import CommandParseError, MAX_REPLICAS, parse_command
from app.policy.schemas import CommandPlanDraft, CommandSpec, canonical_plan_hash, plan_intent_for

from app.operations.registry import check_operation, resolve
from app.operations.policy import OperationPolicy, STATIC_POLICY_VERSION

POLICY_VERSION = STATIC_POLICY_VERSION


@dataclass(frozen=True, slots=True)
class ScopePolicy:
    allowed_namespaces: frozenset[str]
    max_replicas: int = MAX_REPLICAS
    max_scale_increment: int = 5
    max_snapshot_age_seconds: int = 900
    capabilities: PlanCapabilities = field(default_factory=PlanCapabilities)
    operation_policy: OperationPolicy | None = None
    cluster_id: str | None = None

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
    containers: tuple[dict, ...] = ()
    verified_revisions: tuple[dict, ...] = ()
    image_independent_hash: str | None = None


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
                              draft.intent, risk, normalized, draft.command_spec.subcommand in {"restart", "rollback"})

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
    max_replicas, max_increment = scope.max_replicas, scope.max_scale_increment
    rule = None
    try:
        op = resolve(normalized)
        risk = op.risk_floor
        if scope.operation_policy:
            policy = scope.operation_policy
            if not policy.permits(scope.cluster_id, normalized.namespace, op.operation_id):
                reasons.append("operation_policy_denied")
            rule = policy.rule(op.operation_id)
            if normalized.subcommand == "scale":
                max_replicas = min(max_replicas, rule.max_replicas)
                max_increment = min(max_increment, rule.max_increment)
        elif normalized.subcommand in {"resources", "rollback"}:
            reasons.append("explicit_operation_policy_required")
    except ValueError:
        reasons.append("unsupported_change")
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
    reasons.extend(check_operation(draft, facts, max_replicas=max_replicas, max_increment=max_increment, rule=rule))
    if draft.risk_level == "high":
        risk = "high"
    return outcome()
